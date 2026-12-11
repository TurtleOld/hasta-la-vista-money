"""Which movements probably are the same payment as a planned date.

The answer is only ever a proposal. Every rule of the domain lives here —
the window around the planned date, the equal sum that wins over an
approximate one, the category that has to agree before a different sum
may be offered at all — and so does the one thing this service never does:
link anything. The user's click goes through
:class:`PlannedOperationActionService`, which locks the date and moves the
money, or does neither.

The rules are exposed as :func:`score_match` so the action service can
check a posted movement against the very rule the pairing was proposed by,
instead of growing a second, slightly different copy of it.

Two kinds of caller ask here. The recurring screen and the composer ask
about movements that are recorded or being typed, one page at a time; the
statement screens ask about whole pages at once — rows that will become
movements when they are posted, and movements an import already created.
Every one of them gets the same rule and the same one-to-one pairing.
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperationStatus,
)
from hasta_la_vista_money.recurring.types import (
    MovementCriteria,
    PlannedMatch,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.recurring.protocols import (
        RecurringOperationServiceProtocol,
    )
    from hasta_la_vista_money.recurring.repositories import (
        PlannedMatchRepository,
    )
    from hasta_la_vista_money.transactions.models import Transaction
    from hasta_la_vista_money.users.models import User

type Window = tuple[date, date]


@dataclass(frozen=True, slots=True)
class _ProposedMovement:
    """A movement that will exist once the user posts it.

    ``pk`` is the caller's own identifier — the statement row — and is only
    used to keep the pairing one to one.
    """

    pk: int
    amount: Decimal | None
    category_id: int | None
    date: date


type Movement = Transaction | _ProposedMovement


def local_day(moment: date | datetime) -> date:
    """The day a moment belongs to, in the timezone the user reads.

    A movement is stored in UTC, so its day has to be read the way the
    screen reads it; otherwise a movement at 22:30 UTC would be windowed
    by one day and labelled with another.
    """
    if not isinstance(moment, datetime):
        return moment
    if timezone.is_naive(moment):
        return moment.date()
    return timezone.localdate(moment)


def shift_day(day: date, days: int) -> date:
    """Move a day without leaving the range dates can represent."""
    try:
        return day + timedelta(days=days)
    except OverflowError:
        return date.min if days < constants.ZERO else date.max


def window_around(day: date) -> 'Window':
    """The days a movement may lie on to still belong to a planned date."""
    width = constants.RECURRING_MATCH_WINDOW_DAYS
    return shift_day(day, -width), shift_day(day, width)


def span_around(days: Sequence[date]) -> 'Window':
    """The first and the last day a page of movements has to look at."""
    width = constants.RECURRING_MATCH_WINDOW_DAYS
    return shift_day(min(days), -width), shift_day(max(days), width)


def score_match(
    *,
    amount: Decimal | None,
    category_id: int | None,
    day: date,
    plan_amount: Decimal,
    plan_category_id: int | None,
    plan_day: date,
) -> 'tuple[int, int] | None':
    """How well a movement fits a planned date, if it fits at all.

    The first number is the priority and the second the distance in days,
    so a smaller pair is the better candidate. An equal sum beats an
    approximate one; a different sum is only the same payment when the
    category agrees, because a subscription and a grocery bill of similar
    size are not interchangeable. A movement whose sum is not known yet —
    the composer asks while the user is typing — narrows nothing.
    """
    distance = abs((day - plan_day).days)
    if distance > constants.RECURRING_MATCH_WINDOW_DAYS:
        return None
    if amount is None:
        return (constants.RECURRING_MATCH_PRIORITY_UNKNOWN_AMOUNT, distance)
    if amount == plan_amount:
        return (constants.RECURRING_MATCH_PRIORITY_EXACT, distance)
    tolerance = plan_amount * constants.RECURRING_MATCH_AMOUNT_TOLERANCE
    if (
        plan_category_id is not None
        and category_id == plan_category_id
        and abs(amount - plan_amount) <= tolerance
    ):
        return (constants.RECURRING_MATCH_PRIORITY_APPROXIMATE, distance)
    return None


def plan_category_id(planned: PlannedOperation) -> int | None:
    """The category the planned date was planned with at the time."""
    return planned.category_id or planned.recurring.category_id


@dataclass(frozen=True, slots=True)
class _Candidates:
    """Movements of one owner, type and account, sorted by their day.

    Keeping the days next to the movements lets a planned date look only
    at its own window with two binary searches, instead of walking every
    movement of the account for every date. A movement the page is still
    about to post is paired by the same rule as a recorded one.
    """

    days: list[date]
    items: list[Movement]


def _merge_ranges(ranges: Sequence['Window']) -> 'list[Window]':
    """Fold the windows of the dates into as few SQL ranges as possible.

    Overlapping windows cost nothing to read twice, but disjoint ones
    would drag the whole history between the first and the last date into
    one interval; merging keeps the read as narrow as the dates need.
    """
    merged: list[Window] = []
    for first, last in sorted(ranges):
        if merged and first <= shift_day(merged[-1][1], constants.ONE):
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
            continue
        merged.append((first, last))
    return merged


def _reorder(movements: Iterable[Movement]) -> _Candidates:
    """Sort movements by the day they belong to, not by their timestamp."""
    pairs = sorted(
        ((local_day(movement.date), movement) for movement in movements),
        key=lambda pair: pair[0],
    )
    return _Candidates(
        days=[day for day, _ in pairs],
        items=[movement for _, movement in pairs],
    )


class PlannedMatchService:
    """Propose the movements that may be the payment of a planned date."""

    def __init__(
        self,
        *,
        match_repository: 'PlannedMatchRepository',
        recurring_service: 'RecurringOperationServiceProtocol',
    ) -> None:
        self._match_repository = match_repository
        self._recurring_service = recurring_service

    def suggestions(self, users: Iterable['User']) -> list[PlannedMatch]:
        """One movement per waiting date, the surest pairings first.

        The dates are paired in two passes: every equal sum is placed
        first, and only then are the approximate ones offered among what is
        left. One pass would let an early date on 475 ₽ take the 550 ₽
        movement of a later date that matches it exactly, and leave the
        right pairing out entirely.

        Every movement is offered at most once: a pairing is strictly one
        to one. Dismissed pairings are left out, and nothing is linked —
        the block only waits for the user's «Связать с операцией».

        The dates are read as they are: the screen has already materialised
        what its schedules owe, and a read here must not plan anything.
        """
        plans = self._match_repository.expected_plans(users)
        if not plans:
            return []
        dismissed = self._match_repository.dismissed_pairs(
            planned.pk for planned in plans
        )
        pairs = self._pairs(plans, self._movements_around(plans), dismissed)
        pairs.sort(
            key=lambda pair: (
                not pair[2],
                pair[0].due_date,
                pair[0].pk,
            ),
        )
        return [
            PlannedMatch(planned=planned, movement=movement, is_exact=is_exact)
            for planned, movement, is_exact in pairs[
                : constants.RECURRING_MATCH_SUGGESTION_LIMIT
            ]
            if not isinstance(movement, _ProposedMovement)
        ]

    def matches_for_movement(
        self,
        user: 'User',
        criteria: MovementCriteria,
    ) -> list[PlannedOperation]:
        """The waiting dates this movement being typed may be closing.

        The composer asks before anything exists, so the answer is what its
        owner could still choose: his own waiting dates, of the same type,
        planned on the same account, around the same day. What he finally
        posts is checked again under a lock, so a stale list can never turn
        a movement into two.

        The schedules are planned up to today, never up to the typed day: a
        date far in the future must not make the composer materialise
        months of dates for every schedule the user has.
        """
        today = timezone.localdate()
        day = criteria.day or today
        shapes = {(criteria.type_value, criteria.account.pk)}
        self._plan_shapes(user, today, shapes)
        first_day, last_day = window_around(day)
        plans = self._plans_around(
            user=user,
            shapes=shapes,
            first_day=first_day,
            last_day=last_day,
        )
        scored: list[tuple[tuple[int, int], PlannedOperation]] = []
        for planned in plans:
            score = score_match(
                amount=criteria.amount,
                category_id=criteria.category_id,
                day=day,
                plan_amount=planned.amount,
                plan_category_id=plan_category_id(planned),
                plan_day=planned.due_date,
            )
            if score is not None:
                scored.append((score, planned))
        scored.sort(
            key=lambda pair: (pair[0], pair[1].due_date, pair[1].pk),
        )
        return [
            planned
            for _, planned in scored[
                : constants.RECURRING_MATCH_SUGGESTION_LIMIT
            ]
        ]

    def proposals_for_criteria(
        self,
        user: 'User',
        criteria: Mapping[int, MovementCriteria],
    ) -> dict[int, PlannedOperation]:
        """The waiting date each movement about to be posted probably closes.

        The statement markup asks this for a whole page: every row answers
        with the same type, account, day and sum it will be posted with, so
        the page is paired in one pass instead of one query per row. A row
        the page offers no category for is only offered a date of the same
        sum, because a different sum needs an agreed category.

        The dates are still only proposed. Posting the row is what closes
        one, and the action service checks the fit again under the lock
        that closes it.
        """
        if not criteria:
            return {}
        today = timezone.localdate()
        days = [item.day or today for item in criteria.values()]
        shapes = {
            (item.type_value, item.account.pk) for item in criteria.values()
        }
        self._plan_shapes(user, today, shapes)
        first_day, last_day = span_around(days)
        plans = self._plans_around(
            user=user,
            shapes=shapes,
            first_day=first_day,
            last_day=last_day,
        )
        if not plans:
            return {}
        grouped: dict[tuple[int, str, int], list[_ProposedMovement]] = (
            defaultdict(list)
        )
        for key, item in criteria.items():
            grouped[(user.pk, item.type_value, item.account.pk)].append(
                _ProposedMovement(
                    pk=key,
                    amount=item.amount,
                    category_id=item.category_id,
                    date=item.day or today,
                ),
            )
        pairs = self._pairs(
            plans,
            {shape: _reorder(items) for shape, items in grouped.items()},
            set(),
        )
        return {movement.pk: planned for planned, movement, _exact in pairs}

    def proposals_for_movements(
        self,
        user: 'User',
        movements: Sequence['Transaction'],
    ) -> dict[int, PlannedMatch]:
        """The waiting date each of these recorded movements probably closes.

        The statement reconciliation asks this for the movements an import
        created: the page then offers each one its own date with «Связать с
        операцией» and «Не оно». A movement that already closes a date, or
        a pairing its owner ruled out, is left out — the refusal is not
        offered twice.
        """
        if not movements:
            return {}
        today = timezone.localdate()
        shapes = {
            (movement.type, movement.account_id) for movement in movements
        }
        self._plan_shapes(user, today, shapes)
        days = [local_day(movement.date) for movement in movements]
        first_day, last_day = span_around(days)
        plans = self._plans_around(
            user=user,
            shapes=shapes,
            first_day=first_day,
            last_day=last_day,
        )
        if not plans:
            return {}
        dismissed = self._match_repository.dismissed_pairs(
            planned.pk for planned in plans
        )
        closed = self._match_repository.closed_movements(
            movement.pk for movement in movements
        )
        grouped: dict[tuple[int, str, int], list[Transaction]] = defaultdict(
            list,
        )
        for movement in movements:
            if movement.pk in closed:
                continue
            grouped[(user.pk, movement.type, movement.account_id)].append(
                movement,
            )
        pairs = self._pairs(
            plans,
            {shape: _reorder(items) for shape, items in grouped.items()},
            dismissed,
        )
        proposals: dict[int, PlannedMatch] = {}
        for planned, found, is_exact in pairs:
            if isinstance(found, _ProposedMovement):
                continue
            proposals[found.pk] = PlannedMatch(
                planned=planned,
                movement=found,
                is_exact=is_exact,
            )
        return proposals

    def dismiss(
        self,
        user: 'User',
        planned_id: int,
        movement_id: int,
    ) -> None:
        """Keep the pairing out of the proposals for good.

        Only the owner of both sides may say they are not the same thing,
        and only while the date is still waiting: a date that is already
        closed has nothing to propose.
        """
        planned = self._match_repository.expected_owned(user, planned_id)
        if planned is None:
            raise PermissionDenied(
                _('Эта плановая операция вам недоступна.'),
            )
        if planned.status != PlannedOperationStatus.EXPECTED:
            raise PermissionDenied(
                _('Эта плановая операция уже выполнена или пропущена.'),
            )
        movement = self._match_repository.movement_owned(user, movement_id)
        if movement is None:
            raise PermissionDenied(_('Операция не найдена.'))
        self._match_repository.dismiss(planned, movement)

    def _plan_shapes(
        self,
        user: 'User',
        today: date,
        shapes: set[tuple[str, int]],
    ) -> None:
        """Materialise what the owner's schedules of these shapes reached.

        Every place that asks about planned dates plans them lazily, under
        its own owner's rules, and only for the schedules the movements in
        question could belong to — the same type on the same account.
        """
        operations = self._recurring_service.get_owned(user).filter(
            type__in={type_value for type_value, _ in shapes},
            account_id__in={account_id for _, account_id in shapes},
        )
        for operation in operations:
            if operation.status != RecurringOperationStatus.ACTIVE:
                continue
            if (operation.type, operation.account_id) not in shapes:
                continue
            try:
                self._recurring_service.ensure_planned(operation, today)
            except ValidationError:
                # A rule that is being edited right now is refreshed by the
                # next visit; the caller still answers with what is saved.
                continue

    def _plans_around(
        self,
        *,
        user: 'User',
        shapes: Iterable[tuple[str, int]],
        first_day: date,
        last_day: date,
    ) -> list[PlannedOperation]:
        """The waiting dates of these shapes that lie in the given days."""
        plans: list[PlannedOperation] = []
        for type_value, account_id in shapes:
            plans.extend(
                self._match_repository.expected_for_movement(
                    user=user,
                    type_value=type_value,
                    account_id=account_id,
                    first_day=first_day,
                    last_day=last_day,
                ),
            )
        plans.sort(key=lambda planned: (planned.due_date, planned.pk))
        return plans

    def _movements_around(
        self,
        plans: 'list[PlannedOperation]',
    ) -> dict[tuple[int, str, int], _Candidates]:
        """The unlinked movements the dates may be paired with.

        One query per schedule owner, type and account, over the windows of
        the dates involved and nothing between them: a schedule whose dates
        are months apart does not drag the whole history in between.
        """
        ranges: dict[tuple[int, str, int], list[Window]] = defaultdict(list)
        for planned in plans:
            account = planned.snapshot_account
            if account is None:
                continue
            key = (
                planned.recurring.user_id,
                planned.recurring.type,
                account.pk,
            )
            ranges[key].append(window_around(planned.due_date))
        movements: dict[tuple[int, str, int], _Candidates] = {}
        for (user_id, type_value, account_id), windows in ranges.items():
            movements[(user_id, type_value, account_id)] = _reorder(
                self._match_repository.movements_between(
                    user_id=user_id,
                    type_value=type_value,
                    account_id=account_id,
                    ranges=_merge_ranges(windows),
                ),
            )
        return movements

    def _pairs(
        self,
        plans: Sequence[PlannedOperation],
        movements: Mapping[tuple[int, str, int], _Candidates],
        dismissed: set[tuple[int, int]],
    ) -> list[tuple[PlannedOperation, Movement, bool]]:
        """Pair every date that fits with a movement, equal sums first.

        Both sides are used at most once, so the same movement can never
        answer two dates and two movements never answer one date. The
        second pass only offers what the first left: an approximate sum
        must not take a movement an equal sum is waiting for.
        """
        taken: set[int] = set()
        paired: set[int] = set()
        pairs: list[tuple[PlannedOperation, Movement, bool]] = []
        for priority in (
            constants.RECURRING_MATCH_PRIORITY_EXACT,
            constants.RECURRING_MATCH_PRIORITY_APPROXIMATE,
        ):
            for planned in plans:
                if planned.pk in paired:
                    continue
                movement = self._best_for_plan(
                    planned,
                    movements,
                    dismissed,
                    taken,
                    priority,
                )
                if movement is None:
                    continue
                taken.add(movement.pk)
                paired.add(planned.pk)
                pairs.append(
                    (
                        planned,
                        movement,
                        priority == constants.RECURRING_MATCH_PRIORITY_EXACT,
                    ),
                )
        return pairs

    def _best_for_plan(
        self,
        planned: PlannedOperation,
        movements: Mapping[tuple[int, str, int], _Candidates],
        dismissed: set[tuple[int, int]],
        taken: set[int],
        priority: int,
    ) -> Movement | None:
        """The movement of one priority this date would be paired with."""
        account = planned.snapshot_account
        if account is None:
            return None
        window = movements.get(
            (planned.recurring.user_id, planned.recurring.type, account.pk),
        )
        if window is None:
            return None
        first_day, last_day = window_around(planned.due_date)
        start = bisect_left(window.days, first_day)
        end = bisect_right(window.days, last_day)
        plan_category = plan_category_id(planned)
        best: Movement | None = None
        best_key: tuple[tuple[int, int], int] | None = None
        for movement in window.items[start:end]:
            if movement.pk in taken:
                continue
            if (planned.pk, movement.pk) in dismissed:
                continue
            score = score_match(
                amount=movement.amount,
                category_id=movement.category_id,
                day=local_day(movement.date),
                plan_amount=planned.amount,
                plan_category_id=plan_category,
                plan_day=planned.due_date,
            )
            if score is None or score[0] != priority:
                continue
            key = (score, movement.pk)
            if best_key is None or key < best_key:
                best = movement
                best_key = key
        return best

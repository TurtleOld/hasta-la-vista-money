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
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Sequence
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
class _Movements:
    """Movements of one owner, type and account, sorted by their day.

    Keeping the days next to the movements lets a planned date look only
    at its own window with two binary searches, instead of walking every
    movement of the account for every date.
    """

    days: list[date]
    movements: 'list[Transaction]'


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


def _reorder_by_day(
    movements: 'list[Transaction]',
) -> _Movements:
    """Sort movements by the day they belong to, not by their timestamp."""
    pairs = sorted(
        ((local_day(movement.date), movement) for movement in movements),
        key=lambda pair: pair[0],
    )
    return _Movements(
        days=[day for day, _ in pairs],
        movements=[movement for _, movement in pairs],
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
        movements = self._movements_around(plans)
        taken: set[int] = set()
        paired: set[int] = set()
        matches: list[PlannedMatch] = []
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
                matches.append(
                    PlannedMatch(
                        planned=planned,
                        movement=movement,
                        is_exact=(
                            priority == constants.RECURRING_MATCH_PRIORITY_EXACT
                        ),
                    ),
                )
                if len(matches) >= constants.RECURRING_MATCH_SUGGESTION_LIMIT:
                    break
            if len(matches) >= constants.RECURRING_MATCH_SUGGESTION_LIMIT:
                break
        matches.sort(
            key=lambda match: (
                not match.is_exact,
                match.planned.due_date,
                match.planned.pk,
            ),
        )
        return matches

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
        self._plan_the_owner_schedules(user, today, criteria)
        first_day, last_day = window_around(day)
        plans = self._match_repository.expected_for_movement(
            user=user,
            type_value=criteria.type_value,
            account=criteria.account,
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

    def _plan_the_owner_schedules(
        self,
        user: 'User',
        today: date,
        criteria: MovementCriteria,
    ) -> None:
        """Materialise what the owner's schedules of this shape reached.

        The composer is one of the places that asks about planned dates, so
        it plans them the way the screen does: lazily, under its own
        owner's rules, and only for the schedules the typed movement could
        belong to — the same type on the same account.
        """
        operations = self._recurring_service.get_owned(user).filter(
            type=criteria.type_value,
            account=criteria.account,
        )
        for operation in operations:
            if operation.status != RecurringOperationStatus.ACTIVE:
                continue
            try:
                self._recurring_service.ensure_planned(operation, today)
            except ValidationError:
                # A rule that is being edited right now is refreshed by the
                # next visit; the composer still answers with what is saved.
                continue

    def _movements_around(
        self,
        plans: 'list[PlannedOperation]',
    ) -> 'dict[tuple[int, str, int], _Movements]':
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
        movements: dict[tuple[int, str, int], _Movements] = {}
        for (user_id, type_value, account_id), windows in ranges.items():
            movements[(user_id, type_value, account_id)] = _reorder_by_day(
                self._match_repository.movements_between(
                    user_id=user_id,
                    type_value=type_value,
                    account_id=account_id,
                    ranges=_merge_ranges(windows),
                ),
            )
        return movements

    def _best_for_plan(
        self,
        planned: PlannedOperation,
        movements: 'dict[tuple[int, str, int], _Movements]',
        dismissed: 'set[tuple[int, int]]',
        taken: 'set[int]',
        priority: int,
    ) -> 'Transaction | None':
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
        best: Transaction | None = None
        best_key: tuple[tuple[int, int], int] | None = None
        for movement in window.movements[start:end]:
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

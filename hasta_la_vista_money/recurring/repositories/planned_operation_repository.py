"""Planned dates of recurring operations, read and written lazily."""

from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

from django.db.models import Q, Sum
from django.utils.dateparse import parse_date

from hasta_la_vista_money import constants
from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
)
from hasta_la_vista_money.recurring.types import MovementCandidates
from hasta_la_vista_money.transactions.models import Transaction

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from hasta_la_vista_money.recurring.models import RecurringOperation
    from hasta_la_vista_money.users.models import User

DATE_PARTS = 3


class PlannedOperationRepository:
    """Reads and writes the planned dates of a schedule."""

    def count_for(self, operation: 'RecurringOperation') -> int:
        """How many dates of this schedule are already stored."""
        return operation.planned_operations.count()

    def anchor_dates(
        self,
        operation: 'RecurringOperation',
    ) -> 'QuerySet[Any]':
        """The schedule dates that already have a planned operation."""
        return operation.planned_operations.values_list(
            'anchor_date',
            flat=True,
        )

    def delete_future_expected(
        self,
        operation: 'RecurringOperation',
        today: date,
    ) -> None:
        """Drop the dates the schedule no longer promises, keeping history.

        Only dates that have not arrived are dropped: an overdue one still
        asks the user what happened to it, and a fulfilled or skipped one
        is history the user may not rewrite by editing a rule.

        The rows are locked before they are dropped. A queryset ``delete``
        reads the rows and then deletes them by primary key, so a
        confirmation that commits in between would hand its fulfilled date
        to the list of rows about to disappear. Read under the lock, the
        same rows come back as the confirmation left them, and only the
        dates still waiting are deleted. The rows are locked in primary key
        order so two edits of one schedule wait for each other in the same
        order instead of each holding half of what the other asks for.
        """
        doomed = list(
            PlannedOperation.objects.select_for_update(of=('self',))
            .filter(
                recurring_id=operation.pk,
                status=PlannedOperationStatus.EXPECTED,
                due_date__gte=today,
            )
            .order_by('pk'),
        )
        if not doomed:
            return
        PlannedOperation.objects.filter(
            pk__in=[planned.pk for planned in doomed],
        ).delete()

    def tentative_for(
        self,
        operation: 'RecurringOperation',
        today: date,
    ) -> 'QuerySet[PlannedOperation]':
        """Future dates a calendar that could not certify them produced."""
        return operation.planned_operations.filter(
            status=PlannedOperationStatus.EXPECTED,
            due_date__gte=today,
            is_tentative=True,
        ).order_by('due_date')

    def upcoming_for(
        self,
        operation: 'RecurringOperation',
        today: date,
        *,
        limit: int,
    ) -> 'QuerySet[PlannedOperation]':
        """The nearest expected dates of one schedule."""
        return operation.planned_operations.filter(
            status=PlannedOperationStatus.EXPECTED,
            due_date__gte=today,
        ).order_by('due_date')[:limit]

    def update_tentative_date(
        self,
        planned_pk: int,
        *,
        due_date: date,
        is_tentative: bool,
        today: date,
    ) -> None:
        """Store a recomputed date, unless the row moved on in the meantime.

        The row is only rewritten while it still is an expected future
        date of a tentative roll: a plan the user already fulfilled or
        skipped keeps the date it was closed on.
        """
        PlannedOperation.objects.filter(
            pk=planned_pk,
            status=PlannedOperationStatus.EXPECTED,
            due_date__gte=today,
            is_tentative=True,
        ).update(due_date=due_date, is_tentative=is_tentative)

    def delete_tentative(self, planned_pk: int) -> bool:
        """Drop a tentative date the schedule can no longer keep.

        The row is locked before it is dropped, the way the future dates
        of an edit are: a queryset ``delete`` reads the rows and then
        deletes them by primary key, so a confirmation committing in
        between would take the fulfilled date away with its movement. Read
        under the lock, the row is dropped only while it still is a
        waiting tentative date, and the answer says whether it was.
        """
        locked = (
            PlannedOperation.objects.select_for_update(of=('self',))
            .filter(
                pk=planned_pk,
                status=PlannedOperationStatus.EXPECTED,
                is_tentative=True,
            )
            .first()
        )
        if locked is None:
            return False
        PlannedOperation.objects.filter(pk=locked.pk).delete()
        return True

    def create_many(self, planned: Sequence[PlannedOperation]) -> None:
        """Store planned dates, skipping the ones already present.

        The unique constraint on (schedule, schedule date) is what makes a
        repeated or concurrent materialisation harmless: both inserters
        propose the same anchor dates, and the database keeps the first.
        """
        if not planned:
            return
        PlannedOperation.objects.bulk_create(planned, ignore_conflicts=True)

    def category_totals(
        self,
        users: Iterable['User'],
        *,
        start_date: date,
        end_date: date,
        currency: str,
    ) -> 'QuerySet[Any]':
        """Planned sums of a month grouped by category and schedule type."""
        return (
            PlannedOperation.objects.filter(
                recurring__user__in=list(users),
                due_date__range=(start_date, end_date),
                status__in=(
                    PlannedOperationStatus.EXPECTED,
                    PlannedOperationStatus.FULFILLED,
                ),
                currency=currency,
                category__isnull=False,
                category__system_kind='',
            )
            .values('category_id', 'recurring__type')
            .annotate(total=Sum('amount'))
            .order_by()
        )

    def list_for_users(
        self,
        users: Iterable['User'],
        *,
        statuses: Sequence[str],
        until: date | None = None,
    ) -> 'QuerySet[PlannedOperation]':
        """Planned dates of the given users, in the given states.

        ``until`` keeps the dates up to one last day: the payment calendar
        shows a horizon, not the whole history of a schedule.
        """
        planned = PlannedOperation.objects.filter(
            recurring__user__in=list(users),
            status__in=statuses,
        )
        if until is not None:
            planned = planned.filter(due_date__lte=until)
        return planned.select_related(
            'recurring',
            'account',
            'category',
            'recurring__account',
            'recurring__category',
            'recurring__user',
        ).order_by('due_date', 'pk')

    def get_for_update(self, planned_id: int) -> PlannedOperation:
        """Lock one planned date for the action the user is performing.

        Every mutation of a planned date starts here: a second click, or a
        request arriving at the same moment, waits for this row and then
        sees the state the first one left behind.

        Only the planned row itself is locked. Its schedule, account and
        category are read through the same query but left free: locking
        an account here would wait for the movement edit that holds that
        account while it waits for the very row this request locks.
        """
        return (
            PlannedOperation.objects.select_for_update(of=('self',))
            .select_related(
                'recurring',
                'recurring__account',
                'recurring__category',
                'recurring__user',
            )
            .get(pk=planned_id)
        )

    def list_unclosed_movements(
        self,
        planned: PlannedOperation,
        search: str = '',
        page: int = 1,
    ) -> MovementCandidates:
        """One page of the movements the owner may link to this date.

        Same owner, same type and an account in the currency the date was
        planned in, even on another account of his, and not already closing
        another date: the pair is strictly one to one. ``search`` narrows
        what the dialog shows — by description, category, account, amount or
        date — and ``page`` walks the result, so a movement far down the
        list stays reachable; the list is only ever a display, never the
        rule of what may be linked.
        """
        recurring = planned.recurring
        movements = (
            Transaction.objects.filter(
                user_id=recurring.user_id,
                type=recurring.type,
                account__currency=planned.snapshot_currency,
                planned_operation__isnull=True,
            )
            .select_related('account', 'category')
            .order_by('-date', '-pk')
        )
        query = search.strip()
        if query:
            movements = movements.filter(_search_filter(query))
        offset = (page - 1) * constants.RECURRING_LINK_CANDIDATE_LIMIT
        end = offset + constants.RECURRING_LINK_CANDIDATE_LIMIT
        # One row past the page tells whether a next page exists without
        # counting the whole result.
        found = list(movements[offset : end + 1])
        return MovementCandidates(
            movements=found[: constants.RECURRING_LINK_CANDIDATE_LIMIT],
            has_more=len(found) > constants.RECURRING_LINK_CANDIDATE_LIMIT,
            page=page,
        )

    def release_linked_movement(self, movement: Transaction) -> int:
        """Return the date closed by a movement to waiting, unlinked."""
        return PlannedOperation.objects.filter(
            transaction=movement,
            status=PlannedOperationStatus.FULFILLED,
        ).update(
            transaction=None,
            status=PlannedOperationStatus.EXPECTED,
        )


def _search_filter(query: str) -> Q:
    """What a typed search may match: text, amount or a date."""
    condition = (
        Q(description__icontains=query)
        | Q(category__name__icontains=query)
        | Q(account__name_account__icontains=query)
    )
    amount = _as_amount(query)
    if amount is not None:
        condition |= Q(amount=amount)
    day = _as_date(query)
    if day is not None:
        condition |= Q(date__date=day)
    return condition


def _as_amount(query: str) -> Decimal | None:
    try:
        return Decimal(query.replace(',', '.').replace(' ', ''))
    except InvalidOperation:
        return None


def _as_date(query: str) -> date | None:
    """A typed date, in the Russian format or in the ISO one.

    A date that does not exist — the thirty-first of February, say — is not
    an error the user should see: the search simply keeps its text terms.
    """
    parts = query.split('.')
    if len(parts) == DATE_PARTS and all(
        part.isascii() and part.isdigit() for part in parts
    ):
        try:
            day, month, year = (int(part) for part in parts)
        except ValueError:
            return None
        try:
            return date(year, month, day)
        except ValueError:
            return None
    try:
        return parse_date(query)
    except ValueError:
        return None

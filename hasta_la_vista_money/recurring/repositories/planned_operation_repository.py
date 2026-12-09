"""Planned dates of recurring operations, read and written lazily."""

from collections.abc import Iterable, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from django.db.models import Q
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

    from hasta_la_vista_money.users.models import User

DATE_PARTS = 3


class PlannedOperationRepository:
    """Reads and writes the planned dates of a schedule."""

    def create_many(self, planned: Sequence[PlannedOperation]) -> None:
        """Store planned dates, skipping the ones already present.

        The unique constraint on (schedule, schedule date) is what makes a
        repeated or concurrent materialisation harmless: both inserters
        propose the same anchor dates, and the database keeps the first.
        """
        if not planned:
            return
        PlannedOperation.objects.bulk_create(planned, ignore_conflicts=True)

    def list_for_users(
        self,
        users: Iterable['User'],
        *,
        statuses: Sequence[str],
    ) -> 'QuerySet[PlannedOperation]':
        """Planned dates of the given users, in the given states."""
        return (
            PlannedOperation.objects.filter(
                recurring__user__in=list(users),
                status__in=statuses,
            )
            .select_related(
                'recurring',
                'recurring__account',
                'recurring__category',
                'recurring__user',
            )
            .order_by('due_date', 'pk')
        )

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

        Same owner, same type and an account in the same currency, even on
        another account of his, and not already closing another date: the
        pair is strictly one to one. ``search`` narrows what the dialog
        shows — by description, category, account, amount or date — and
        ``page`` walks the result, so a movement far down the list stays
        reachable; the list is only ever a display, never the rule of what
        may be linked.
        """
        recurring = planned.recurring
        movements = (
            Transaction.objects.filter(
                user_id=recurring.user_id,
                type=recurring.type,
                account__currency=recurring.account.currency,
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
    if len(parts) == DATE_PARTS and all(part.isdigit() for part in parts):
        day, month, year = (int(part) for part in parts)
        try:
            return date(year, month, day)
        except ValueError:
            return None
    try:
        return parse_date(query)
    except ValueError:
        return None

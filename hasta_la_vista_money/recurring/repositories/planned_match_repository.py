"""Reads and writes the pairings proposed for a planned date.

The matcher is a suggestion, never a decision: nothing here links a
movement to a planned date. What it does write is the user's refusal —
a pairing he ruled out with «Не оно» — so the same candidate is not
offered again.
"""

from collections.abc import Iterable, Sequence
from datetime import date
from typing import TYPE_CHECKING

from django.db.models import Q

from hasta_la_vista_money.recurring.models import (
    DismissedPlannedMatch,
    PlannedOperation,
    PlannedOperationStatus,
)
from hasta_la_vista_money.transactions.models import Transaction

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


class PlannedMatchRepository:
    """The planned dates and movements the matcher looks at."""

    def expected_plans(
        self,
        users: Iterable['User'],
    ) -> 'list[PlannedOperation]':
        """The waiting dates of the given users, nearest first.

        A date closes only by gaining a movement, so a waiting date that
        already has one is nothing to propose: the oldest pairing wins and
        the rest of the list stays honest.
        """
        return list(
            PlannedOperation.objects.filter(
                recurring__user__in=list(users),
                status=PlannedOperationStatus.EXPECTED,
                transaction__isnull=True,
            )
            .select_related(
                'recurring',
                'recurring__account',
                'recurring__category',
                'recurring__user',
                'account',
                'category',
            )
            .order_by('due_date', 'pk'),
        )

    def dismissed_pairs(
        self,
        planned_ids: Iterable[int],
    ) -> 'set[tuple[int, int]]':
        """The pairings the user already said were not the same thing."""
        return set(
            DismissedPlannedMatch.objects.filter(
                planned_operation_id__in=list(planned_ids),
            ).values_list('planned_operation_id', 'transaction_id'),
        )

    def movements_between(
        self,
        *,
        user_id: int,
        type_value: str,
        account_id: int,
        ranges: 'Sequence[tuple[date, date]]',
    ) -> 'list[Transaction]':
        """Unlinked movements of one account that may be the same payment.

        The ranges are the windows of the dates involved, already merged
        by the caller. Reading them one condition each keeps the query as
        narrow as the dates need: a schedule whose dates are months apart
        does not fetch the history between them.
        """
        if not ranges:
            return []
        within = Q()
        for first_day, last_day in ranges:
            within |= Q(date__date__range=(first_day, last_day))
        return list(
            Transaction.objects.filter(
                within,
                user_id=user_id,
                type=type_value,
                account_id=account_id,
                planned_operation__isnull=True,
            )
            .select_related('account', 'category')
            .order_by('date', 'pk'),
        )

    def expected_for_movement(
        self,
        *,
        user: 'User',
        type_value: str,
        account_id: int,
        first_day: date,
        last_day: date,
    ) -> 'list[PlannedOperation]':
        """Waiting dates of this user that the movement may be closing.

        The date was planned on an account; a date whose snapshot account
        is another one is not about this movement at all, however close the
        sums are.
        """
        return list(
            PlannedOperation.objects.filter(
                recurring__user=user,
                status=PlannedOperationStatus.EXPECTED,
                transaction__isnull=True,
                recurring__type=type_value,
                due_date__gte=first_day,
                due_date__lte=last_day,
            )
            .filter(
                Q(account_id=account_id)
                | Q(account__isnull=True, recurring__account_id=account_id),
            )
            .select_related(
                'recurring',
                'recurring__account',
                'recurring__category',
                'account',
                'category',
            )
            .order_by('due_date', 'pk'),
        )

    def closed_movements(
        self,
        movement_ids: Iterable[int],
    ) -> set[int]:
        """The movements of this set that already close a waiting date."""
        return set(
            PlannedOperation.objects.filter(
                transaction_id__in=list(movement_ids),
            ).values_list('transaction_id', flat=True),
        )

    def expected_owned(
        self,
        user: 'User',
        planned_id: int,
    ) -> 'PlannedOperation | None':
        """One waiting date of this user, or nothing pretending otherwise."""
        return (
            PlannedOperation.objects.filter(
                pk=planned_id,
                recurring__user=user,
                status=PlannedOperationStatus.EXPECTED,
            )
            .select_related('recurring', 'recurring__account', 'account')
            .first()
        )

    def movement_owned(
        self,
        user: 'User',
        movement_id: int,
    ) -> 'Transaction | None':
        """One movement of this user, never somebody else's."""
        return (
            Transaction.objects.filter(
                pk=movement_id,
                user=user,
            )
            .select_related('account', 'category')
            .first()
        )

    def dismiss(
        self,
        planned: PlannedOperation,
        movement: 'Transaction',
    ) -> None:
        """Remember that this pairing is not the same payment.

        The unique constraint on the pair makes a repeated refusal, or two
        arriving at once, leave exactly one record.
        """
        DismissedPlannedMatch.objects.get_or_create(
            planned_operation=planned,
            transaction=movement,
        )

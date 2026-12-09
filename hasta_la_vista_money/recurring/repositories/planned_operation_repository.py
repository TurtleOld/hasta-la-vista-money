"""Planned dates of recurring operations, read and written lazily."""

from collections.abc import Iterable, Sequence
from datetime import date
from typing import TYPE_CHECKING, Any

from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
)

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from hasta_la_vista_money.recurring.models import RecurringOperation
    from hasta_la_vista_money.users.models import User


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
        """
        operation.planned_operations.filter(
            status=PlannedOperationStatus.EXPECTED,
            due_date__gte=today,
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

    def delete_tentative(self, planned_pk: int) -> None:
        """Drop a tentative date the schedule can no longer keep."""
        PlannedOperation.objects.filter(
            pk=planned_pk,
            status=PlannedOperationStatus.EXPECTED,
            is_tentative=True,
        ).delete()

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
                'account',
                'recurring__account',
                'recurring__category',
                'recurring__user',
            )
            .order_by('due_date', 'pk')
        )

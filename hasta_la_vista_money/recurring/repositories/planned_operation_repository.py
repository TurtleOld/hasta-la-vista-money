"""Planned dates of recurring operations, read and written lazily."""

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from hasta_la_vista_money.recurring.models import PlannedOperation

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from hasta_la_vista_money.users.models import User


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

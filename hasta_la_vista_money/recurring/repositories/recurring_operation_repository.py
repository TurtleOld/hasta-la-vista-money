"""Reads and writes the recurring schedules themselves."""

from collections.abc import Iterable
from datetime import date
from typing import TYPE_CHECKING, Any

from hasta_la_vista_money.recurring.models import RecurringOperation

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from hasta_la_vista_money.users.models import User


class RecurringOperationRepository:
    """Reads and writes the schedules themselves."""

    def list_for_users(
        self,
        users: Iterable['User'],
    ) -> 'QuerySet[RecurringOperation]':
        """Every schedule readable by the given users."""
        return (
            RecurringOperation.objects.filter(user__in=list(users))
            .select_related('account', 'category', 'user')
            .order_by('name', 'pk')
        )

    def last_anchor_date(self, operation: RecurringOperation) -> date | None:
        """The latest schedule date already stored for this operation."""
        return (
            operation.planned_operations.order_by('-anchor_date')
            .values_list('anchor_date', flat=True)
            .first()
        )

    def create(self, **values: Any) -> RecurringOperation:
        """Store one schedule."""
        return RecurringOperation.objects.create(**values)

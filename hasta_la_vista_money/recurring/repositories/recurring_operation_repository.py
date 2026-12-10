"""Reads and writes the recurring schedules themselves."""

from collections.abc import Iterable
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

    def owned_by(self, user: 'User') -> 'QuerySet[RecurringOperation]':
        """Schedules one user may change: only his own."""
        return RecurringOperation.objects.filter(user=user).select_related(
            'account',
            'category',
            'user',
        )

    def get_for_update(self, pk: int) -> RecurringOperation:
        """The schedule, locked until the surrounding transaction ends.

        Every lifecycle step reads the state it changes under this lock, so
        a schedule paused or completed by one request is not planned again
        by a list request that read its status a moment earlier.

        Only the schedule row itself is locked. The account, the category
        and the owner are read along with it, and locking them too would
        leave this request holding the account a confirmation is about to
        touch: the confirmation holds a planned date and then updates the
        balance of that account, so the pair would wait for each other.
        """
        return (
            RecurringOperation.objects.select_for_update(of=('self',))
            .select_related('account', 'category', 'user')
            .get(pk=pk)
        )

    def create(self, **values: Any) -> RecurringOperation:
        """Store one schedule."""
        return RecurringOperation.objects.create(**values)

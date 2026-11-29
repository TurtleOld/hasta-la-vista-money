"""Django repository for the unified Transaction model.

Provides the data-access layer used by services and views. Methods that
accept a ``type`` parameter return a queryset filtered to incomes or
expenses; without it the queryset spans both.
"""

from datetime import date, datetime, time

from django.db.models import QuerySet
from django.utils import timezone

from hasta_la_vista_money.transactions.models import Transaction
from hasta_la_vista_money.users.models import User


class TransactionRepository:
    """Repository for Transaction model operations."""

    def get_by_id(self, transaction_id: int) -> Transaction:
        """Return the transaction with the given primary key."""
        return Transaction.objects.get(pk=transaction_id)

    def get_by_id_for_update(
        self,
        transaction_id: int,
        *,
        no_key: bool = False,
    ) -> Transaction:
        """Return and lock a transaction for mutation."""
        return (
            Transaction.objects.select_for_update(
                of=('self',),
                no_key=no_key,
            )
            .select_related('account', 'category', 'user')
            .get(pk=transaction_id)
        )

    def get_by_user(
        self,
        user: User,
        type_value: str | None = None,
    ) -> QuerySet[Transaction]:
        """Return transactions for a user with related objects preloaded."""
        qs = Transaction.objects.for_user(user).select_related(
            'user',
            'category',
            'account',
        )
        if type_value is not None:
            qs = qs.filter(type=type_value)
        return qs

    def create_transaction(self, **kwargs: object) -> Transaction:
        """Create a transaction, normalising the ``date`` value."""
        if 'date' in kwargs:
            date_value = kwargs['date']
            if isinstance(date_value, date) and not isinstance(
                date_value,
                datetime,
            ):
                kwargs['date'] = timezone.make_aware(
                    datetime.combine(date_value, time.min),
                )
            elif isinstance(date_value, datetime) and timezone.is_naive(
                date_value,
            ):
                kwargs['date'] = timezone.make_aware(date_value)
        return Transaction.objects.create(**kwargs)

    def filter(self, **kwargs: object) -> QuerySet[Transaction]:
        """Filter transactions by arbitrary criteria."""
        return Transaction.objects.filter(**kwargs)

    def filter_analytical(self, **kwargs: object) -> QuerySet[Transaction]:
        """Filter transactions for analytics, without balance adjustments."""
        return Transaction.objects.without_adjustments().filter(**kwargs)

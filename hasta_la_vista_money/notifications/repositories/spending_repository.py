from collections.abc import Iterable
from datetime import date, datetime
from typing import TYPE_CHECKING

from django.db.models import Q, QuerySet

from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.transactions.models import (
    Transaction,
    TransactionType,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


class SpendingRuleRepository:
    def budgets(
        self,
        users: Iterable['User'],
        periods: Iterable[date],
    ) -> QuerySet[Budget]:
        return (
            Budget.objects.filter(
                user__in=list(users),
                period__in=list(periods),
            )
            .filter(
                Q(category__isnull=True)
                | Q(category__type=TransactionType.EXPENSE),
            )
            .select_related('category', 'user')
            .order_by('pk')
        )

    def expense_transactions(
        self,
        users: Iterable['User'],
        start: datetime,
        end: datetime,
    ) -> QuerySet[Transaction]:
        return (
            Transaction.objects.without_adjustments()
            .filter(
                user__in=list(users),
                type=TransactionType.EXPENSE,
                date__gte=start,
                date__lt=end,
            )
            .select_related(
                'account',
                'category',
                'category__parent_category',
                'user',
            )
            .order_by('date', 'pk')
        )

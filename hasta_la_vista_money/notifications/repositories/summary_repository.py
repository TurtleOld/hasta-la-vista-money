from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from django.db.models import Sum

from hasta_la_vista_money.transactions.models import (
    Transaction,
    TransactionType,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


class NotificationSummaryRepository:
    def totals_by_currency(
        self,
        user: 'User',
        start: datetime,
        end: datetime,
    ) -> dict[str, tuple[Decimal, Decimal]]:
        rows = (
            Transaction.objects.without_adjustments()
            .filter(
                user=user,
                date__gte=start,
                date__lt=end,
            )
            .values('account__currency', 'type')
            .annotate(total=Sum('amount'))
        )
        totals: dict[str, list[Decimal]] = defaultdict(
            lambda: [Decimal(0), Decimal(0)],
        )
        for row in rows:
            currency = str(row['account__currency'] or '')
            amount = Decimal(str(row['total'] or 0))
            if row['type'] == TransactionType.EXPENSE:
                totals[currency][0] += amount
            elif row['type'] == TransactionType.INCOME:
                totals[currency][1] += amount
        return {
            currency: (values[0], values[1])
            for currency, values in sorted(totals.items())
        }

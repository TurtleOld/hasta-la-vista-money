from collections.abc import Iterable
from typing import TYPE_CHECKING

from django.db.models import F, QuerySet

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


class LowBalanceRuleRepository:
    def low_balance_accounts(
        self,
        users: Iterable['User'],
    ) -> QuerySet[Account]:
        return (
            Account.objects.filter(
                user__in=list(users),
                archived_at__isnull=True,
                low_balance_threshold__isnull=False,
                balance__lt=F('low_balance_threshold'),
            )
            .exclude(type_account=constants.ACCOUNT_TYPE_DEPOSIT)
            .select_related('user')
            .order_by('pk')
        )

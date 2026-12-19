from collections.abc import Sequence
from datetime import date, datetime
from typing import TYPE_CHECKING

from django.urls import reverse
from django.utils.translation import gettext as _

from hasta_la_vista_money.notifications.models import Notification
from hasta_la_vista_money.notifications.obligation_messages import (
    format_money,
)
from hasta_la_vista_money.notifications.types import RuleNotification

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.models import (
        NotificationPreference,
    )
    from hasta_la_vista_money.notifications.repositories.low_balance_repository import (  # noqa: E501
        LowBalanceRuleRepository,
    )
    from hasta_la_vista_money.users.models import User


class LowBalanceRule:
    kind = Notification.Kind.LOW_BALANCE
    preference_flag = 'notify_low_balance'
    aggregates_owners = False
    family_enabled = False

    def __init__(
        self,
        low_balance_repository: 'LowBalanceRuleRepository',
    ) -> None:
        self.low_balance_repository = low_balance_repository

    def evaluate(
        self,
        owners: Sequence['User'],
        preference: 'NotificationPreference',
        today: date,
        *,
        now: datetime | None = None,
        is_family: bool = False,
    ) -> list[RuleNotification]:
        del preference, today, now, is_family
        notifications: list[RuleNotification] = []
        for account in self.low_balance_repository.low_balance_accounts(
            owners,
        ):
            threshold = account.low_balance_threshold
            if threshold is None:
                continue
            balance_money = format_money(account.balance, account.currency)
            threshold_money = format_money(threshold, account.currency)
            notifications.append(
                RuleNotification(
                    owner=account.user,
                    kind=self.kind,
                    severity=Notification.Severity.WARNING,
                    dedup_key=f'{self.kind}:{account.pk}',
                    title=str(_('Низкий остаток')),
                    message=_(
                        'На счёте «%(account)s» остаток %(balance)s ниже '
                        'порога %(threshold)s.',
                    )
                    % {
                        'account': account.name_account,
                        'balance': balance_money,
                        'threshold': threshold_money,
                    },
                    masked_message=_(
                        'На счёте «%(account)s» остаток ниже установленного '
                        'порога.',
                    )
                    % {'account': account.name_account},
                    action_url=reverse('finance_account:list'),
                    action_label=str(_('Открыть счёт')),
                    currency=account.currency,
                    payload={
                        'account_id': account.pk,
                        'balance': str(account.balance),
                        'threshold': str(threshold),
                        'is_critical': False,
                    },
                    is_critical=False,
                ),
            )
        return notifications

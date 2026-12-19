from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from django.urls import reverse
from django.utils.translation import gettext as _

from hasta_la_vista_money.core.timezones import local_date
from hasta_la_vista_money.notifications.models import Notification
from hasta_la_vista_money.notifications.obligation_messages import (
    credit_card_grace_level,
    credit_card_grace_masked_message,
    credit_card_grace_message,
)
from hasta_la_vista_money.notifications.types import RuleNotification

if TYPE_CHECKING:
    from core.protocols.services import AccountServiceProtocol
    from hasta_la_vista_money.notifications.models import (
        NotificationPreference,
    )
    from hasta_la_vista_money.notifications.repositories.obligations_repository import (  # noqa: E501
        ObligationsRepository,
    )
    from hasta_la_vista_money.users.models import User


class CreditCardGraceRule:
    kind = Notification.Kind.CREDIT_CARD_GRACE
    preference_flag = 'notify_credit_cards'
    aggregates_owners = False
    family_enabled = True

    def __init__(
        self,
        obligations_repository: 'ObligationsRepository',
        account_service: 'AccountServiceProtocol',
    ) -> None:
        self.obligations_repository = obligations_repository
        self.account_service = account_service

    def evaluate(
        self,
        owners: Sequence['User'],
        preference: 'NotificationPreference',
        today: date,
        *,
        now: datetime | None = None,
        is_family: bool = False,
    ) -> list[RuleNotification]:
        del is_family
        notifications: list[RuleNotification] = []
        for card in self.obligations_repository.credit_cards(owners):
            owner_today = (
                local_date(card.user, now) if now is not None else today
            )
            obligations = (
                self.account_service.get_credit_card_grace_obligations(
                    card,
                    today=owner_today,
                )
            )
            for obligation in obligations:
                remaining = Decimal(str(obligation.amount))
                if remaining <= Decimal(0):
                    continue
                due_date = obligation.due_date
                days_left = (due_date - owner_today).days
                overdue = days_left < 0
                days_value = max(days_left, 0)
                severity = credit_card_grace_level(
                    days_value,
                    overdue,
                    preference.grace_remind_days,
                )
                if severity is None:
                    continue
                action_url = (
                    reverse('finance_account:transfer_money')
                    + '?'
                    + urlencode(
                        {
                            'to_account': card.pk,
                            'amount': f'{remaining:.2f}',
                        },
                    )
                )
                is_critical = severity == Notification.Severity.DANGER
                notifications.append(
                    RuleNotification(
                        owner=card.user,
                        kind=self.kind,
                        severity=severity,
                        dedup_key=(
                            f'{self.kind}:{card.pk}:{obligation.period_key}'
                        ),
                        title=str(_('Кредитная карта')),
                        message=credit_card_grace_message(
                            card.name_account,
                            days_until_due=days_value,
                            overdue=overdue,
                            amount=remaining,
                            currency=obligation.currency,
                        ),
                        masked_message=credit_card_grace_masked_message(
                            card.name_account,
                            days_until_due=days_value,
                            overdue=overdue,
                        ),
                        action_url=action_url,
                        action_label=str(_('Погасить')),
                        currency=obligation.currency,
                        payload={
                            'account_id': card.pk,
                            'month': obligation.month,
                            'grace_end': due_date.isoformat(),
                            'is_critical': is_critical,
                        },
                        is_critical=is_critical,
                    ),
                )
        return notifications

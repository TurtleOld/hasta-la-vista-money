from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.timezones import local_date
from hasta_la_vista_money.notifications.models import Notification
from hasta_la_vista_money.notifications.obligation_messages import (
    format_money,
)
from hasta_la_vista_money.notifications.types import RuleNotification

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.models import (
        NotificationPreference,
    )
    from hasta_la_vista_money.notifications.repositories.obligations_repository import (  # noqa: E501
        ObligationsRepository,
    )
    from hasta_la_vista_money.users.models import User


class DepositMaturityRule:
    kind = Notification.Kind.DEPOSIT_MATURITY
    preference_flag = 'notify_deposits'
    aggregates_owners = False
    family_enabled = True

    def __init__(
        self,
        obligations_repository: 'ObligationsRepository',
    ) -> None:
        self.obligations_repository = obligations_repository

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
        for term in self.obligations_repository.active_deposit_terms(
            owners,
        ):
            owner = term.deposit.account.user
            owner_today = local_date(owner, now) if now is not None else today
            if term.opened_on > owner_today:
                continue
            days_left = (term.matures_on - owner_today).days
            if days_left < 0:
                continue
            if days_left > preference.deposit_remind_days:
                continue
            severity = (
                Notification.Severity.WARNING
                if days_left <= constants.DEPOSIT_MATURITY_CRITICAL_REMIND_DAYS
                else Notification.Severity.INFO
            )
            deposit = term.deposit
            currency = deposit.account.currency
            money = format_money(
                Decimal(str(deposit.account.balance)),
                currency,
            )
            if days_left == 0:
                message = _(
                    'Вклад «%(deposit)s» заканчивается сегодня. '
                    'Сумма: %(amount)s.',
                ) % {'deposit': deposit.name, 'amount': money}
                masked_message = _(
                    'Вклад «%(deposit)s» заканчивается сегодня.',
                ) % {'deposit': deposit.name}
            elif days_left == 1:
                message = _(
                    'Вклад «%(deposit)s» заканчивается завтра. '
                    'Сумма: %(amount)s.',
                ) % {'deposit': deposit.name, 'amount': money}
                masked_message = _(
                    'Вклад «%(deposit)s» заканчивается завтра.',
                ) % {'deposit': deposit.name}
            else:
                message = _(
                    'Вклад «%(deposit)s» заканчивается через %(days)s дн. '
                    'Сумма: %(amount)s.',
                ) % {
                    'deposit': deposit.name,
                    'days': days_left,
                    'amount': money,
                }
                masked_message = _(
                    'Вклад «%(deposit)s» заканчивается через %(days)s дн.',
                ) % {'deposit': deposit.name, 'days': days_left}
            is_critical = severity == Notification.Severity.WARNING
            notifications.append(
                RuleNotification(
                    owner=deposit.account.user,
                    kind=self.kind,
                    severity=severity,
                    dedup_key=(f'{self.kind}:{deposit.pk}:{term.pk}'),
                    title=str(_('Окончание вклада')),
                    message=message,
                    masked_message=masked_message,
                    action_url=deposit.get_absolute_url(),
                    action_label=str(_('Открыть вклад')),
                    currency=currency,
                    payload={
                        'deposit_id': deposit.pk,
                        'term_id': term.pk,
                        'matures_on': term.matures_on.isoformat(),
                        'is_critical': is_critical,
                    },
                    is_critical=is_critical,
                ),
            )
        return notifications


class DepositInterestRule:
    kind = Notification.Kind.DEPOSIT_INTEREST
    preference_flag = 'notify_deposits'
    aggregates_owners = False
    family_enabled = False

    def __init__(
        self,
        obligations_repository: 'ObligationsRepository',
    ) -> None:
        self.obligations_repository = obligations_repository

    def evaluate(
        self,
        owners: Sequence['User'],
        preference: 'NotificationPreference',
        today: date,
        *,
        now: datetime | None = None,
        is_family: bool = False,
    ) -> list[RuleNotification]:
        del preference, is_family
        notifications: list[RuleNotification] = []
        for forecast in self.obligations_repository.pending_interest_forecasts(
            owners,
            today,
        ):
            term = forecast.term
            deposit = term.deposit
            currency = deposit.account.currency
            money = format_money(Decimal(str(forecast.amount)), currency)
            overdue = forecast.payout_on < today
            severity = (
                Notification.Severity.WARNING
                if overdue
                else Notification.Severity.INFO
            )
            payout_label = forecast.payout_on.strftime(
                constants.STATEMENT_DATE_FORMAT,
            )
            if overdue:
                message = _(
                    'Вклад «%(deposit)s»: выплата процентов %(amount)s '
                    'просрочена (%(date)s).',
                ) % {
                    'deposit': deposit.name,
                    'amount': money,
                    'date': payout_label,
                }
                masked_message = _(
                    'Вклад «%(deposit)s»: выплата процентов просрочена.',
                ) % {'deposit': deposit.name}
            else:
                message = _(
                    'Вклад «%(deposit)s»: ожидается выплата процентов '
                    '%(amount)s.',
                ) % {'deposit': deposit.name, 'amount': money}
                masked_message = _(
                    'Вклад «%(deposit)s»: ожидается выплата процентов.',
                ) % {'deposit': deposit.name}
            notifications.append(
                RuleNotification(
                    owner=deposit.account.user,
                    kind=self.kind,
                    severity=severity,
                    dedup_key=f'{self.kind}:{forecast.pk}',
                    title=str(_('Проценты по вкладу')),
                    message=message,
                    masked_message=masked_message,
                    action_url=deposit.get_absolute_url(),
                    action_label=str(_('Открыть вклад')),
                    currency=currency,
                    payload={
                        'deposit_id': deposit.pk,
                        'term_id': term.pk,
                        'forecast_id': forecast.pk,
                        'is_critical': False,
                    },
                    is_critical=False,
                ),
            )
        return notifications

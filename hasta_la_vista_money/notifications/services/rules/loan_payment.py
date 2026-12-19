from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from django.urls import reverse
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.timezones import local_date
from hasta_la_vista_money.notifications.models import Notification
from hasta_la_vista_money.notifications.obligation_messages import (
    format_money,
)
from hasta_la_vista_money.notifications.services.loan_obligations import (
    build_loan_installments,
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


class LoanPaymentRule:
    kind = Notification.Kind.LOAN_PAYMENT
    preference_flag = 'notify_loans'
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
        owners_list = list(owners)
        installments = build_loan_installments(
            self.obligations_repository.loan_schedules(owners_list),
            self.obligations_repository.loan_payments(owners_list),
            now=now,
            today=today,
        )
        notifications: list[RuleNotification] = []
        for installment in installments:
            schedule = installment.schedule
            outstanding = installment.outstanding
            if outstanding <= Decimal(0):
                continue
            owner = schedule.user
            owner_today = local_date(owner, now) if now is not None else today
            due = installment.due_date
            days_left = (due - owner_today).days
            if days_left < 0:
                severity = Notification.Severity.DANGER
                overdue = True
            elif days_left <= preference.loan_remind_days:
                severity = Notification.Severity.WARNING
                overdue = False
            else:
                continue
            currency = schedule.loan.account.currency
            due_label = due.strftime(constants.STATEMENT_DATE_FORMAT)
            money = format_money(outstanding, currency)
            if overdue:
                message = _(
                    'Кредит №%(loan)s: платёж %(amount)s просрочен (%(date)s).',
                ) % {
                    'loan': schedule.loan_id,
                    'amount': money,
                    'date': due_label,
                }
                masked_message = _(
                    'Кредит №%(loan)s: платёж просрочен (%(date)s).',
                ) % {'loan': schedule.loan_id, 'date': due_label}
            else:
                message = _(
                    'Кредит №%(loan)s: платёж %(amount)s ожидается %(date)s.',
                ) % {
                    'loan': schedule.loan_id,
                    'amount': money,
                    'date': due_label,
                }
                masked_message = _(
                    'Кредит №%(loan)s: платёж ожидается %(date)s.',
                ) % {'loan': schedule.loan_id, 'date': due_label}
            notifications.append(
                RuleNotification(
                    owner=owner,
                    kind=self.kind,
                    severity=severity,
                    dedup_key=(f'{self.kind}:{schedule.loan_id}:{schedule.pk}'),
                    title=str(_('Платёж по кредиту')),
                    message=message,
                    masked_message=masked_message,
                    action_url=reverse('loan:list'),
                    action_label=str(_('Открыть кредиты')),
                    currency=currency,
                    payload={
                        'loan_id': schedule.loan_id,
                        'schedule_id': schedule.pk,
                        'is_critical': overdue,
                    },
                    is_critical=overdue,
                ),
            )
        return notifications

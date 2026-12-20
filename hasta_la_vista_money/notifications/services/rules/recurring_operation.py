from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError
from django.urls import reverse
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
    from hasta_la_vista_money.recurring.protocols import (
        RecurringOperationServiceProtocol,
    )
    from hasta_la_vista_money.users.models import User


class RecurringOperationRule:
    kind = Notification.Kind.RECURRING_OPERATION
    preference_flag = 'notify_recurring'
    aggregates_owners = False
    family_enabled = False

    def __init__(
        self,
        obligations_repository: 'ObligationsRepository',
        recurring_service: 'RecurringOperationServiceProtocol',
    ) -> None:
        self.obligations_repository = obligations_repository
        self.recurring_service = recurring_service

    def prepare(
        self,
        owners: Sequence['User'],
        preference: 'NotificationPreference',
        today: date,
        *,
        now: datetime | None = None,
        is_family: bool = False,
    ) -> None:
        del is_family
        owners_list = sorted(owners, key=lambda owner: owner.pk)
        if not owners_list:
            return
        rule_today = (
            local_date(owners_list[0], now) if now is not None else today
        )
        until = rule_today + timedelta(days=preference.recurring_remind_days)
        for operation in self.obligations_repository.recurring_operations(
            owners_list,
        ):
            owner_today = (
                local_date(operation.user, now)
                if now is not None
                else rule_today
            )
            try:
                self.recurring_service.ensure_planned(
                    operation,
                    owner_today,
                    end_date=until,
                )
            except ValidationError:
                continue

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
        rule_today = (
            local_date(owners_list[0], now)
            if now is not None and owners_list
            else today
        )
        until = rule_today + timedelta(days=preference.recurring_remind_days)
        notifications: list[RuleNotification] = []
        for planned in self.obligations_repository.expected_planned_operations(
            owners_list,
            due_to=until,
        ):
            recurring = planned.recurring
            owner = recurring.user
            owner_today = (
                local_date(owner, now) if now is not None else rule_today
            )
            days_left = (planned.due_date - owner_today).days
            if days_left < 0:
                overdue_days = -days_left
                severity = (
                    Notification.Severity.DANGER
                    if overdue_days > constants.RECURRING_OVERDUE_DANGER_DAYS
                    else Notification.Severity.WARNING
                )
            elif days_left <= preference.recurring_remind_days:
                severity = Notification.Severity.INFO
            else:
                continue
            currency = planned.snapshot_currency
            money = format_money(Decimal(str(planned.amount)), currency)
            due_label = planned.due_date.strftime(
                constants.STATEMENT_DATE_FORMAT,
            )
            if days_left < 0:
                message = _(
                    'Регулярная операция «%(name)s» просрочена с %(date)s. '
                    'Сумма: %(amount)s.',
                ) % {
                    'name': recurring.name,
                    'date': due_label,
                    'amount': money,
                }
                masked_message = _(
                    'Регулярная операция «%(name)s» просрочена с %(date)s.',
                ) % {'name': recurring.name, 'date': due_label}
            else:
                message = _(
                    'Регулярная операция «%(name)s» ожидается %(date)s. '
                    'Сумма: %(amount)s.',
                ) % {
                    'name': recurring.name,
                    'date': due_label,
                    'amount': money,
                }
                masked_message = _(
                    'Регулярная операция «%(name)s» ожидается %(date)s.',
                ) % {'name': recurring.name, 'date': due_label}
            notifications.append(
                RuleNotification(
                    owner=owner,
                    kind=self.kind,
                    severity=severity,
                    dedup_key=f'{self.kind}:{planned.pk}',
                    title=str(_('Регулярная операция')),
                    message=message,
                    masked_message=masked_message,
                    action_url=reverse('recurring:list'),
                    action_label=str(_('Открыть регулярные операции')),
                    currency=currency,
                    payload={
                        'planned_id': planned.pk,
                        'recurring_id': planned.recurring_id,
                        'is_critical': (
                            severity == Notification.Severity.DANGER
                        ),
                    },
                    is_critical=severity == Notification.Severity.DANGER,
                ),
            )
        return notifications

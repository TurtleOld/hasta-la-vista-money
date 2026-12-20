from collections import defaultdict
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
from hasta_la_vista_money.notifications.services.loan_obligations import (
    build_loan_installments,
)
from hasta_la_vista_money.notifications.types import RuleNotification
from hasta_la_vista_money.transactions.models import TransactionType

if TYPE_CHECKING:
    from core.protocols.services import AccountServiceProtocol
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


class CashflowGapRule:
    kind = Notification.Kind.CASHFLOW_GAP
    preference_flag = 'notify_cashflow_gap'
    aggregates_owners = True
    family_enabled = True

    def __init__(
        self,
        obligations_repository: 'ObligationsRepository',
        account_service: 'AccountServiceProtocol',
        recurring_service: 'RecurringOperationServiceProtocol',
    ) -> None:
        self.obligations_repository = obligations_repository
        self.account_service = account_service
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
        horizon_end = today + timedelta(days=preference.cashflow_horizon_days)
        for operation in self.obligations_repository.recurring_operations(
            owners_list,
        ):
            owner_today = (
                local_date(operation.user, now) if now is not None else today
            )
            try:
                self.recurring_service.ensure_planned(
                    operation,
                    owner_today,
                    end_date=horizon_end,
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
        base_today = today
        horizon_end = base_today + timedelta(
            days=preference.cashflow_horizon_days,
        )
        mandatory: dict[str, Decimal] = defaultdict(lambda: Decimal(0))

        self._add_credit_card_grace(
            owners_list,
            base_today,
            horizon_end,
            mandatory,
            now=now,
        )
        self._add_loan_payments(
            owners_list,
            base_today,
            horizon_end,
            mandatory,
            now=now,
        )
        self._add_recurring_expenses(
            owners_list,
            base_today,
            horizon_end,
            mandatory,
        )
        balances = self.obligations_repository.liquid_balances_by_currency(
            owners_list,
        )
        notifications: list[RuleNotification] = []
        for currency in sorted(mandatory):
            required = mandatory[currency]
            if required <= Decimal(0):
                continue
            liquid = balances.get(currency, Decimal(0))
            if required <= liquid:
                continue
            shortfall = required - liquid
            horizon_label = horizon_end.strftime(
                constants.STATEMENT_DATE_FORMAT,
            )
            message = _(
                'Кассовый разрыв до %(date)s: обязательные платежи '
                '%(mandatory)s, ликвидный остаток %(liquid)s, '
                'не хватает %(shortfall)s.',
            ) % {
                'date': horizon_label,
                'mandatory': format_money(required, currency),
                'liquid': format_money(liquid, currency),
                'shortfall': format_money(shortfall, currency),
            }
            notifications.append(
                RuleNotification(
                    owner=owners_list[0] if len(owners_list) == 1 else None,
                    kind=self.kind,
                    severity=Notification.Severity.DANGER,
                    dedup_key=f'{self.kind}:{currency}',
                    title=str(_('Кассовый разрыв')),
                    message=message,
                    masked_message=str(
                        _(
                            'Кассовый разрыв: обязательных платежей больше, '
                            'чем ликвидного остатка.',
                        ),
                    ),
                    action_url=reverse('users:statistics'),
                    action_label=str(_('Открыть календарь платежей')),
                    currency=currency,
                    payload={
                        'mandatory': str(required),
                        'liquid': str(liquid),
                        'shortfall': str(shortfall),
                        'is_critical': True,
                    },
                    is_critical=True,
                ),
            )
        return notifications

    def _add_credit_card_grace(
        self,
        owners: list['User'],
        today: date,
        horizon_end: date,
        mandatory: dict[str, Decimal],
        *,
        now: datetime | None = None,
    ) -> None:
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
                if today <= obligation.due_date <= horizon_end:
                    mandatory[obligation.currency] += remaining

    def _add_loan_payments(
        self,
        owners: list['User'],
        today: date,
        horizon_end: date,
        mandatory: dict[str, Decimal],
        *,
        now: datetime | None = None,
    ) -> None:
        installments = build_loan_installments(
            self.obligations_repository.loan_schedules(owners),
            self.obligations_repository.loan_payments(owners),
            now=now,
            today=today,
        )
        for installment in installments:
            outstanding = installment.outstanding
            if outstanding <= Decimal(0):
                continue
            if not (today <= installment.due_date <= horizon_end):
                continue
            currency = installment.schedule.loan.account.currency
            mandatory[currency] += outstanding

    def _add_recurring_expenses(
        self,
        owners: list['User'],
        today: date,
        horizon_end: date,
        mandatory: dict[str, Decimal],
    ) -> None:
        if not owners:
            return
        for planned in self.obligations_repository.expected_planned_operations(
            owners,
            due_from=today,
            due_to=horizon_end,
            operation_type=TransactionType.EXPENSE,
        ):
            mandatory[planned.snapshot_currency] += Decimal(
                str(planned.amount),
            )

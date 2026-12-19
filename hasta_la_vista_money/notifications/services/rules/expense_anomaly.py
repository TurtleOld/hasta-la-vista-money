from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.timezones import local_date
from hasta_la_vista_money.notifications.models import Notification
from hasta_la_vista_money.notifications.obligation_messages import (
    format_money,
)
from hasta_la_vista_money.notifications.services.rules.periods import (
    add_months,
    local_month_bounds,
    month_days,
    month_start,
    owner_today,
)
from hasta_la_vista_money.notifications.types import RuleNotification

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.models import (
        NotificationPreference,
    )
    from hasta_la_vista_money.notifications.repositories.spending_repository import (  # noqa: E501
        SpendingRuleRepository,
    )
    from hasta_la_vista_money.users.models import User


class ExpenseAnomalyRule:
    kind = Notification.Kind.EXPENSE_ANOMALY
    preference_flag = 'notify_anomalies'
    aggregates_owners = False
    family_enabled = False

    def __init__(self, spending_repository: 'SpendingRuleRepository') -> None:
        self.spending_repository = spending_repository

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
        for owner in owners:
            notifications.extend(
                self._evaluate_owner(owner, today, now),
            )
        return notifications

    def _evaluate_owner(
        self,
        owner: 'User',
        today: date,
        now: datetime | None,
    ) -> list[RuleNotification]:
        evaluation_now = now or timezone.now()
        owner_day = owner_today(owner, today, now)
        current_month = month_start(owner_day)
        previous_months = [
            add_months(current_month, offset)
            for offset in range(
                -constants.EXPENSE_ANOMALY_HISTORY_MONTHS,
                0,
            )
        ]
        start, _start = local_month_bounds(owner, previous_months[0])
        _end, month_end = local_month_bounds(owner, current_month)
        del _start, _end
        end = min(month_end, evaluation_now)
        totals: dict[
            tuple[int, str, str],
            dict[date, Decimal],
        ] = defaultdict(lambda: defaultdict(lambda: Decimal(0)))
        for transaction in self.spending_repository.expense_transactions(
            [owner],
            start,
            end,
        ):
            category = transaction.category
            if category.system_kind:
                continue
            root = category.parent_category or category
            transaction_month = month_start(
                local_date(owner, transaction.date),
            )
            totals[(root.pk, root.name, transaction.account.currency)][
                transaction_month
            ] += transaction.amount
        notifications: list[RuleNotification] = []
        days_in_month = month_days(current_month)
        for (
            root_id,
            category_name,
            currency,
        ), month_totals in totals.items():
            current = month_totals.get(current_month, Decimal(0))
            if current <= 0:
                continue
            history = [
                month_totals.get(month, Decimal(0)) for month in previous_months
            ]
            active_history = [value for value in history if value > 0]
            if len(active_history) < (
                constants.EXPENSE_ANOMALY_MIN_HISTORY_MONTHS
            ):
                continue
            average = sum(history, Decimal(0)) / Decimal(
                constants.EXPENSE_ANOMALY_HISTORY_MONTHS,
            )
            if owner_day.day < constants.EXPENSE_ANOMALY_DIRECT_DAY:
                projected = (
                    current * Decimal(days_in_month) / Decimal(owner_day.day)
                )
                message = _(
                    'Расходы по категории «%(category)s» могут превысить '
                    'обычные: прогноз %(amount)s против среднего '
                    '%(average)s.',
                ) % {
                    'category': category_name,
                    'amount': format_money(projected, currency),
                    'average': format_money(average, currency),
                }
                masked_message = _(
                    'Расходы по категории «%(category)s» могут превысить '
                    'обычные.',
                ) % {'category': category_name}
            else:
                projected = current
                message = _(
                    'Расходы по категории «%(category)s» выше обычных: '
                    '%(amount)s против среднего %(average)s.',
                ) % {
                    'category': category_name,
                    'amount': format_money(projected, currency),
                    'average': format_money(average, currency),
                }
                masked_message = _(
                    'Расходы по категории «%(category)s» выше обычных.',
                ) % {'category': category_name}
            threshold_ratio = Decimal(
                constants.ONE_HUNDRED
                + constants.EXPENSE_ANOMALY_THRESHOLD_PERCENT,
            ) / Decimal(constants.ONE_HUNDRED)
            excess = projected - average
            if projected <= average * threshold_ratio:
                continue
            if excess <= constants.EXPENSE_ANOMALY_MIN_EXCESS:
                continue
            last_day = current_month.replace(day=days_in_month)
            query = urlencode(
                {
                    'type': 'expense',
                    'category': f'expense-{root_id}',
                    'date_from': current_month.isoformat(),
                    'date_to': last_day.isoformat(),
                },
            )
            notifications.append(
                RuleNotification(
                    owner=owner,
                    kind=self.kind,
                    severity=Notification.Severity.WARNING,
                    dedup_key=(
                        f'{self.kind}:{root_id}:{currency}:'
                        f'{current_month.strftime("%Y-%m")}'
                    ),
                    title=str(_('Аномалия расходов')),
                    message=message,
                    masked_message=masked_message,
                    action_url=f'{reverse("finances")}?{query}',
                    action_label=str(_('Открыть финансы')),
                    currency=currency,
                    payload={
                        'category_id': root_id,
                        'category_name': category_name,
                        'month': current_month.strftime('%Y-%m'),
                        'currency': currency,
                        'current': str(current),
                        'projected': str(projected),
                        'average': str(average),
                        'excess': str(excess),
                        'threshold_percent': (
                            constants.EXPENSE_ANOMALY_THRESHOLD_PERCENT
                        ),
                        'is_critical': False,
                    },
                    is_critical=False,
                ),
            )
        return notifications

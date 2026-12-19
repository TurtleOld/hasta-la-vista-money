from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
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
from hasta_la_vista_money.notifications.services.rules.periods import (
    local_month_bounds,
    month_days,
    month_start,
    owner_today,
)
from hasta_la_vista_money.notifications.types import RuleNotification

if TYPE_CHECKING:
    from hasta_la_vista_money.budget.models import Budget
    from hasta_la_vista_money.notifications.models import (
        NotificationPreference,
    )
    from hasta_la_vista_money.notifications.repositories.spending_repository import (  # noqa: E501
        SpendingRuleRepository,
    )
    from hasta_la_vista_money.users.models import User


@dataclass(frozen=True)
class _BudgetGroup:
    period: date
    currency: str
    category_id: int | None
    label: str
    limit: Decimal
    alert_threshold: int
    dedup_suffix: str
    budget_ids: tuple[int, ...]
    owner: 'User | None'


class BudgetLimitRule:
    kind = Notification.Kind.BUDGET_LIMIT
    preference_flag = 'notify_budget'
    aggregates_owners = True
    family_enabled = True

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
        del preference
        owners_list = list(owners)
        if not owners_list:
            return []
        category_periods = {
            owner.pk: month_start(owner_today(owner, today, now))
            for owner in owners_list
        }
        calendar_owner = self._overall_calendar_owner(owners_list)
        overall_today = (
            local_date(calendar_owner, now) if now is not None else today
        )
        overall_period = month_start(overall_today)
        fetch_periods = set(category_periods.values()) | {overall_period}
        budgets = list(
            self.spending_repository.budgets(owners_list, fetch_periods),
        )
        if not budgets:
            return []
        overall_fact: dict[tuple[date, str], Decimal] = defaultdict(
            lambda: Decimal(0),
        )
        category_fact: dict[tuple[date, str, int], Decimal] = defaultdict(
            lambda: Decimal(0),
        )
        overall_start, overall_end = local_month_bounds(
            calendar_owner,
            overall_period,
        )
        bounds = [
            local_month_bounds(owner, category_periods[owner.pk])
            for owner in owners_list
        ]
        bounds.append((overall_start, overall_end))
        start = min(item[0] for item in bounds)
        end = max(item[1] for item in bounds)
        category_period_set = set(category_periods.values())
        for transaction in self.spending_repository.expense_transactions(
            owners_list,
            start,
            end,
        ):
            currency = transaction.account.currency
            if overall_start <= transaction.date < overall_end:
                overall_fact[(overall_period, currency)] += transaction.amount
            transaction_period = month_start(
                local_date(transaction.user, transaction.date),
            )
            if transaction_period not in category_period_set:
                continue
            category = transaction.category
            root_id = category.parent_category_id or category.pk
            category_fact[(transaction_period, currency, root_id)] += (
                transaction.amount
            )
        groups = self._group_budgets(
            budgets,
            owners_list,
            overall_period,
        )
        notifications: list[RuleNotification] = []
        for group in groups:
            if group.limit <= 0:
                continue
            fact = (
                overall_fact[(group.period, group.currency)]
                if group.category_id is None
                else category_fact[
                    (group.period, group.currency, group.category_id)
                ]
            )
            rule_today = (
                overall_today
                if group.category_id is None
                else owner_today(group.owner, today, now)
            )
            candidate = self._candidate(
                group,
                fact,
                rule_today,
                is_family=is_family,
            )
            if candidate is not None:
                notifications.append(candidate)
        return notifications

    @staticmethod
    def _overall_calendar_owner(owners: Sequence['User']) -> 'User':
        return min(owners, key=lambda owner: owner.pk)

    def _group_budgets(
        self,
        budgets: list['Budget'],
        owners: Sequence['User'],
        overall_period: date,
    ) -> list[_BudgetGroup]:
        grouped: dict[tuple[date, str], list[Budget]] = defaultdict(list)
        category_groups: list[_BudgetGroup] = []
        include_owner = len({owner.pk for owner in owners}) > 1
        for budget in budgets:
            category = budget.category
            if category is None:
                if budget.period == overall_period:
                    grouped[(budget.period, budget.currency)].append(budget)
                continue
            label = (
                f'{budget.user.username}: {category.name}'
                if include_owner
                else category.name
            )
            category_groups.append(
                _BudgetGroup(
                    period=budget.period,
                    currency=budget.currency,
                    category_id=category.pk,
                    label=label,
                    limit=budget.amount_limit,
                    alert_threshold=budget.alert_threshold,
                    dedup_suffix=f'category:{budget.pk}',
                    budget_ids=(budget.pk,),
                    owner=budget.user,
                ),
            )
        for (period, currency), items in grouped.items():
            category_groups.append(
                _BudgetGroup(
                    period=period,
                    currency=currency,
                    category_id=None,
                    label=str(_('Общий лимит')),
                    limit=sum(
                        (item.amount_limit for item in items),
                        Decimal(0),
                    ),
                    alert_threshold=max(item.alert_threshold for item in items),
                    dedup_suffix=(
                        f'overall:{currency}:{period.strftime("%Y-%m")}'
                    ),
                    budget_ids=tuple(item.pk for item in items),
                    owner=items[0].user if len(items) == 1 else None,
                ),
            )
        return category_groups

    def _candidate(
        self,
        group: _BudgetGroup,
        fact: Decimal,
        today: date,
        *,
        is_family: bool,
    ) -> RuleNotification | None:
        percent = fact / group.limit * Decimal(constants.ONE_HUNDRED)
        money_fact = format_money(fact, group.currency)
        money_limit = format_money(group.limit, group.currency)
        if percent >= Decimal(constants.ONE_HUNDRED):
            severity = Notification.Severity.DANGER
            is_critical = True
            state = 'exceeded'
            message = _(
                'Лимит «%(label)s» превышен: %(fact)s из %(limit)s '
                '(%(percent).1f%%).',
            ) % {
                'label': group.label,
                'fact': money_fact,
                'limit': money_limit,
                'percent': percent,
            }
            masked_message = _('Лимит «%(label)s» превышен.') % {
                'label': group.label,
            }
        elif percent >= Decimal(group.alert_threshold):
            severity = Notification.Severity.WARNING
            is_critical = False
            state = 'threshold'
            message = _(
                'Лимит «%(label)s» использован на %(percent).1f%%: '
                '%(fact)s из %(limit)s.',
            ) % {
                'label': group.label,
                'percent': percent,
                'fact': money_fact,
                'limit': money_limit,
            }
            masked_message = _(
                'Лимит «%(label)s» достиг порога предупреждения.',
            ) % {'label': group.label}
        elif self._is_burn_rate(group, percent, today):
            severity = Notification.Severity.INFO
            is_critical = False
            state = 'burn_rate'
            elapsed = self._elapsed_percent(group.period, today)
            message = _(
                'Лимит «%(label)s» расходуется быстрее месяца: '
                '%(percent).1f%% за %(elapsed).1f%% прошедших дней '
                '(%(fact)s из %(limit)s).',
            ) % {
                'label': group.label,
                'percent': percent,
                'elapsed': elapsed,
                'fact': money_fact,
                'limit': money_limit,
            }
            masked_message = _(
                'Лимит «%(label)s» расходуется быстрее месяца.',
            ) % {'label': group.label}
        else:
            return None
        return RuleNotification(
            owner=group.owner,
            kind=self.kind,
            severity=severity,
            dedup_key=f'{self.kind}:{group.dedup_suffix}',
            title=str(_('Лимит бюджета')),
            message=message,
            masked_message=masked_message,
            action_url=(
                f'{reverse("budget:list")}?scope=family'
                if is_family
                else reverse('budget:list')
            ),
            action_label=str(_('Открыть бюджет')),
            currency=group.currency,
            payload={
                'budget_ids': list(group.budget_ids),
                'budget_id': (
                    group.budget_ids[0] if len(group.budget_ids) == 1 else None
                ),
                'category_id': group.category_id,
                'period': group.period.isoformat(),
                'currency': group.currency,
                'fact': str(fact),
                'limit': str(group.limit),
                'percent': round(float(percent), 2),
                'state': state,
                'is_critical': is_critical,
            },
            is_critical=is_critical,
        )

    def _is_burn_rate(
        self,
        group: _BudgetGroup,
        percent: Decimal,
        today: date,
    ) -> bool:
        if month_start(today) != group.period:
            return False
        if today.day <= constants.BUDGET_BURN_RATE_START_DAY:
            return False
        if percent < Decimal(constants.BUDGET_BURN_RATE_MIN_USED_PERCENT):
            return False
        if percent >= Decimal(group.alert_threshold):
            return False
        elapsed = self._elapsed_percent(group.period, today)
        lead = Decimal(constants.BUDGET_BURN_RATE_LEAD_PERCENT)
        return percent > elapsed + lead

    @staticmethod
    def _elapsed_percent(period: date, today: date) -> Decimal:
        days = month_days(period)
        return (
            Decimal(today.day)
            / Decimal(days)
            * Decimal(
                constants.ONE_HUNDRED,
            )
        )

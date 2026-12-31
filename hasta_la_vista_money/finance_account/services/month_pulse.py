"""Month pulse card data for the accounts dashboard."""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, TypedDict
from urllib.parse import urlencode

from django.urls import reverse

from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.protocols.services import (
    BudgetServiceProtocol,
)
from hasta_la_vista_money.budget.services.budget import get_categories
from hasta_la_vista_money.core.ids import positive_int
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.dashboard_kpis import (
    get_dashboard_month_kpis,
)
from hasta_la_vista_money.users.services.groups import readable_groups

if TYPE_CHECKING:
    from django.contrib.auth.models import Group


class MonthPulseDict(TypedDict):
    """Month pulse KPIs with display signs and budget progress."""

    period_start: date
    income: Decimal
    income_abs: Decimal
    income_sign: str
    expenses: Decimal
    expenses_abs: Decimal
    expenses_sign: str
    net_result: Decimal
    net_result_abs: Decimal
    net_result_sign: str
    currency: str
    budget_limit: Decimal | None
    budget_spent: Decimal
    budget_pct: int
    budget_bar_value: int
    budget_over: bool
    budget_url: str
    budget_group_selected: bool


def _budget_url(currency: str, group_id: str | None) -> str:
    params = {'currency': currency}
    if group_id and group_id != 'my':
        params['group_id'] = group_id
    return f'{reverse("budget:list")}?{urlencode(params)}'


class MonthPulseService:
    """Build current-month KPIs and total budget progress."""

    def __init__(self, budget_service: BudgetServiceProtocol) -> None:
        self.budget_service = budget_service

    def build_context(
        self,
        user: User,
        users: Iterable[User],
        currency: str,
        *,
        group_id: str | None = None,
    ) -> MonthPulseDict:
        users_list = list(users)
        kpis = get_dashboard_month_kpis(
            user,
            users_list,
            currency=currency,
        )
        expense_categories = list(
            get_categories(user, 'expense', users=users_list),
        )
        group: Group | None = None
        group_pk = positive_int(group_id) if group_id else None
        if group_pk is not None:
            group = readable_groups(user).filter(pk=group_pk).first()
        overview = self.budget_service.aggregate_budget_limit_overview(
            user=user,
            months=[kpis['period_start']],
            expense_categories=expense_categories,
            currency=currency,
            users=users_list,
            group=group,
        )
        progress = overview['monthly_limits'][0]
        limit = progress['limit']
        budget_limit = limit if limit > constants.ZERO else None
        budget_spent = progress['fact']
        if budget_limit is not None:
            raw_pct = round(
                budget_spent / budget_limit * constants.PERCENTAGE_MULTIPLIER,
            )
            budget_pct = max(raw_pct, 0)
            budget_bar_value = min(budget_pct, 100)
            budget_over = budget_spent > budget_limit
        else:
            budget_pct = 0
            budget_bar_value = 0
            budget_over = False

        income = kpis['income']
        expenses = kpis['expenses']
        net_result = kpis['net_result']
        return {
            'period_start': kpis['period_start'],
            'income': income,
            'income_abs': abs(income),
            'income_sign': (
                constants.MONEY_PLUS_SIGN
                if income >= constants.ZERO
                else constants.MONEY_MINUS_SIGN
            ),
            'expenses': expenses,
            'expenses_abs': abs(expenses),
            'expenses_sign': (
                constants.MONEY_PLUS_SIGN
                if expenses < constants.ZERO
                else constants.MONEY_MINUS_SIGN
            ),
            'net_result': net_result,
            'net_result_abs': abs(net_result),
            'net_result_sign': (
                constants.MONEY_PLUS_SIGN
                if net_result >= constants.ZERO
                else constants.MONEY_MINUS_SIGN
            ),
            'currency': currency,
            'budget_limit': budget_limit,
            'budget_spent': budget_spent,
            'budget_pct': budget_pct,
            'budget_bar_value': budget_bar_value,
            'budget_over': budget_over,
            'budget_url': _budget_url(currency, group_id),
            'budget_group_selected': group is not None,
        }

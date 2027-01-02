"""Aggregation service used by the budget module.

After the income/expense merge this service depends on a single
``TransactionRepository`` and ``Category`` model from the
``transactions`` app, discriminating rows by ``type``.
"""

from calendar import monthrange
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from dateutil.relativedelta import relativedelta
from django.contrib.auth.models import Group
from django.db import transaction
from django.db.models import Case, DateTimeField, Q, QuerySet, Sum, When
from django.db.models.functions import TruncMonth
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from typing_extensions import TypedDict

from core.protocols.services import AccountServiceProtocol
from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget, DebtPlan
from hasta_la_vista_money.budget.repositories import (
    BudgetRepository,
    DebtPlanRepository,
)
from hasta_la_vista_money.budget.services.category_tree import (
    ancestor_ids,
    branch_root_id,
    build_category_maps,
    category_tree_maps,
    category_tree_maps_from_categories,
    drop_shadowed_category_budgets,
    subtree_ids,
)
from hasta_la_vista_money.budget.services.pace import (
    daily_allowance,
    is_burn_rate_exceeded,
    remaining_days_in_month,
)
from hasta_la_vista_money.core.timezones import (
    local_date,
    user_month_bounds,
    user_timezone,
)
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.finance_account.repositories import (
    AccountRepository,
    TransferMoneyLogRepository,
)
from hasta_la_vista_money.finance_account.services.credit_debt import (
    card_debt_for_balance,
)
from hasta_la_vista_money.loan.models import Loan
from hasta_la_vista_money.loan.repositories import (
    LoanRepository,
    PaymentMakeLoanRepository,
    PaymentScheduleRepository,
)
from hasta_la_vista_money.recurring.repositories import (
    PlannedOperationRepository,
)
from hasta_la_vista_money.transactions.models import Category, TransactionType
from hasta_la_vista_money.transactions.repositories import TransactionRepository
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from hasta_la_vista_money.finance_account.services.protocols import (
        BalanceHistoryServiceProtocol,
    )


class ExpenseDataRowDict(TypedDict):
    """Expense data row."""

    category: str
    category_id: int
    fact: list[Decimal]
    plan: list[Decimal]
    diff: list[Decimal]
    percent: list[float | None]


class IncomeDataRowDict(TypedDict):
    """Income data row."""

    category: str
    category_id: int
    fact: list[Decimal]
    plan: list[Decimal]
    diff: list[Decimal]
    percent: list[float | None]


class BudgetChartDataDict(TypedDict):
    """Budget chart data."""

    chart_labels: list[str]
    chart_plan_execution_income: list[float | None]
    chart_plan_execution_expense: list[float | None]
    chart_balance: list[float]


class BudgetMatrixCellDict(TypedDict):
    """Cell of the multi-month budget matrix."""

    month: date
    fact: Decimal
    plan: Decimal
    own_plan: Decimal
    diff: Decimal
    percent: float | None
    progress_width: float
    status: str
    has_child_limits: bool
    has_ancestor_plan: bool


class BudgetMatrixRowDict(TypedDict):
    """Category row (with nested children) of the budget matrix."""

    category_id: int
    parent_id: int | None
    name: str
    owner_username: str
    depth: int
    progress_prefix: str
    cells: list[BudgetMatrixCellDict]
    children: list['BudgetMatrixRowDict']


class BudgetMatrixDict(TypedDict):
    """Multi-month budget matrix."""

    type: str
    months: list[date]
    rows: list[BudgetMatrixRowDict]
    total_cells: list[BudgetMatrixCellDict]


class BudgetTrendsMonthDict(TypedDict):
    """Fact and plan comparison for one month of the trends tab."""

    month: date
    income_fact: Decimal
    income_plan: Decimal
    expense_fact: Decimal
    expense_plan: Decimal
    income_percent: float | None
    expense_percent: float | None


class BudgetTrendsDict(TypedDict):
    """Plan execution chart and fact/plan table for the trends tab."""

    labels: list[str]
    income_percent: list[float | None]
    expense_percent: list[float | None]
    months: list[BudgetTrendsMonthDict]


class BudgetProgressDict(TypedDict):
    """Budget limit progress for one month or category."""

    period: date
    category: str
    category_id: int | None
    fact: Decimal
    limit: Decimal
    remaining: Decimal | None
    percent: float
    progress_width: float
    status: str
    alert_threshold: int


class BudgetLimitOverviewDict(TypedDict):
    """Budget limit progress data for the budget page."""

    current_month: date | None
    monthly_limits: list[BudgetProgressDict]
    category_limits: list[BudgetProgressDict]


class MonthBudgetCategoryDict(TypedDict):
    """Category node of the selected month budget tree."""

    category_id: int | None
    parent_id: int | None
    name: str
    owner_id: int | None
    owner_username: str | None
    fact: Decimal
    direct_fact: Decimal
    direct_avg_3m: Decimal
    limit: Decimal
    own_limit: Decimal
    has_child_limits: bool
    has_ancestor_plan: bool
    avg_3m: Decimal
    recurring_amount: Decimal
    remaining: Decimal | None
    percent: float
    progress_width: float
    status: str
    alert_threshold: int
    daily_allowance: Decimal | None
    is_fast_pace: bool
    is_other: bool
    is_mandatory: bool
    can_toggle_mandatory: bool
    transactions_url: str | None
    children: list['MonthBudgetCategoryDict']


class MonthDebtDict(TypedDict):
    """One loan or credit-card row of the month debt section."""

    target_type: str
    target_id: int
    name: str
    owner_id: int
    owner_username: str
    suggested_amount: Decimal
    total_debt: Decimal | None
    plan: Decimal
    fact: Decimal
    has_manual_plan: bool
    is_own: bool


class ClosedMonthReviewItemDict(TypedDict):
    """Category entry in the closed-month review."""

    name: str
    owner_username: str | None
    fact: Decimal
    plan: Decimal
    delta: Decimal
    transactions_url: str | None


class ClosedMonthReviewDict(TypedDict):
    """Retrospective summary for a past calendar month."""

    planned_count: int
    within_budget_count: int
    planned_total: Decimal
    actual_total: Decimal
    diff: Decimal
    abs_diff: Decimal
    top_saved: list[ClosedMonthReviewItemDict]
    top_overspent: list[ClosedMonthReviewItemDict]


class MonthBudgetDict(TypedDict):
    """Aggregated budget for one calendar month."""

    period: date
    currency: str
    income_plan: Decimal
    income_fact: Decimal
    expense_plan: Decimal
    expense_fact: Decimal
    overall_limit: Decimal | None
    overall_alert_threshold: int
    effective_expense_plan: Decimal
    free_balance_plan: Decimal
    free_balance_fact: Decimal
    expense_categories: list[MonthBudgetCategoryDict]
    mandatory_categories: list[MonthBudgetCategoryDict]
    flexible_categories: list[MonthBudgetCategoryDict]
    mandatory_fact: Decimal
    mandatory_plan: Decimal
    flexible_fact: Decimal
    flexible_plan: Decimal
    remaining_days: int
    header_daily_allowance: Decimal | None
    income_categories: list[MonthBudgetCategoryDict]
    debts: list[MonthDebtDict]
    debt_plan: Decimal
    debt_fact: Decimal
    has_debts: bool
    closed_month_review: ClosedMonthReviewDict | None


class AutofillEntryDict(TypedDict):
    """One category budget proposed by an autofill source."""

    category_id: int
    name: str
    type: str
    amount_limit: Decimal
    alert_threshold: int


class BudgetAutofillPreviewDict(TypedDict):
    """What an autofill run would change and the totals it would produce."""

    month: date
    currency: str
    source: str
    mode: str
    categories_count: int
    expense_count: int
    income_count: int
    expense_total: Decimal
    income_total: Decimal
    overall_limit: Decimal | None
    overall_alert_threshold: int | None
    overall_target: str | None
    overall_applied: bool
    reset_categories_count: int
    overall_reset: bool
    entries: list[AutofillEntryDict]
    source_empty: bool


class BudgetOptimizationCandidateDict(TypedDict):
    """One flexible expense category eligible for optimization."""

    category_id: int
    name: str
    parent_name: str | None
    owner_username: str
    owner_id: int
    current_plan: Decimal
    avg_3m: Decimal
    excess_over_avg: Decimal
    best_month_fact: Decimal | None
    best_month_target: Decimal | None
    step_minus_10: Decimal
    step_minus_20: Decimal


class BudgetOptimizationPreviewDict(TypedDict):
    """Preview payload for the budget optimization simulator."""

    month: date
    currency: str
    current_free_balance_plan: Decimal
    overall_limit: Decimal | None
    default_target: Decimal
    flexible_plan_total: Decimal
    candidates: list[BudgetOptimizationCandidateDict]
    has_candidates: bool


class BudgetOptimizationResultDict(TypedDict):
    """Result summary after applying budget optimization changes."""

    updated_count: int
    saved_total: Decimal


class AggregateBudgetDataDict(TypedDict):
    """Aggregated budget data."""

    months: list[date]
    expense_data: list[ExpenseDataRowDict]
    total_fact_expense: list[Decimal]
    total_plan_expense: list[Decimal]
    income_data: list[IncomeDataRowDict]
    total_fact_income: list[Decimal]
    total_plan_income: list[Decimal]
    chart_data: BudgetChartDataDict
    budget_limit_overview: BudgetLimitOverviewDict


class AggregateExpenseTableDict(TypedDict):
    """Aggregated expense table data."""

    months: list[date]
    expense_data: list[ExpenseDataRowDict]
    total_fact_expense: list[Decimal]
    total_plan_expense: list[Decimal]


class AggregateIncomeTableDict(TypedDict):
    """Aggregated income table data."""

    months: list[date]
    income_data: list[IncomeDataRowDict]
    total_fact_income: list[Decimal]
    total_plan_income: list[Decimal]


class AggregateExpenseApiDict(TypedDict):
    """Aggregated expense data for API."""

    months: list[str]
    data: list[dict[str, Any]]


class AggregateIncomeApiDict(TypedDict):
    """Aggregated income data for API."""

    months: list[str]
    data: list[dict[str, Any]]


class BudgetDataError(Exception):
    """Custom exception for budget data aggregation errors."""


def _month_range(months: list[date]) -> tuple[datetime, datetime]:
    """Return the inclusive datetime bounds covering a list of months."""
    start_date = timezone.make_aware(datetime.combine(months[0], time.min))
    last_month = months[-1]
    last_day = monthrange(last_month.year, last_month.month)[1]
    end_date = timezone.make_aware(
        datetime.combine(last_month.replace(day=last_day), time.max),
    )
    return start_date, end_date


def _get_category_ids_by_root(
    categories: list[Category],
) -> dict[int, set[int]]:
    if not categories:
        return {}
    user_ids = {category.user_id for category in categories}
    rows = Category.objects.filter(user_id__in=user_ids).values_list(
        'id',
        'parent_category_id',
    )
    _parent_by_id, children_by_id = build_category_maps(rows)
    return {
        category.pk: subtree_ids(category.pk, children_by_id)
        for category in categories
    }


def _get_root_id_by_category_id(
    category_ids_by_root: dict[int, set[int]],
) -> dict[int, int]:
    root_id_by_category_id = {}
    for root_id, category_ids in category_ids_by_root.items():
        for category_id in category_ids:
            root_id_by_category_id[category_id] = root_id
    return root_id_by_category_id


_MIN_BEST_MONTH_SAMPLES = 2


def _collect_subtree_ids(node: MonthBudgetCategoryDict) -> set[int]:
    if node.get('is_other') or node['category_id'] is None:
        return set()
    ids: set[int] = {node['category_id']}
    for child in node['children']:
        ids.update(_collect_subtree_ids(child))
    return ids


def _eligible_optimization_nodes(
    expense_categories: list[MonthBudgetCategoryDict],
    parent_name: str | None = None,
) -> list[tuple[MonthBudgetCategoryDict, str | None]]:
    eligible: list[tuple[MonthBudgetCategoryDict, str | None]] = []
    for node in expense_categories:
        if node.get('is_other'):
            continue
        real_children = [
            child for child in node['children'] if not child.get('is_other')
        ]
        if any(child['limit'] > 0 for child in real_children):
            eligible.extend(
                _eligible_optimization_nodes(real_children, node['name']),
            )
        elif (
            node['category_id'] is not None
            and not node['is_mandatory']
            and node['own_limit'] > 0
        ):
            eligible.append((node, parent_name))
    return eligible


def _build_optimization_candidate(
    node: MonthBudgetCategoryDict,
    parent_name: str | None,
    *,
    subtree_ids_set: set[int],
    monthly_by_category: dict[int, dict[date, Decimal]],
    history_months: list[date],
    last_three_months: set[date],
) -> BudgetOptimizationCandidateDict:
    current_plan = node['own_limit']
    month_totals = {
        m: sum(
            (
                monthly_by_category[cid].get(m, Decimal(0))
                for cid in subtree_ids_set
            ),
            Decimal(0),
        )
        for m in history_months
    }
    nonzero = [amount for amount in month_totals.values() if amount > 0]
    best_month_fact: Decimal | None = (
        min(nonzero) if len(nonzero) >= _MIN_BEST_MONTH_SAMPLES else None
    )
    if best_month_fact is not None and best_month_fact >= current_plan:
        best_month_fact = None
    best_month_target = (
        _best_month_target(best_month_fact, current_plan)
        if best_month_fact is not None
        else None
    )
    avg_3m = (
        sum((month_totals[m] for m in last_three_months), Decimal(0))
        / Decimal(3)
    ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    cat_id = node['category_id']
    if cat_id is None:
        raise BudgetDataError('Candidate category ID is required.')
    return {
        'category_id': cat_id,
        'name': node['name'],
        'parent_name': parent_name,
        'owner_username': node['owner_username'] or '',
        'owner_id': node['owner_id'] or 0,
        'current_plan': current_plan,
        'avg_3m': avg_3m,
        'excess_over_avg': max(current_plan - avg_3m, Decimal(0)),
        'best_month_fact': best_month_fact,
        'best_month_target': best_month_target,
        'step_minus_10': _round_optimization_step(current_plan, Decimal('0.9')),
        'step_minus_20': _round_optimization_step(current_plan, Decimal('0.8')),
    }


def _validate_optimization_changes(
    categories: dict[int, Category],
    changes: Mapping[int, Decimal],
    scope_user_ids: set[int],
) -> None:
    for cat_id, new_amount in changes.items():
        category = categories.get(cat_id)
        if category is None or category.user_id not in scope_user_ids:
            raise BudgetDataError(_('Категория недоступна для изменения.'))
        if (
            category.type != TransactionType.EXPENSE
            or category.system_kind != ''
            or category.is_mandatory
        ):
            raise BudgetDataError(
                _('Изменять можно только гибкие расходные категории.'),
            )
        if new_amount < 0:
            raise BudgetDataError(
                _('План категории не может быть отрицательным.'),
            )


def _validate_optimization_branches(
    changes: Mapping[int, Decimal],
    final_limits: dict[int, Decimal],
    parent_by_id: dict[int, int | None],
    children_by_id: dict[int, set[int]],
) -> None:
    for cat_id, new_amount in changes.items():
        if new_amount <= 0:
            continue
        descendants = subtree_ids(cat_id, children_by_id) - {cat_id}
        ancestors = set(ancestor_ids(cat_id, parent_by_id)) - {cat_id}
        if any(
            final_limits.get(rid, Decimal(0)) > 0
            for rid in descendants | ancestors
        ):
            raise BudgetDataError(
                _(
                    'Нельзя задавать план для категории, у которой '
                    'настроены планы подкатегорий.',
                ),
            )


def _round_optimization_step(current_plan: Decimal, factor: Decimal) -> Decimal:
    quantum = Decimal(100) if current_plan >= Decimal(1000) else Decimal(10)
    raw = current_plan * factor
    rounded = (raw / quantum).quantize(
        Decimal(1),
        rounding=ROUND_HALF_UP,
    ) * quantum
    if rounded >= current_plan:
        rounded = current_plan - quantum
    return max(rounded, Decimal(0))


def _best_month_target(
    best_month_fact: Decimal,
    current_plan: Decimal,
) -> Decimal | None:
    target = best_month_fact.to_integral_value(rounding=ROUND_CEILING)
    if target >= current_plan:
        return None
    return max(target, Decimal(0))


def _scope_users(user: User, users: Iterable[User] | None = None) -> list[User]:
    return list(users) if users is not None else [user]


def _average_3m(total: Decimal) -> Decimal:
    return (total / Decimal(constants.THREE)).quantize(
        Decimal('0.01'),
        rounding=ROUND_HALF_UP,
    )


def _round_autofill_amount(amount: Decimal) -> Decimal:
    if amount <= constants.ZERO:
        return Decimal('0.00')
    step = constants.BUDGET_AUTOFILL_ROUND_STEP
    rounded = (amount / step).quantize(
        Decimal(constants.ONE),
        rounding=ROUND_HALF_UP,
    ) * step
    return rounded.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _autofill_entry(category: Category, amount: Decimal) -> AutofillEntryDict:
    return {
        'category_id': category.pk,
        'name': category.name,
        'type': category.type,
        'amount_limit': amount,
        'alert_threshold': constants.EIGHTY,
    }


def _validate_autofill_amounts(
    entries: list[AutofillEntryDict],
    overall_limit: Decimal | None,
) -> None:
    for entry in entries:
        if entry['amount_limit'] > constants.BUDGET_MAX_AMOUNT:
            raise BudgetDataError(_('Слишком большая сумма лимита бюджета.'))
    if (
        overall_limit is not None
        and overall_limit > constants.BUDGET_MAX_AMOUNT
    ):
        raise BudgetDataError(_('Слишком большая сумма лимита бюджета.'))


def _month_bounds(month: date) -> tuple[datetime, datetime]:
    month_start = month.replace(day=1)
    last_day = monthrange(month_start.year, month_start.month)[1]
    return (
        timezone.make_aware(datetime.combine(month_start, time.min)),
        timezone.make_aware(
            datetime.combine(month_start.replace(day=last_day), time.max),
        ),
    )


def _avg_3m_bounds(month: date) -> tuple[datetime, datetime]:
    month_start = month.replace(day=1)
    start_month = (month_start - relativedelta(months=constants.THREE)).replace(
        day=1,
    )
    end_month = (month_start - relativedelta(months=1)).replace(day=1)
    last_day = monthrange(end_month.year, end_month.month)[1]
    return (
        timezone.make_aware(datetime.combine(start_month, time.min)),
        timezone.make_aware(
            datetime.combine(end_month.replace(day=last_day), time.max),
        ),
    )


def _should_show_category_owner(
    categories: list[Category],
    users: Iterable[User] | None = None,
) -> bool:
    if users is not None and len({user.pk for user in users}) > 1:
        return True
    return len({category.user_id for category in categories}) > 1


def _category_label(category: Category, include_owner: bool) -> str:
    if not include_owner:
        return category.name
    return f'{category.user.username}: {category.name}'


def _build_budget_progress(
    period: date,
    category: str,
    category_id: int | None,
    fact: Decimal,
    *,
    limit: Decimal,
    alert_threshold: int,
) -> BudgetProgressDict:
    percent = float(
        (fact / limit * Decimal(constants.ONE_HUNDRED))
        if limit
        else Decimal(constants.ZERO),
    )
    remaining = limit - fact if limit > 0 else None
    if limit and percent >= constants.ONE_HUNDRED:
        status = 'over'
    elif limit and percent >= alert_threshold:
        status = 'warning'
    elif limit:
        status = 'ok'
    else:
        status = 'empty'
    return {
        'period': period,
        'category': category,
        'category_id': category_id,
        'fact': fact,
        'limit': limit,
        'remaining': remaining,
        'percent': percent,
        'progress_width': min(percent, 100),
        'status': status,
        'alert_threshold': alert_threshold,
    }


def _split_budget_rows(
    budgets: Iterable[Budget],
    root_ids: set[int],
    use_group_limits: bool,
    root_by_category_id: dict[int, int],
) -> tuple[
    dict[tuple[date, int], Budget],
    dict[tuple[date, int], Decimal],
    dict[date, Decimal],
    dict[date, int],
]:
    budget_by_key: dict[tuple[date, int], Budget] = {}
    child_limit_by_root: dict[tuple[date, int], Decimal] = defaultdict(
        lambda: Decimal(0),
    )
    monthly_limit_by_period: dict[date, Decimal] = defaultdict(
        lambda: Decimal(0),
    )
    monthly_threshold_by_period: dict[date, int] = defaultdict(
        lambda: constants.EIGHTY,
    )
    for budget in budgets:
        if budget.category_id is None:
            if use_group_limits:
                continue
            monthly_limit_by_period[budget.period] += budget.amount_limit
            monthly_threshold_by_period[budget.period] = max(
                monthly_threshold_by_period[budget.period],
                budget.alert_threshold,
            )
            continue
        if budget.category_id in root_ids:
            budget_by_key[(budget.period, budget.category_id)] = budget
            continue
        root_id = root_by_category_id.get(budget.category_id)
        if root_id is not None:
            child_limit_by_root[(budget.period, root_id)] += budget.amount_limit
    return (
        budget_by_key,
        child_limit_by_root,
        monthly_limit_by_period,
        monthly_threshold_by_period,
    )


def _matrix_cell_status(
    type_value: str,
    percent: float | None,
    fact: Decimal,
    plan: Decimal,
) -> str:
    if plan <= constants.ZERO:
        status = 'empty'
    elif type_value == TransactionType.EXPENSE:
        if fact > plan:
            status = 'over'
        elif percent is not None and percent >= constants.EIGHTY:
            status = 'warning'
        else:
            status = 'ok'
    elif fact >= plan:
        status = 'ok'
    elif percent is not None and percent >= constants.EIGHTY:
        status = 'warning'
    else:
        status = 'under'
    return status


def _matrix_cell(
    month: date,
    fact: Decimal,
    plan: Decimal,
    own_plan: Decimal,
    *,
    type_value: str,
    has_child_limits: bool,
    has_ancestor_plan: bool = False,
) -> BudgetMatrixCellDict:
    percent = (
        round(float(fact / plan * Decimal(constants.ONE_HUNDRED)), 2)
        if plan > constants.ZERO
        else None
    )
    return {
        'month': month,
        'fact': fact,
        'plan': plan,
        'own_plan': own_plan,
        'diff': fact - plan,
        'percent': percent,
        'progress_width': min(percent or 0.0, float(constants.ONE_HUNDRED)),
        'status': _matrix_cell_status(type_value, percent, fact, plan),
        'has_child_limits': has_child_limits,
        'has_ancestor_plan': has_ancestor_plan,
    }


def _subtree_mandatory_values(
    node: MonthBudgetCategoryDict,
) -> set[bool]:
    values = {node['is_mandatory']}
    for child in node['children']:
        if child['is_other']:
            continue
        values |= _subtree_mandatory_values(child)
    return values


def _has_positive_descendant_budget(
    node: MonthBudgetCategoryDict,
) -> bool:
    for child in node['children']:
        if child['is_other']:
            continue
        if child[
            'own_limit'
        ] > constants.ZERO or _has_positive_descendant_budget(child):
            return True
    return False


def _with_context_name(
    node: MonthBudgetCategoryDict,
    path: tuple[str, ...],
) -> MonthBudgetCategoryDict:
    if not path:
        return node
    labeled = dict(node)
    labeled['name'] = ' · '.join([*path, node['name']])
    return cast('MonthBudgetCategoryDict', labeled)


def _direct_expense_node(
    node: MonthBudgetCategoryDict,
) -> MonthBudgetCategoryDict:
    child_limit_total = sum(
        (child['limit'] for child in node['children'] if not child['is_other']),
        Decimal(0),
    )
    direct_limit = node['limit'] - child_limit_total
    direct_fact = node['direct_fact']
    threshold = node['alert_threshold']
    if direct_limit > constants.ZERO:
        percent = round(
            float(
                direct_fact / direct_limit * Decimal(constants.ONE_HUNDRED),
            ),
            2,
        )
        remaining: Decimal | None = direct_limit - direct_fact
        if percent >= constants.ONE_HUNDRED:
            status = 'over'
        elif percent >= threshold:
            status = 'warning'
        else:
            status = 'ok'
        progress_width = min(percent, float(constants.ONE_HUNDRED))
    else:
        percent = 0.0
        remaining = None
        status = 'empty'
        progress_width = 0.0
    child_recurring_total = sum(
        (
            child['recurring_amount']
            for child in node['children']
            if not child['is_other']
        ),
        Decimal(0),
    )
    direct_recurring = node['recurring_amount'] - child_recurring_total
    if direct_recurring < constants.ZERO:
        direct_recurring = Decimal(0)
    direct_url: str | None = None
    if direct_fact > constants.ZERO and node['category_id'] is not None:
        base_url = node['transactions_url']
        if base_url:
            parsed = urlparse(base_url)
            params = [
                (key, value)
                for key, value in parse_qsl(
                    parsed.query,
                    keep_blank_values=True,
                )
                if key != 'category'
            ]
            params.append(('category', f'expense-{node["category_id"]}'))
            direct_url = urlunparse(parsed._replace(query=urlencode(params)))
    direct = dict(node)
    direct.update(
        {
            'fact': direct_fact,
            'avg_3m': node['direct_avg_3m'],
            'limit': direct_limit,
            'recurring_amount': direct_recurring,
            'remaining': remaining,
            'percent': percent,
            'progress_width': progress_width,
            'status': status,
            'transactions_url': direct_url,
            'children': [],
        },
    )
    return cast('MonthBudgetCategoryDict', direct)


def _split_expense_branch(
    node: MonthBudgetCategoryDict,
    path: tuple[str, ...] = (),
) -> list[tuple[bool, MonthBudgetCategoryDict]]:
    uniform = len(_subtree_mandatory_values(node)) <= 1
    root_direct_budget = node[
        'own_limit'
    ] > constants.ZERO and not _has_positive_descendant_budget(node)
    if uniform or root_direct_budget:
        return [(node['is_mandatory'], _with_context_name(node, path))]
    pieces: list[tuple[bool, MonthBudgetCategoryDict]] = [
        (
            node['is_mandatory'],
            _with_context_name(_direct_expense_node(node), path),
        ),
    ]
    child_path = (*path, node['name'])
    for child in node['children']:
        if child['is_other']:
            continue
        pieces.extend(_split_expense_branch(child, child_path))
    return pieces


def _category_totals(
    categories: list[MonthBudgetCategoryDict],
) -> tuple[Decimal, Decimal]:
    limit = sum((node['limit'] for node in categories), Decimal(0))
    fact = sum((node['fact'] for node in categories), Decimal(0))
    return limit, fact


def _collect_planned_expense_nodes(
    categories: list[MonthBudgetCategoryDict],
) -> list[MonthBudgetCategoryDict]:
    planned: list[MonthBudgetCategoryDict] = []
    for node in categories:
        if node['is_other']:
            continue
        if node['has_child_limits']:
            planned.extend(_collect_planned_expense_nodes(node['children']))
        elif node['limit'] > constants.ZERO:
            planned.append(node)
    return planned


def _build_closed_month_review(
    *,
    expense_categories: list[MonthBudgetCategoryDict],
    month: date,
    user: User,
) -> ClosedMonthReviewDict | None:
    current_month = local_date(user).replace(day=1)
    if month >= current_month:
        return None
    planned_nodes = _collect_planned_expense_nodes(expense_categories)
    planned_count = len(planned_nodes)
    if planned_count == 0:
        return None
    within_budget_count = sum(
        1 for node in planned_nodes if node['fact'] <= node['limit']
    )
    planned_total = sum((node['limit'] for node in planned_nodes), Decimal(0))
    actual_total = sum((node['fact'] for node in planned_nodes), Decimal(0))
    diff = actual_total - planned_total

    def to_item(
        node: MonthBudgetCategoryDict,
        delta: Decimal,
    ) -> ClosedMonthReviewItemDict:
        return {
            'name': node['name'],
            'owner_username': node['owner_username'],
            'fact': node['fact'],
            'plan': node['limit'],
            'delta': delta,
            'transactions_url': node['transactions_url'],
        }

    saved_nodes = sorted(
        (
            (node['limit'] - node['fact'], node)
            for node in planned_nodes
            if node['limit'] - node['fact'] > constants.ZERO
        ),
        key=lambda pair: (-pair[0], pair[1]['name']),
    )[: constants.THREE]
    overspent_nodes = sorted(
        (
            (node['fact'] - node['limit'], node)
            for node in planned_nodes
            if node['fact'] - node['limit'] > constants.ZERO
        ),
        key=lambda pair: (-pair[0], pair[1]['name']),
    )[: constants.THREE]
    return {
        'planned_count': planned_count,
        'within_budget_count': within_budget_count,
        'planned_total': planned_total,
        'actual_total': actual_total,
        'diff': diff,
        'abs_diff': abs(diff),
        'top_saved': [to_item(node, delta) for delta, node in saved_nodes],
        'top_overspent': [
            to_item(node, delta) for delta, node in overspent_nodes
        ],
    }


def _partition_expense_categories(
    expense_categories: list[MonthBudgetCategoryDict],
) -> tuple[list[MonthBudgetCategoryDict], list[MonthBudgetCategoryDict]]:
    mandatory: list[MonthBudgetCategoryDict] = []
    flexible: list[MonthBudgetCategoryDict] = []
    for root in expense_categories:
        for is_mandatory, node in _split_expense_branch(root):
            if is_mandatory:
                mandatory.append(node)
            else:
                flexible.append(node)
    return mandatory, flexible


def _node_used_percent(node: MonthBudgetCategoryDict) -> Decimal:
    return node['fact'] / node['limit'] * Decimal(constants.ONE_HUNDRED)


def _apply_pace_to_node(
    node: MonthBudgetCategoryDict,
    *,
    period: date,
    today_by_owner: dict[int, date],
    default_today: date,
) -> None:
    node['daily_allowance'] = None
    node['is_fast_pace'] = False
    owner_id = node['owner_id']
    today = (
        today_by_owner.get(owner_id, default_today)
        if owner_id is not None
        else default_today
    )
    enabled = period == today.replace(day=1)
    remaining_days = remaining_days_in_month(period, today)
    if enabled and not node['is_mandatory'] and node['limit'] > constants.ZERO:
        if node['remaining'] is not None and node['remaining'] > constants.ZERO:
            node['daily_allowance'] = daily_allowance(
                node['remaining'],
                remaining_days,
            )
        node['is_fast_pace'] = is_burn_rate_exceeded(
            period,
            today,
            _node_used_percent(node),
            node['alert_threshold'],
            is_mandatory=node['is_mandatory'],
        )
    for child in node['children']:
        _apply_pace_to_node(
            child,
            period=period,
            today_by_owner=today_by_owner,
            default_today=default_today,
        )


def _matrix_total_cell(
    month: date,
    root_results: list[
        tuple[BudgetMatrixRowDict, list[Decimal], list[Decimal]]
    ],
    index: int,
    type_value: str,
) -> BudgetMatrixCellDict:
    total_fact = sum(
        (facts[index] for _row, facts, _plans in root_results),
        Decimal(0),
    )
    total_plan = sum(
        (plans[index] for _row, _facts, plans in root_results),
        Decimal(0),
    )
    return _matrix_cell(
        month,
        total_fact,
        total_plan,
        total_plan,
        type_value=type_value,
        has_child_limits=False,
    )


class BudgetService:
    """Service for budget data aggregation."""

    def __init__(
        self,
        transaction_repository: TransactionRepository,
        *,
        budget_repository: BudgetRepository,
        planned_operation_repository: PlannedOperationRepository,
        debt_plan_repository: DebtPlanRepository,
        loan_repository: LoanRepository,
        payment_schedule_repository: PaymentScheduleRepository,
        payment_make_loan_repository: PaymentMakeLoanRepository,
        account_repository: AccountRepository,
        transfer_money_log_repository: TransferMoneyLogRepository,
        account_service: AccountServiceProtocol,
        balance_history_service: 'BalanceHistoryServiceProtocol',
    ) -> None:
        self.transaction_repository = transaction_repository
        self.budget_repository = budget_repository
        self.planned_operation_repository = planned_operation_repository
        self.debt_plan_repository = debt_plan_repository
        self.loan_repository = loan_repository
        self.payment_schedule_repository = payment_schedule_repository
        self.payment_make_loan_repository = payment_make_loan_repository
        self.account_repository = account_repository
        self.transfer_money_log_repository = transfer_money_log_repository
        self.account_service = account_service
        self.balance_history_service = balance_history_service

    def upsert_category_budget(
        self,
        user: User,
        category: Category,
        period: date,
        currency: str,
        *,
        amount_limit: Decimal,
        alert_threshold: int | None = None,
    ) -> Budget:
        """Save a category budget keeping the whole branch exclusive."""
        normalized_period = period.replace(day=1)
        with transaction.atomic():
            parent_by_id, _children_by_id = category_tree_maps([user])
            if category.pk not in parent_by_id:
                return self.budget_repository.upsert_category_budget(
                    user=user,
                    category=category,
                    period=normalized_period,
                    currency=currency,
                    amount_limit=amount_limit,
                    alert_threshold=alert_threshold,
                )
            root_id = branch_root_id(category.pk, parent_by_id)
            list(
                Category.objects.select_for_update()
                .filter(pk=root_id)
                .order_by('pk')
                .values_list('pk', flat=True),
            )
            parent_by_id, children_by_id = category_tree_maps([user])
            budget = self.budget_repository.upsert_category_budget(
                user=user,
                category=category,
                period=normalized_period,
                currency=currency,
                amount_limit=amount_limit,
                alert_threshold=alert_threshold,
            )
            if amount_limit > constants.ZERO:
                conflicting = (
                    ancestor_ids(category.pk, parent_by_id)
                    | subtree_ids(category.pk, children_by_id)
                ) - {category.pk}
                if conflicting:
                    self.budget_repository.zero_category_budgets(
                        user=user,
                        category_ids=conflicting,
                        period=normalized_period,
                        currency=currency,
                    )
        return budget

    def save_debt_plan(
        self,
        *,
        user: User,
        period: date,
        currency: str,
        amount_plan: Decimal | None,
        loan: Loan | None = None,
        account: Account | None = None,
    ) -> DebtPlan | None:
        normalized_period = period.replace(day=1)
        if amount_plan is None:
            self.debt_plan_repository.delete(
                loan=loan,
                account=account,
                period=normalized_period,
                currency=currency,
            )
            return None
        return self.debt_plan_repository.upsert(
            user=user,
            loan=loan,
            account=account,
            period=normalized_period,
            currency=currency,
            amount_plan=amount_plan,
        )

    def _month_debts(
        self,
        user: User,
        scope_users: list[User],
        month: date,
        currency: str,
    ) -> list[MonthDebtDict]:
        month_start = month.replace(day=1)
        last_day = monthrange(month_start.year, month_start.month)[1]
        month_end = month_start.replace(day=last_day)
        start, end = _month_bounds(month_start)
        plans = list(
            self.debt_plan_repository.get_for_period(
                scope_users,
                month_start,
                currency,
            ),
        )
        plan_by_loan: dict[int, DebtPlan] = {}
        plan_by_account: dict[int, DebtPlan] = {}
        for plan in plans:
            if plan.loan_id is not None:
                plan_by_loan[plan.loan_id] = plan
            if plan.account_id is not None:
                plan_by_account[plan.account_id] = plan
        return [
            *self._loan_debts(
                user=user,
                scope_users=scope_users,
                currency=currency,
                start=start,
                end=end,
                plan_by_loan=plan_by_loan,
            ),
            *self._credit_card_debts(
                user=user,
                scope_users=scope_users,
                currency=currency,
                month_start=month_start,
                month_end=month_end,
                plan_by_account=plan_by_account,
            ),
        ]

    def _loan_debts(
        self,
        *,
        user: User,
        scope_users: list[User],
        currency: str,
        start: datetime,
        end: datetime,
        plan_by_loan: dict[int, DebtPlan],
    ) -> list[MonthDebtDict]:
        loans = list(
            self.loan_repository.filter(
                user__in=scope_users,
                account__currency=currency,
            )
            .select_related('user', 'account')
            .order_by('pk'),
        )
        if not loans:
            return []
        loan_ids = [loan.pk for loan in loans]
        schedule_totals: dict[int, Decimal] = defaultdict(
            lambda: Decimal('0.00'),
        )
        scheduled_ids: set[int] = set()
        for schedule_row in self.payment_schedule_repository.filter(
            loan_id__in=loan_ids,
            date__range=(start, end),
        ).values('loan_id', 'monthly_payment'):
            loan_id = int(schedule_row['loan_id'])
            scheduled_ids.add(loan_id)
            schedule_totals[loan_id] += Decimal(
                str(schedule_row['monthly_payment']),
            )
        payment_totals: dict[int, Decimal] = defaultdict(
            lambda: Decimal('0.00'),
        )
        payment_ids: set[int] = set()
        for payment_row in self.payment_make_loan_repository.filter(
            loan_id__in=loan_ids,
            date__range=(start, end),
        ).values('loan_id', 'amount'):
            loan_id = int(payment_row['loan_id'])
            payment_ids.add(loan_id)
            payment_totals[loan_id] += Decimal(str(payment_row['amount']))
        debts: list[MonthDebtDict] = []
        for loan in loans:
            if (
                loan.pk not in scheduled_ids
                and loan.pk not in payment_ids
                and loan.pk not in plan_by_loan
            ):
                continue
            suggested = schedule_totals.get(loan.pk, Decimal('0.00'))
            fact = payment_totals.get(loan.pk, Decimal('0.00'))
            saved_plan = plan_by_loan.get(loan.pk)
            owner = loan.user
            debts.append(
                {
                    'target_type': 'loan',
                    'target_id': loan.pk,
                    'name': _('Кредит №%(id)s') % {'id': loan.pk},
                    'owner_id': owner.pk,
                    'owner_username': owner.username,
                    'suggested_amount': suggested,
                    'total_debt': None,
                    'plan': (
                        saved_plan.amount_plan
                        if saved_plan is not None
                        else suggested
                    ),
                    'fact': fact,
                    'has_manual_plan': saved_plan is not None,
                    'is_own': owner.pk == user.pk,
                },
            )
        return debts

    def _credit_card_debts(
        self,
        *,
        user: User,
        scope_users: list[User],
        currency: str,
        month_start: date,
        month_end: date,
        plan_by_account: dict[int, DebtPlan],
    ) -> list[MonthDebtDict]:
        credit_accounts = self.account_repository.get_credit_accounts_for_users(
            scope_users,
        )
        accounts = [
            account
            for account in credit_accounts
            if account.currency == currency
        ]
        if not accounts:
            return []
        grace_totals: dict[int, Decimal] = defaultdict(
            lambda: Decimal('0.00'),
        )
        grace_ids: set[int] = set()
        for obligation in (
            self.account_service.get_credit_card_grace_obligations_for_accounts(
                accounts,
            )
        ):
            if month_start <= obligation.due_date <= month_end:
                grace_ids.add(obligation.account_id)
                grace_totals[obligation.account_id] += obligation.amount
        bounds_by_account = {
            account.pk: user_month_bounds(account.user, month_start)
            for account in accounts
        }
        overall_start = min(bound[0] for bound in bounds_by_account.values())
        overall_end = max(bound[1] for bound in bounds_by_account.values())
        transfer_totals: dict[int, Decimal] = defaultdict(
            lambda: Decimal('0.00'),
        )
        transfer_ids: set[int] = set()
        for transfer_row in self.transfer_money_log_repository.filter(
            to_account_id__in=[account.pk for account in accounts],
            exchange_date__gte=overall_start,
            exchange_date__lte=overall_end,
        ).values('to_account_id', 'exchange_date', 'amount'):
            account_id = int(transfer_row['to_account_id'])
            start, end = bounds_by_account[account_id]
            exchange_date = transfer_row['exchange_date']
            if not start <= exchange_date < end:
                continue
            transfer_ids.add(account_id)
            transfer_totals[account_id] += Decimal(
                str(transfer_row['amount']),
            )
        debts: list[MonthDebtDict] = []
        for account in accounts:
            total_debt = card_debt_for_balance(
                account,
                account.balance,
            )
            if (
                account.pk not in grace_ids
                and total_debt <= constants.ZERO
                and account.pk not in transfer_ids
                and account.pk not in plan_by_account
            ):
                continue
            suggested = grace_totals.get(account.pk, Decimal('0.00'))
            fact = transfer_totals.get(account.pk, Decimal('0.00'))
            saved_plan = plan_by_account.get(account.pk)
            owner = account.user
            debts.append(
                {
                    'target_type': 'credit_card',
                    'target_id': account.pk,
                    'name': account.name_account,
                    'owner_id': owner.pk,
                    'owner_username': owner.username,
                    'suggested_amount': suggested,
                    'total_debt': total_debt,
                    'plan': (
                        saved_plan.amount_plan
                        if saved_plan is not None
                        else suggested
                    ),
                    'fact': fact,
                    'has_manual_plan': saved_plan is not None,
                    'is_own': owner.pk == user.pk,
                },
            )
        return debts

    def _month_debt_totals(
        self,
        debts: list[MonthDebtDict],
        expense_category_ids: set[int],
        *,
        month: date,
    ) -> tuple[Decimal, Decimal, Decimal]:
        debt_plan = sum((item['plan'] for item in debts), Decimal(0))
        debt_fact = sum((item['fact'] for item in debts), Decimal(0))
        credit_card_debts = [
            item for item in debts if item['target_type'] == 'credit_card'
        ]
        credit_accounts = list(
            self.account_repository.filter_with_select_related(
                'user',
                pk__in=[item['target_id'] for item in credit_card_debts],
            ),
        )
        covered_by_card = self._credit_card_covered_repayments(
            credit_accounts,
            expense_category_ids,
            month_start=month.replace(day=1),
        )
        card_purchases_covered = sum(
            (
                min(
                    item['fact'],
                    covered_by_card.get(item['target_id'], Decimal(0)),
                )
                for item in credit_card_debts
            ),
            Decimal(0),
        )
        return debt_plan, debt_fact, debt_fact - card_purchases_covered

    def _credit_card_repayment_entries(
        self,
        accounts: list[Account],
        expense_category_ids: set[int],
        *,
        bounds_by_account: dict[int, tuple[datetime, datetime]],
    ) -> tuple[
        dict[int, list[tuple[datetime, int, bool, Decimal]]],
        set[int],
    ]:
        if not accounts:
            return {}, set()
        overall_start = min(start for start, _end in bounds_by_account.values())
        overall_end = max(end for _start, end in bounds_by_account.values())
        asset_ids = {account.pk for account in accounts}
        entry_events: dict[
            int,
            list[tuple[datetime, int, bool, Decimal]],
        ] = defaultdict(list)
        repayment_account_ids: set[int] = set()
        for event in self.balance_history_service.events_between(
            accounts,
            overall_start,
            overall_end,
        ):
            if event.account_id not in asset_ids:
                continue
            bounds = bounds_by_account.get(event.account_id)
            if bounds is None:
                continue
            start, end = bounds
            if not start <= event.at < end:
                continue
            amount = abs(event.delta)
            if amount <= constants.ZERO:
                continue
            if event.source == 'transfer' and event.delta > constants.ZERO:
                repayment_account_ids.add(event.account_id)
                entry_events[event.account_id].append(
                    (event.at, 1, False, amount),
                )
                continue
            if event.delta > constants.ZERO:
                entry_events[event.account_id].append(
                    (event.at, 2, False, amount),
                )
                continue
            if event.delta >= constants.ZERO:
                continue
            covered = (
                event.source == 'transaction'
                and event.category_id in expense_category_ids
            )
            entry_events[event.account_id].append(
                (event.at, 0, covered, amount),
            )
        return entry_events, repayment_account_ids

    @staticmethod
    def _consume_fifo_buckets(
        buckets: deque[list[Any]],
        amount: Decimal,
        covered: Decimal,
        *,
        count_covered: bool,
    ) -> Decimal:
        remaining = amount
        while remaining > constants.ZERO and buckets:
            bucket = buckets[0]
            applied = min(remaining, bucket[1])
            if count_covered and bucket[0]:
                covered += applied
            bucket[1] -= applied
            remaining -= applied
            if bucket[1] <= constants.ZERO:
                buckets.popleft()
        return covered

    @classmethod
    def _fifo_covered_amount(
        cls,
        events: list[tuple[datetime, int, bool, Decimal]],
        opening_debt: Decimal,
    ) -> Decimal:
        events.sort(key=lambda item: (item[0], item[1]))
        buckets: deque[list[Any]] = deque()
        if opening_debt > constants.ZERO:
            buckets.append([False, opening_debt])
        covered = Decimal('0.00')
        for _moment, kind, is_covered, amount in events:
            if kind == 0:
                buckets.append([is_covered, amount])
                continue
            covered = cls._consume_fifo_buckets(
                buckets,
                amount,
                covered,
                count_covered=kind == 1,
            )
        return covered

    def _credit_card_covered_repayments(
        self,
        accounts: list[Account],
        expense_category_ids: set[int],
        *,
        month_start: date,
    ) -> dict[int, Decimal]:
        if not accounts:
            return {}
        bounds_by_account = {
            account.pk: user_month_bounds(account.user, month_start)
            for account in accounts
        }
        entry_events, repayment_account_ids = (
            self._credit_card_repayment_entries(
                accounts,
                expense_category_ids,
                bounds_by_account=bounds_by_account,
            )
        )
        opening_debts = self._credit_card_opening_debts(
            [
                account
                for account in accounts
                if account.pk in repayment_account_ids
            ],
            bounds_by_account=bounds_by_account,
        )
        return {
            account_id: self._fifo_covered_amount(
                events,
                opening_debts.get(account_id, Decimal('0.00')),
            )
            for account_id, events in entry_events.items()
        }

    def _credit_card_opening_debts(
        self,
        accounts: list[Account],
        *,
        bounds_by_account: dict[int, tuple[datetime, datetime]],
    ) -> dict[int, Decimal]:
        if not accounts:
            return {}
        accounts_by_start: dict[datetime, list[Account]] = defaultdict(list)
        for account in accounts:
            start, _end = bounds_by_account[account.pk]
            accounts_by_start[start].append(account)
        min_boundary = datetime.min.replace(tzinfo=UTC)
        opening_debts: dict[int, Decimal] = {}
        for start, group in accounts_by_start.items():
            if start == min_boundary:
                for account in group:
                    opening_debts[account.pk] = Decimal('0.00')
                continue
            opening_moment = start - timedelta(microseconds=1)
            balances = self.balance_history_service.balances_at(
                group,
                opening_moment,
            )
            for account in group:
                opening_debts[account.pk] = card_debt_for_balance(
                    account,
                    balances.get(account.pk, account.balance),
                )
        return opening_debts

    def _overall_budget(
        self,
        *,
        user: User,
        is_family: bool,
        group: Group | None,
        period: date,
        currency: str,
    ) -> Budget | None:
        if is_family:
            if group is None:
                return None
            return self.budget_repository.get_overall_budget_for_group(
                group,
                period,
                currency,
            )
        return self.budget_repository.get_overall_budget_for_user(
            user,
            period,
            currency,
        )

    def _previous_month_source(
        self,
        *,
        user: User,
        month: date,
        currency: str,
        scope_users: list[User],
        group: Group | None,
        is_family: bool,
    ) -> tuple[list[AutofillEntryDict], Budget | None]:
        previous_month = (month - relativedelta(months=1)).replace(day=1)
        _parent_by_id, children_by_id = category_tree_maps(scope_users)
        budgets = [
            budget
            for budget in self.budget_repository.filter(
                user__in=scope_users,
                period=previous_month,
                currency=currency,
                category__isnull=False,
                amount_limit__gt=constants.ZERO,
            )
            if budget.category is not None
            and budget.category.system_kind == ''
            and budget.category.user_id == budget.user_id
            and budget.category.type
            in (TransactionType.EXPENSE, TransactionType.INCOME)
        ]
        effective = drop_shadowed_category_budgets(budgets, children_by_id)
        entries: list[AutofillEntryDict] = []
        for budget in sorted(
            effective,
            key=lambda item: (
                item.category.name if item.category else '',
                item.category_id or 0,
            ),
        ):
            category = budget.category
            if category is None or budget.category_id is None:
                continue
            entries.append(
                {
                    'category_id': budget.category_id,
                    'name': category.name,
                    'type': category.type,
                    'amount_limit': budget.amount_limit,
                    'alert_threshold': budget.alert_threshold,
                },
            )
        overall = self._overall_budget(
            user=user,
            is_family=is_family,
            group=group,
            period=previous_month,
            currency=currency,
        )
        if overall is not None and overall.amount_limit <= constants.ZERO:
            overall = None
        return entries, overall

    def _collect_avg_entries(
        self,
        category_id: int,
        category_by_id: dict[int, Category],
        children_by_id: dict[int, set[int]],
        totals: dict[int, Decimal],
        recurring_totals: dict[int, Decimal],
        *,
        occupied_ancestors: set[int],
    ) -> tuple[list[AutofillEntryDict], bool]:
        child_entries: list[AutofillEntryDict] = []
        has_child_activity = False
        for child_id in sorted(children_by_id.get(category_id, set())):
            if child_id not in category_by_id:
                continue
            nested_entries, nested_activity = self._collect_avg_entries(
                child_id,
                category_by_id,
                children_by_id,
                totals,
                recurring_totals,
                occupied_ancestors=occupied_ancestors,
            )
            child_entries.extend(nested_entries)
            has_child_activity = has_child_activity or nested_activity
        raw_total = totals.get(category_id, Decimal(0))
        recurring_amount = recurring_totals.get(category_id, Decimal(0))
        parent_amount = max(
            _round_autofill_amount(raw_total / Decimal(constants.THREE)),
            recurring_amount,
        )
        if has_child_activity:
            if (
                not child_entries
                or parent_amount <= constants.ZERO
                or category_id in occupied_ancestors
            ):
                return child_entries, True
            category = category_by_id[category_id]
            child_total = sum(
                (entry['amount_limit'] for entry in child_entries),
                Decimal(0),
            )
            amount = parent_amount + child_total
            if amount <= constants.ZERO:
                return [], True
            return [_autofill_entry(category, amount)], True
        if raw_total <= constants.ZERO and recurring_amount <= constants.ZERO:
            return [], False
        category = category_by_id[category_id]
        if parent_amount <= constants.ZERO:
            return [], True
        return [_autofill_entry(category, parent_amount)], True

    def _avg_3m_source(
        self,
        *,
        month: date,
        currency: str,
        scope_users: list[User],
        occupied_category_ids: set[int] | None = None,
    ) -> tuple[list[AutofillEntryDict], Budget | None]:
        categories = list(
            Category.objects.filter(
                user__in=scope_users,
                type__in=(TransactionType.EXPENSE, TransactionType.INCOME),
                system_kind='',
            ).order_by('pk'),
        )
        category_by_id = {category.pk: category for category in categories}
        if not category_by_id:
            return [], None
        if month < constants.BUDGET_AUTOFILL_MIN_MONTH_AVG_3M:
            return [], None
        start, end = _avg_3m_bounds(month)
        rows = (
            self.transaction_repository.filter_analytical(
                user__in=scope_users,
                account__currency=currency,
                category_id__in=list(category_by_id),
                date__gte=start,
                date__lte=end,
            )
            .values('category_id', 'type')
            .annotate(total=Sum('amount'))
        )
        totals: dict[int, Decimal] = defaultdict(lambda: Decimal(0))
        for row in rows:
            category = category_by_id.get(row['category_id'])
            if category is None or category.type != row['type']:
                continue
            totals[row['category_id']] += Decimal(str(row['total'] or 0))
        recurring_totals = self._tree_recurring(
            scope_users,
            category_by_id,
            month=month,
            currency=currency,
        )
        parent_by_id, children_by_id = category_tree_maps_from_categories(
            categories,
        )
        occupied_ancestors: set[int] = set()
        for occupied_id in occupied_category_ids or ():
            if occupied_id in category_by_id:
                occupied_ancestors.update(
                    ancestor_ids(occupied_id, parent_by_id),
                )
        roots = [
            category
            for category in categories
            if category.parent_category_id is None
            or category.parent_category_id not in category_by_id
        ]
        entries: list[AutofillEntryDict] = []
        for root in roots:
            root_entries, _root_activity = self._collect_avg_entries(
                root.pk,
                category_by_id,
                children_by_id,
                totals,
                recurring_totals,
                occupied_ancestors=occupied_ancestors,
            )
            entries.extend(root_entries)
        entries.sort(key=lambda entry: (entry['name'], entry['category_id']))
        return entries, None

    def _existing_target_category_ids(
        self,
        scope_users: list[User],
        month: date,
        currency: str,
    ) -> set[int]:
        return set(
            self.budget_repository.filter(
                user__in=scope_users,
                period=month,
                currency=currency,
                category__isnull=False,
                amount_limit__gt=constants.ZERO,
            ).values_list('category_id', flat=True),
        )

    def _filter_empty_only_entries(
        self,
        entries: list[AutofillEntryDict],
        target_category_ids: set[int],
        scope_users: list[User],
    ) -> list[AutofillEntryDict]:
        if not entries:
            return []
        parent_by_id, children_by_id = category_tree_maps(scope_users)
        occupied = set(target_category_ids)
        accepted: list[AutofillEntryDict] = []
        for entry in entries:
            category_id = entry['category_id']
            if category_id in occupied:
                continue
            conflicts = (
                ancestor_ids(category_id, parent_by_id)
                | subtree_ids(category_id, children_by_id)
            ) - {category_id}
            if conflicts & occupied:
                continue
            accepted.append(entry)
            occupied.add(category_id)
        return accepted

    def _autofill_targets(
        self,
        *,
        user: User,
        month: date,
        currency: str,
        source: str,
        mode: str,
        scope_users: list[User],
        group: Group | None,
        is_family: bool,
    ) -> tuple[list[AutofillEntryDict], Decimal | None, int | None, bool]:
        target_category_ids: set[int] = set()
        if mode == constants.BUDGET_AUTOFILL_MODE_EMPTY_ONLY:
            target_category_ids = self._existing_target_category_ids(
                scope_users,
                month,
                currency,
            )
        if source == constants.BUDGET_AUTOFILL_SOURCE_PREVIOUS_MONTH:
            source_entries, source_overall = self._previous_month_source(
                user=user,
                month=month,
                currency=currency,
                scope_users=scope_users,
                group=group,
                is_family=is_family,
            )
        else:
            source_entries, source_overall = self._avg_3m_source(
                month=month,
                currency=currency,
                scope_users=scope_users,
                occupied_category_ids=target_category_ids,
            )
        source_overall_limit = (
            source_overall.amount_limit
            if source_overall is not None
            and source_overall.amount_limit > constants.ZERO
            else None
        )
        source_empty = not source_entries and source_overall_limit is None
        if mode == constants.BUDGET_AUTOFILL_MODE_EMPTY_ONLY:
            entries = self._filter_empty_only_entries(
                source_entries,
                target_category_ids,
                scope_users,
            )
            overall_limit = source_overall_limit
            overall_threshold = (
                source_overall.alert_threshold
                if overall_limit is not None and source_overall is not None
                else None
            )
            if overall_limit is not None:
                target_overall = self._overall_budget(
                    user=user,
                    is_family=is_family,
                    group=group,
                    period=month,
                    currency=currency,
                )
                if (
                    target_overall is not None
                    and target_overall.amount_limit > constants.ZERO
                ):
                    overall_limit = None
                    overall_threshold = None
            return entries, overall_limit, overall_threshold, source_empty
        if source_empty:
            return [], None, None, source_empty
        overall_threshold = (
            source_overall.alert_threshold
            if source_overall_limit is not None and source_overall is not None
            else None
        )
        return (
            list(source_entries),
            source_overall_limit,
            overall_threshold,
            source_empty,
        )

    def _existing_category_totals(
        self,
        scope_users: list[User],
        month: date,
        currency: str,
    ) -> tuple[Decimal, Decimal]:
        categories = list(
            Category.objects.filter(
                user__in=scope_users,
                type__in=(TransactionType.EXPENSE, TransactionType.INCOME),
                system_kind='',
            ).only('id', 'parent_category_id', 'type'),
        )
        category_by_id = {category.pk: category for category in categories}
        if not category_by_id:
            return Decimal(0), Decimal(0)
        _parent_by_id, children_by_id = category_tree_maps_from_categories(
            categories,
        )
        budgets = [
            budget
            for budget in self.budget_repository.filter(
                user__in=scope_users,
                category_id__in=list(category_by_id),
                period=month,
                currency=currency,
                amount_limit__gt=constants.ZERO,
            )
            if budget.category_id in category_by_id
        ]
        effective = drop_shadowed_category_budgets(budgets, children_by_id)
        expense_total = Decimal(0)
        income_total = Decimal(0)
        for budget in effective:
            category_id = budget.category_id
            if category_id is None:
                continue
            category = category_by_id.get(category_id)
            if category is None:
                continue
            if category.type == TransactionType.EXPENSE:
                expense_total += budget.amount_limit
            else:
                income_total += budget.amount_limit
        return expense_total, income_total

    def _replace_all_reset_info(
        self,
        *,
        user: User,
        month: date,
        currency: str,
        scope_users: list[User],
        group: Group | None,
        is_family: bool,
        entries: list[AutofillEntryDict],
        overall_limit: Decimal | None,
        source_empty: bool,
    ) -> tuple[int, bool]:
        if source_empty:
            return 0, False
        accepted_ids = {entry['category_id'] for entry in entries}
        existing_category_ids = list(
            self.budget_repository.filter(
                user__in=scope_users,
                period=month,
                currency=currency,
                category__isnull=False,
                amount_limit__gt=constants.ZERO,
            ).values_list('category_id', flat=True),
        )
        reset_count = sum(
            1
            for category_id in existing_category_ids
            if category_id not in accepted_ids
        )
        existing_overall = self._overall_budget(
            user=user,
            is_family=is_family,
            group=group,
            period=month,
            currency=currency,
        )
        overall_reset = (
            overall_limit is None
            and existing_overall is not None
            and existing_overall.amount_limit > constants.ZERO
        )
        return reset_count, overall_reset

    def _build_autofill_plan(
        self,
        *,
        user: User,
        month: date,
        currency: str,
        source: str,
        mode: str,
        scope_users: list[User],
        group: Group | None,
        is_family: bool,
    ) -> BudgetAutofillPreviewDict:
        if user is None:
            raise BudgetDataError('User is required.')
        if month is None:
            raise BudgetDataError('Month is required.')
        if source not in constants.BUDGET_AUTOFILL_SOURCES:
            raise BudgetDataError('Invalid autofill source.')
        if mode not in constants.BUDGET_AUTOFILL_MODES:
            raise BudgetDataError('Invalid autofill mode.')
        if is_family and group is None:
            raise BudgetDataError(_('Семейная группа недоступна.'))
        normalized_month = month.replace(day=1)
        entries, overall_limit, overall_threshold, source_empty = (
            self._autofill_targets(
                user=user,
                month=normalized_month,
                currency=currency,
                source=source,
                mode=mode,
                scope_users=scope_users,
                group=group,
                is_family=is_family,
            )
        )
        _validate_autofill_amounts(entries, overall_limit)
        expense_entries = [
            entry
            for entry in entries
            if entry['type'] == TransactionType.EXPENSE
        ]
        income_entries = [
            entry
            for entry in entries
            if entry['type'] == TransactionType.INCOME
        ]
        added_expense = sum(
            (entry['amount_limit'] for entry in expense_entries),
            Decimal(0),
        )
        added_income = sum(
            (entry['amount_limit'] for entry in income_entries),
            Decimal(0),
        )
        existing_expense, existing_income = self._existing_category_totals(
            scope_users,
            normalized_month,
            currency,
        )
        if mode == constants.BUDGET_AUTOFILL_MODE_EMPTY_ONLY:
            expense_total = existing_expense + added_expense
            income_total = existing_income + added_income
        elif source_empty:
            expense_total = existing_expense
            income_total = existing_income
        else:
            expense_total = added_expense
            income_total = added_income
        reset_categories_count = 0
        overall_reset = False
        if mode == constants.BUDGET_AUTOFILL_MODE_REPLACE_ALL:
            reset_categories_count, overall_reset = (
                self._replace_all_reset_info(
                    user=user,
                    month=normalized_month,
                    currency=currency,
                    scope_users=scope_users,
                    group=group,
                    is_family=is_family,
                    entries=entries,
                    overall_limit=overall_limit,
                    source_empty=source_empty,
                )
            )
        overall_target = None
        if overall_limit is not None:
            overall_target = 'group' if is_family else 'user'
        return {
            'month': normalized_month,
            'currency': currency,
            'source': source,
            'mode': mode,
            'categories_count': len(entries),
            'expense_count': len(expense_entries),
            'income_count': len(income_entries),
            'expense_total': expense_total,
            'income_total': income_total,
            'overall_limit': overall_limit,
            'overall_alert_threshold': overall_threshold,
            'overall_target': overall_target,
            'overall_applied': overall_limit is not None,
            'reset_categories_count': reset_categories_count,
            'overall_reset': overall_reset,
            'entries': entries,
            'source_empty': source_empty,
        }

    def _reset_replace_all_budgets(
        self,
        *,
        plan: BudgetAutofillPreviewDict,
        user: User,
        month: date,
        currency: str,
        scope_users: list[User],
        group: Group | None,
        is_family: bool,
    ) -> None:
        accepted_ids = {entry['category_id'] for entry in plan['entries']}
        existing = list(
            self.budget_repository.filter(
                user__in=scope_users,
                period=month,
                currency=currency,
                category__isnull=False,
                amount_limit__gt=constants.ZERO,
            ),
        )
        for budget in existing:
            if (
                budget.category_id in accepted_ids
                or budget.user is None
                or budget.category_id is None
            ):
                continue
            self.budget_repository.zero_category_budgets(
                user=budget.user,
                category_ids=[budget.category_id],
                period=month,
                currency=currency,
            )
        if plan['overall_limit'] is not None:
            return
        if is_family and group is not None:
            self.budget_repository.zero_overall_budget_for_group(
                group,
                month,
                currency,
            )
            return
        self.budget_repository.zero_overall_budget_for_user(
            user,
            month,
            currency,
        )

    def _write_autofill_overall(
        self,
        *,
        plan: BudgetAutofillPreviewDict,
        user: User,
        month: date,
        currency: str,
        group: Group | None,
        is_family: bool,
    ) -> bool:
        overall_limit = plan['overall_limit']
        if overall_limit is None:
            return False
        threshold = plan['overall_alert_threshold'] or constants.EIGHTY
        is_empty_only = (
            plan['mode'] == constants.BUDGET_AUTOFILL_MODE_EMPTY_ONLY
        )
        if is_family and group is not None:
            if is_empty_only:
                return (
                    self.budget_repository.upsert_overall_budget_for_group_if_empty(
                        group=group,
                        period=month,
                        currency=currency,
                        amount_limit=overall_limit,
                        alert_threshold=threshold,
                    )
                    is not None
                )
            self.budget_repository.upsert_overall_budget_for_group(
                group=group,
                period=month,
                currency=currency,
                amount_limit=overall_limit,
                alert_threshold=threshold,
            )
            return True
        if is_empty_only:
            return (
                self.budget_repository.upsert_overall_budget_for_user_if_empty(
                    user=user,
                    period=month,
                    currency=currency,
                    amount_limit=overall_limit,
                    alert_threshold=threshold,
                )
                is not None
            )
        self.budget_repository.upsert_overall_budget_for_user(
            user=user,
            period=month,
            currency=currency,
            amount_limit=overall_limit,
            alert_threshold=threshold,
        )
        return True

    def _apply_autofill_plan(
        self,
        *,
        plan: BudgetAutofillPreviewDict,
        user: User,
        month: date,
        currency: str,
        scope_users: list[User],
        group: Group | None,
        is_family: bool,
    ) -> bool:
        if plan['mode'] == constants.BUDGET_AUTOFILL_MODE_REPLACE_ALL:
            self._reset_replace_all_budgets(
                plan=plan,
                user=user,
                month=month,
                currency=currency,
                scope_users=scope_users,
                group=group,
                is_family=is_family,
            )
        accepted_ids = {entry['category_id'] for entry in plan['entries']}
        category_by_id = {
            category.pk: category
            for category in Category.objects.select_related('user').filter(
                pk__in=accepted_ids,
            )
        }
        for entry in plan['entries']:
            category = category_by_id.get(entry['category_id'])
            if category is None:
                continue
            self.budget_repository.upsert_category_budget(
                user=category.user,
                category=category,
                period=month,
                currency=currency,
                amount_limit=entry['amount_limit'],
                alert_threshold=entry['alert_threshold'],
            )
        return self._write_autofill_overall(
            plan=plan,
            user=user,
            month=month,
            currency=currency,
            group=group,
            is_family=is_family,
        )

    def preview_autofill(
        self,
        user: User,
        month: date,
        currency: str,
        *,
        source: str,
        mode: str = constants.BUDGET_AUTOFILL_MODE_EMPTY_ONLY,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        family_scope: bool = False,
    ) -> BudgetAutofillPreviewDict:
        """Preview an autofill plan without writing anything."""
        scope_users = _scope_users(user, users)
        is_family = (
            family_scope
            or group is not None
            or any(member.pk != user.pk for member in scope_users)
        )
        return self._build_autofill_plan(
            user=user,
            month=month,
            currency=currency,
            source=source,
            mode=mode,
            scope_users=scope_users,
            group=group,
            is_family=is_family,
        )

    def apply_autofill(
        self,
        user: User,
        month: date,
        currency: str,
        *,
        source: str,
        mode: str = constants.BUDGET_AUTOFILL_MODE_EMPTY_ONLY,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        family_scope: bool = False,
    ) -> BudgetAutofillPreviewDict:
        """Apply an autofill plan atomically and return the applied plan."""
        scope_users = _scope_users(user, users)
        is_family = (
            family_scope
            or group is not None
            or any(member.pk != user.pk for member in scope_users)
        )
        normalized_month = month.replace(day=1)
        with transaction.atomic():
            list(
                Category.objects.select_for_update()
                .filter(user__in=scope_users)
                .order_by('pk')
                .values_list('pk', flat=True),
            )
            list(
                self.budget_repository.filter(
                    user__in=scope_users,
                    period=normalized_month,
                    currency=currency,
                )
                .select_for_update(of=('self',))
                .order_by('pk')
                .values_list('pk', flat=True),
            )
            if is_family and group is not None:
                list(
                    self.budget_repository.filter(
                        group=group,
                        user__isnull=True,
                        category__isnull=True,
                        period=normalized_month,
                        currency=currency,
                    )
                    .select_for_update(of=('self',))
                    .order_by('pk')
                    .values_list('pk', flat=True),
                )
            plan = self._build_autofill_plan(
                user=user,
                month=normalized_month,
                currency=currency,
                source=source,
                mode=mode,
                scope_users=scope_users,
                group=group,
                is_family=is_family,
            )
            if not plan['source_empty']:
                plan['overall_applied'] = self._apply_autofill_plan(
                    plan=plan,
                    user=user,
                    month=normalized_month,
                    currency=currency,
                    scope_users=scope_users,
                    group=group,
                    is_family=is_family,
                )
            else:
                plan['overall_applied'] = False
        return plan

    def _tree_recurring(
        self,
        scope_users: list[User],
        category_by_id: dict[int, Category],
        *,
        month: date,
        currency: str,
    ) -> dict[int, Decimal]:
        if not category_by_id:
            return {}
        month_start = month.replace(day=1)
        last_day = monthrange(month_start.year, month_start.month)[1]
        rows = self.planned_operation_repository.category_totals(
            scope_users,
            start_date=month_start,
            end_date=month_start.replace(day=last_day),
            currency=currency,
        )
        totals: dict[int, Decimal] = defaultdict(lambda: Decimal(0))
        for row in rows:
            category = category_by_id.get(row['category_id'])
            if category is None or category.type != row['recurring__type']:
                continue
            totals[row['category_id']] += Decimal(str(row['total'] or 0))
        return dict(totals)

    def _tree_facts_for_month(
        self,
        scope_users: list[User],
        category_by_id: dict[int, Category],
        *,
        month: date,
        currency: str,
    ) -> dict[int, Decimal]:
        if not category_by_id:
            return {}
        users_by_timezone: dict[Any, list[User]] = {}
        for member in scope_users:
            users_by_timezone.setdefault(user_timezone(member), []).append(
                member,
            )
        totals: dict[int, Decimal] = defaultdict(lambda: Decimal(0))
        category_ids = list(category_by_id)
        for members in users_by_timezone.values():
            start, end = user_month_bounds(members[0], month)
            rows = (
                self.transaction_repository.filter_analytical(
                    user__in=members,
                    account__currency=currency,
                    category_id__in=category_ids,
                    date__gte=start,
                    date__lt=end,
                )
                .values('category_id', 'type')
                .annotate(total=Sum('amount'))
            )
            for row in rows:
                category = category_by_id.get(row['category_id'])
                if category is None or category.type != row['type']:
                    continue
                totals[row['category_id']] += Decimal(str(row['total'] or 0))
        return dict(totals)

    def _tree_facts(
        self,
        scope_users: list[User],
        category_by_id: dict[int, Category],
        *,
        start: datetime,
        end: datetime,
        currency: str,
    ) -> dict[int, Decimal]:
        if not category_by_id:
            return {}
        rows = (
            self.transaction_repository.filter_analytical(
                user__in=scope_users,
                account__currency=currency,
                category_id__in=list(category_by_id),
                date__gte=start,
                date__lte=end,
            )
            .values('category_id', 'type')
            .annotate(total=Sum('amount'))
        )
        totals: dict[int, Decimal] = defaultdict(lambda: Decimal(0))
        for row in rows:
            category = category_by_id.get(row['category_id'])
            if category is None or category.type != row['type']:
                continue
            totals[row['category_id']] += Decimal(str(row['total'] or 0))
        return totals

    def _build_month_tree(
        self,
        roots: list[Category],
        children_by_parent: dict[int, list[Category]],
        facts: dict[int, Decimal],
        avg_totals: dict[int, Decimal],
        budgets: dict[int, Budget],
        *,
        recurring_totals: dict[int, Decimal],
        current_user: User,
        month: date,
        currency: str,
        group_id: str,
    ) -> list[MonthBudgetCategoryDict]:
        date_from = month.isoformat()
        last_day = monthrange(month.year, month.month)[1]
        date_to = month.replace(day=last_day).isoformat()
        finances_url = reverse('finances')

        def make_url(tx_type: str, category_ids: list[int]) -> str:
            params: list[tuple[str, str]] = [
                ('type', tx_type),
                ('date_from', date_from),
                ('date_to', date_to),
                ('currency', currency),
                ('group_id', group_id),
            ]
            if group_id != 'my':
                params.append(('owner_tz', '1'))
            params.extend(
                ('category', f'{tx_type}-{pk}') for pk in category_ids
            )
            return f'{finances_url}?{urlencode(params)}'

        def build_node(
            category: Category,
            *,
            ancestor_has_plan: bool = False,
        ) -> tuple[MonthBudgetCategoryDict, Decimal, Decimal, list[int]]:
            budget = budgets.get(category.pk)
            own_limit = (
                budget.amount_limit if budget is not None else Decimal(0)
            )
            child_results = [
                build_node(
                    child,
                    ancestor_has_plan=(
                        ancestor_has_plan or own_limit > constants.ZERO
                    ),
                )
                for child in children_by_parent.get(category.pk, [])
            ]
            child_nodes = [
                node for node, _total, _recurring, _ids in child_results
            ]
            subtree_ids = [category.pk]
            for _node, _total, _recurring, child_ids in child_results:
                subtree_ids.extend(child_ids)
            direct_fact = facts.get(category.pk, Decimal(0))
            direct_3m = avg_totals.get(category.pk, Decimal(0))
            direct_recurring = recurring_totals.get(category.pk, Decimal(0))
            fact = direct_fact + sum(
                (node['fact'] for node in child_nodes),
                Decimal(0),
            )
            total_3m = direct_3m + sum(
                (
                    child_total
                    for _node, child_total, _recurring, _ids in child_results
                ),
                Decimal(0),
            )
            total_recurring = direct_recurring + sum(
                (child_rec for _node, _tot, child_rec, _ids in child_results),
                Decimal(0),
            )
            child_limits = sum(
                (node['limit'] for node in child_nodes),
                Decimal(0),
            )
            has_child_limits = child_limits > 0
            limit = child_limits if has_child_limits else own_limit
            threshold = (
                budget.alert_threshold
                if budget is not None
                else constants.EIGHTY
            )
            if limit > 0:
                percent = round(
                    float(
                        fact / limit * Decimal(constants.ONE_HUNDRED),
                    ),
                    2,
                )
                remaining: Decimal | None = limit - fact
                if percent >= constants.ONE_HUNDRED:
                    status = 'over'
                elif percent >= threshold:
                    status = 'warning'
                else:
                    status = 'ok'
                progress_width = min(
                    percent,
                    float(constants.ONE_HUNDRED),
                )
            else:
                percent = 0.0
                remaining = None
                status = 'empty'
                progress_width = 0.0
            children = list(child_nodes)
            if child_nodes and direct_fact > 0:
                children.append(
                    {
                        'category_id': None,
                        'parent_id': category.pk,
                        'name': _('Прочее в %(category)s')
                        % {'category': category.name},
                        'owner_id': category.user_id,
                        'owner_username': category.user.username,
                        'fact': direct_fact,
                        'direct_fact': direct_fact,
                        'direct_avg_3m': _average_3m(direct_3m),
                        'limit': Decimal(0),
                        'own_limit': Decimal(0),
                        'has_child_limits': False,
                        'has_ancestor_plan': False,
                        'avg_3m': _average_3m(direct_3m),
                        'recurring_amount': direct_recurring,
                        'remaining': None,
                        'percent': 0.0,
                        'progress_width': 0.0,
                        'status': 'empty',
                        'alert_threshold': constants.EIGHTY,
                        'daily_allowance': None,
                        'is_fast_pace': False,
                        'is_other': True,
                        'is_mandatory': bool(category.is_mandatory),
                        'can_toggle_mandatory': False,
                        'transactions_url': make_url(
                            category.type,
                            [category.pk],
                        ),
                        'children': [],
                    },
                )
            node: MonthBudgetCategoryDict = {
                'category_id': category.pk,
                'parent_id': category.parent_category_id,
                'name': category.name,
                'owner_id': category.user_id,
                'owner_username': category.user.username,
                'fact': fact,
                'direct_fact': direct_fact,
                'direct_avg_3m': _average_3m(direct_3m),
                'limit': limit,
                'own_limit': own_limit,
                'has_child_limits': has_child_limits,
                'has_ancestor_plan': ancestor_has_plan,
                'avg_3m': _average_3m(total_3m),
                'recurring_amount': total_recurring,
                'remaining': remaining,
                'percent': percent,
                'progress_width': progress_width,
                'status': status,
                'alert_threshold': threshold,
                'daily_allowance': None,
                'is_fast_pace': False,
                'is_other': False,
                'is_mandatory': bool(category.is_mandatory),
                'can_toggle_mandatory': (
                    category.type == TransactionType.EXPENSE
                    and category.user_id == current_user.pk
                ),
                'transactions_url': (
                    make_url(category.type, subtree_ids) if fact > 0 else None
                ),
                'children': children,
            }
            return node, total_3m, total_recurring, subtree_ids

        return [build_node(root)[0] for root in roots]

    def _month_pace(
        self,
        *,
        user: User,
        month: date,
        scope_users: list[User],
        flexible_categories: list[MonthBudgetCategoryDict],
        flexible_plan: Decimal,
        flexible_fact: Decimal,
        overall_limit: Decimal | None,
        expense_fact: Decimal,
    ) -> tuple[int, Decimal | None]:
        today_by_owner = {
            member.pk: local_date(member) for member in scope_users
        }
        calendar_owner = (
            min(scope_users, key=lambda member: member.pk)
            if scope_users
            else user
        )
        overall_today = today_by_owner.get(
            calendar_owner.pk,
            local_date(calendar_owner),
        )
        remaining_days = remaining_days_in_month(month, overall_today)
        is_current_month = month == overall_today.replace(day=1)
        for node in flexible_categories:
            _apply_pace_to_node(
                node,
                period=month,
                today_by_owner=today_by_owner,
                default_today=overall_today,
            )
        header_daily_allowance: Decimal | None = None
        if is_current_month:
            if flexible_plan > constants.ZERO:
                header_daily_allowance = daily_allowance(
                    flexible_plan - flexible_fact,
                    remaining_days,
                )
            elif overall_limit is not None:
                header_daily_allowance = daily_allowance(
                    overall_limit - expense_fact,
                    remaining_days,
                )
        return remaining_days, header_daily_allowance

    def get_optimization_preview(
        self,
        user: User,
        month: date,
        currency: str,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        *,
        target_amount: Decimal | None = None,
        family_scope: bool = False,
    ) -> BudgetOptimizationPreviewDict:
        """Build optimization candidates from flexible expense plans."""
        if user is None:
            raise BudgetDataError('User is required.')
        if month is None:
            raise BudgetDataError('Month is required.')
        normalized_month = month.replace(day=1)
        scope_users = _scope_users(user, users)
        month_budget = self.get_month_budget(
            user=user,
            month=normalized_month,
            currency=currency,
            users=scope_users,
            group=group,
            family_scope=family_scope,
        )
        eligible = _eligible_optimization_nodes(
            month_budget['expense_categories'],
        )
        history_months: list[date] = []
        for offset in range(6, 0, -1):
            try:
                history_months.append(
                    normalized_month - relativedelta(months=offset),
                )
            except ValueError:
                continue
        last_three_months = set(history_months[-3:])

        query_category_ids: set[int] = set()
        subtree_by_candidate: dict[int, set[int]] = {}
        for node, _parent_name in eligible:
            cat_id = node['category_id']
            if cat_id is None:
                continue
            ids = _collect_subtree_ids(node)
            subtree_by_candidate[cat_id] = ids
            query_category_ids.update(ids)

        monthly_by_category = (
            self._monthly_expense_history(
                scope_users,
                query_category_ids,
                history_months[0],
                normalized_month,
                currency,
            )
            if history_months
            else defaultdict(lambda: defaultdict(lambda: Decimal(0)))
        )
        candidates = [
            _build_optimization_candidate(
                node,
                parent_name,
                subtree_ids_set=subtree_by_candidate[node['category_id']],
                monthly_by_category=monthly_by_category,
                history_months=history_months,
                last_three_months=last_three_months,
            )
            for node, parent_name in eligible
            if node['category_id'] is not None
        ]
        flexible_plan_total = sum(
            (item['current_plan'] for item in candidates),
            Decimal(0),
        )

        candidates.sort(
            key=lambda item: (
                0 if item['excess_over_avg'] > 0 else 1,
                -item['excess_over_avg'],
                -item['current_plan'],
                item['name'],
            ),
        )
        free_balance_plan = month_budget['free_balance_plan']
        if target_amount is not None and target_amount > 0:
            default_target = target_amount
        elif free_balance_plan < 0:
            default_target = abs(free_balance_plan)
        else:
            default_target = Decimal(0)
        return {
            'month': normalized_month,
            'currency': currency,
            'current_free_balance_plan': free_balance_plan,
            'overall_limit': month_budget['overall_limit'],
            'default_target': default_target,
            'flexible_plan_total': flexible_plan_total,
            'candidates': candidates,
            'has_candidates': bool(candidates),
        }

    def _monthly_expense_history(
        self,
        scope_users: list[User],
        query_category_ids: set[int],
        start_month: date,
        end_month: date,
        currency: str,
    ) -> dict[int, dict[date, Decimal]]:
        monthly_by_category: dict[int, dict[date, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: Decimal(0)),
        )
        if not query_category_ids:
            return monthly_by_category
        users_by_tz: dict[Any, list[int]] = defaultdict(list)
        for member in scope_users:
            users_by_tz[user_timezone(member)].append(member.pk)
        if len(users_by_tz) == 1:
            tz = next(iter(users_by_tz))
            range_start = user_month_bounds(scope_users[0], start_month)[0]
            range_end = user_month_bounds(scope_users[0], end_month)[0]
            date_filter = Q(
                user__in=scope_users,
                date__gte=range_start,
                date__lt=range_end,
            )
            month_expr: Any = TruncMonth('date', tzinfo=tz)
        else:
            date_filter = Q()
            whens: list[When] = []
            member_by_id = {m.pk: m for m in scope_users}
            for tz, member_ids in users_by_tz.items():
                member = member_by_id[member_ids[0]]
                range_start = user_month_bounds(member, start_month)[0]
                range_end = user_month_bounds(member, end_month)[0]
                date_filter |= Q(
                    user_id__in=member_ids,
                    date__gte=range_start,
                    date__lt=range_end,
                )
                whens.append(
                    When(
                        user_id__in=member_ids,
                        then=TruncMonth('date', tzinfo=tz),
                    ),
                )
            month_expr = Case(*whens, output_field=DateTimeField())
        rows = (
            self.transaction_repository.filter_analytical(
                account__currency=currency,
                category_id__in=list(query_category_ids),
                type=TransactionType.EXPENSE,
            )
            .filter(date_filter)
            .annotate(month_bucket=month_expr)
            .values('category_id', 'month_bucket')
            .annotate(total=Sum('amount'))
        )
        for row in rows:
            bucket = row['month_bucket']
            if bucket is None:
                continue
            bucket_date = (
                bucket.date() if isinstance(bucket, datetime) else bucket
            ).replace(day=1)
            amount = Decimal(str(row['total'] or 0))
            monthly_by_category[row['category_id']][bucket_date] += amount
        return monthly_by_category

    def apply_optimization(
        self,
        user: User,
        month: date,
        currency: str,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        *,
        changes: Mapping[int, Decimal],
    ) -> BudgetOptimizationResultDict:
        """Atomically apply draft optimization changes to flexible budgets."""
        if user is None:
            raise BudgetDataError('User is required.')
        if month is None:
            raise BudgetDataError('Month is required.')
        if not changes:
            return {'updated_count': 0, 'saved_total': Decimal(0)}
        normalized_month = month.replace(day=1)
        scope_users = _scope_users(user, users)
        scope_user_ids = {member.pk for member in scope_users}
        category_ids = list(changes.keys())

        with transaction.atomic():
            parent_by_id, children_by_id = category_tree_maps(scope_users)
            root_ids = sorted(
                {
                    branch_root_id(cat_id, parent_by_id)
                    for cat_id in category_ids
                },
            )
            list(
                Category.objects.select_for_update()
                .filter(pk__in=root_ids)
                .order_by('pk')
                .values_list('pk', flat=True),
            )
            categories = {
                cat.pk: cat
                for cat in Category.objects.filter(
                    pk__in=category_ids,
                ).select_related('user')
            }
            _validate_optimization_changes(
                categories,
                changes,
                scope_user_ids,
            )
            existing_by_cat: dict[int, Budget] = {}
            for budget in (
                self.budget_repository.filter(
                    user__in=scope_users,
                    period=normalized_month,
                    currency=currency,
                )
                .select_for_update(of=('self',))
                .order_by('pk')
            ):
                if budget.category_id is not None:
                    existing_by_cat[budget.category_id] = budget

            final_limits: dict[int, Decimal] = {
                **{
                    cat_id: budget.amount_limit
                    for cat_id, budget in existing_by_cat.items()
                },
                **changes,
            }
            _validate_optimization_branches(
                changes,
                final_limits,
                parent_by_id,
                children_by_id,
            )
            existing_budgets = {
                cat_id: existing_by_cat[cat_id]
                for cat_id in category_ids
                if cat_id in existing_by_cat
            }

            updated_count = 0
            saved_total = Decimal(0)
            for cat_id, new_amount in changes.items():
                category = categories[cat_id]
                existing = existing_budgets.get(cat_id)
                old_amount = (
                    existing.amount_limit
                    if existing is not None
                    else Decimal(0)
                )
                if old_amount == new_amount:
                    continue
                alert_threshold = (
                    existing.alert_threshold
                    if existing is not None
                    else constants.EIGHTY
                )
                self.budget_repository.upsert_category_budget(
                    user=category.user,
                    category=category,
                    period=normalized_month,
                    currency=currency,
                    amount_limit=new_amount,
                    alert_threshold=alert_threshold,
                )
                updated_count += 1
                saved_total += old_amount - new_amount
        return {
            'updated_count': updated_count,
            'saved_total': saved_total,
        }

    def get_month_budget(
        self,
        user: User,
        month: date,
        currency: str,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        *,
        family_scope: bool = False,
    ) -> MonthBudgetDict:
        """Build a month budget tree with facts, plans and 3-month average."""
        if user is None:
            raise BudgetDataError('User is required.')
        if month is None:
            raise BudgetDataError('Month is required.')
        normalized_month = month.replace(day=1)
        scope_users = _scope_users(user, users)
        categories = list(
            Category.objects.filter(
                user__in=scope_users,
                type__in=(TransactionType.EXPENSE, TransactionType.INCOME),
                system_kind='',
            )
            .select_related('user')
            .order_by('user__username', 'name'),
        )
        category_by_id = {category.pk: category for category in categories}
        children_by_parent: dict[int, list[Category]] = defaultdict(list)
        expense_roots: list[Category] = []
        income_roots: list[Category] = []
        for category in categories:
            if category.parent_category_id is None:
                if category.type == TransactionType.EXPENSE:
                    expense_roots.append(category)
                else:
                    income_roots.append(category)
            else:
                children_by_parent[category.parent_category_id].append(
                    category,
                )
        budgets: dict[int, Budget] = {}
        for budget in self.budget_repository.filter(
            user__in=scope_users,
            category_id__in=list(category_by_id),
            period=normalized_month,
            currency=currency,
        ):
            if budget.category_id is not None:
                budgets[budget.category_id] = budget
        is_family_scope = (
            family_scope
            or group is not None
            or any(member.pk != user.pk for member in scope_users)
        )
        if is_family_scope:
            overall = (
                self.budget_repository.get_overall_budget_for_group(
                    group,
                    normalized_month,
                    currency,
                )
                if group is not None
                else None
            )
        else:
            overall = self.budget_repository.get_overall_budget_for_user(
                user,
                normalized_month,
                currency,
            )
        overall_limit = (
            overall.amount_limit
            if overall is not None and overall.amount_limit > 0
            else None
        )
        overall_alert_threshold = (
            overall.alert_threshold if overall is not None else constants.EIGHTY
        )
        facts = self._tree_facts_for_month(
            scope_users,
            category_by_id,
            month=normalized_month,
            currency=currency,
        )
        avg_totals: dict[int, Decimal] = {}
        if normalized_month >= constants.BUDGET_AUTOFILL_MIN_MONTH_AVG_3M:
            avg_start, avg_end = _avg_3m_bounds(normalized_month)
            avg_totals = self._tree_facts(
                scope_users,
                category_by_id,
                start=avg_start,
                end=avg_end,
                currency=currency,
            )
        recurring_totals = self._tree_recurring(
            scope_users,
            category_by_id,
            month=normalized_month,
            currency=currency,
        )
        expense_category_ids = {
            category.pk
            for category in categories
            if category.type == TransactionType.EXPENSE
        }
        group_id = (
            str(group.pk)
            if group is not None
            else ('family' if family_scope else 'my')
        )
        expense_categories = self._build_month_tree(
            expense_roots,
            children_by_parent,
            facts,
            avg_totals,
            budgets,
            recurring_totals=recurring_totals,
            current_user=user,
            month=normalized_month,
            currency=currency,
            group_id=group_id,
        )
        income_categories = self._build_month_tree(
            income_roots,
            children_by_parent,
            facts,
            avg_totals,
            budgets,
            recurring_totals=recurring_totals,
            current_user=user,
            month=normalized_month,
            currency=currency,
            group_id=group_id,
        )
        expense_plan, expense_fact = _category_totals(expense_categories)
        mandatory_categories, flexible_categories = (
            _partition_expense_categories(expense_categories)
        )
        mandatory_plan, mandatory_fact = _category_totals(
            mandatory_categories,
        )
        flexible_plan, flexible_fact = _category_totals(flexible_categories)
        remaining_days, header_daily_allowance = self._month_pace(
            user=user,
            month=normalized_month,
            scope_users=scope_users,
            flexible_categories=flexible_categories,
            flexible_plan=flexible_plan,
            flexible_fact=flexible_fact,
            overall_limit=overall_limit,
            expense_fact=expense_fact,
        )
        income_plan, income_fact = _category_totals(income_categories)
        effective_expense_plan = (
            overall_limit if overall_limit is not None else expense_plan
        )
        debts = self._month_debts(
            user,
            scope_users,
            normalized_month,
            currency,
        )
        debt_plan, debt_fact, debt_fact_for_free = self._month_debt_totals(
            debts,
            expense_category_ids,
            month=normalized_month,
        )
        closed_month_review = _build_closed_month_review(
            expense_categories=expense_categories,
            month=normalized_month,
            user=user,
        )
        return {
            'period': normalized_month,
            'currency': currency,
            'income_plan': income_plan,
            'income_fact': income_fact,
            'expense_plan': expense_plan,
            'expense_fact': expense_fact,
            'overall_limit': overall_limit,
            'overall_alert_threshold': overall_alert_threshold,
            'effective_expense_plan': effective_expense_plan,
            'free_balance_plan': income_plan
            - effective_expense_plan
            - debt_plan,
            'free_balance_fact': (
                income_fact - expense_fact - debt_fact_for_free
            ),
            'expense_categories': expense_categories,
            'mandatory_categories': mandatory_categories,
            'flexible_categories': flexible_categories,
            'mandatory_fact': mandatory_fact,
            'mandatory_plan': mandatory_plan,
            'flexible_fact': flexible_fact,
            'flexible_plan': flexible_plan,
            'remaining_days': remaining_days,
            'header_daily_allowance': header_daily_allowance,
            'income_categories': income_categories,
            'debts': debts,
            'debt_plan': debt_plan,
            'debt_fact': debt_fact,
            'has_debts': bool(debts),
            'closed_month_review': closed_month_review,
        }

    def _get_fact_map_decimal(
        self,
        user: User,
        months: list[date],
        categories: list[Category],
        type_value: str,
        *,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> dict[int, dict[date, Decimal]]:
        if not months:
            return {}

        category_ids_by_root = _get_category_ids_by_root(categories)
        root_id_by_category_id = _get_root_id_by_category_id(
            category_ids_by_root,
        )
        category_ids = list(root_id_by_category_id)
        if not category_ids:
            return {}

        start_date, end_date = _month_range(months)
        scope_users = _scope_users(user, users)
        rows = (
            self.transaction_repository.filter_analytical(
                user__in=scope_users,
                type=type_value,
                account__currency=currency,
                category_id__in=category_ids,
                date__gte=start_date,
                date__lte=end_date,
            )
            .annotate(month=TruncMonth('date'))
            .values('category_id', 'month')
            .annotate(total=Sum('amount'))
        )

        fact_map: dict[int, dict[date, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: Decimal(0)),
        )
        for row in rows:
            month_date = (
                row['month'].date()
                if hasattr(row['month'], 'date')
                else row['month']
            )
            month_start = month_date.replace(day=1)
            root_id = root_id_by_category_id[row['category_id']]
            total = Decimal(str(row['total'])) if row['total'] else Decimal(0)
            fact_map[root_id][month_start] += total
        return fact_map

    def aggregate_budget_limit_overview(
        self,
        user: User,
        months: list[date],
        expense_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        family_scope: bool = False,
    ) -> BudgetLimitOverviewDict:
        """Aggregate monthly and category expense-limit progress."""
        if not months:
            return {
                'current_month': None,
                'monthly_limits': [],
                'category_limits': [],
            }

        fact_map = self._get_fact_map_decimal(
            user,
            months,
            expense_categories,
            TransactionType.EXPENSE,
            currency=currency,
            users=users,
        )
        scope_users = _scope_users(user, users)
        use_group_limits = family_scope or group is not None
        group_overall_by_period: dict[date, Budget] = {}
        if group is not None:
            group_overall_by_period = {
                budget.period: budget
                for budget in self.budget_repository.filter(
                    group=group,
                    user__isnull=True,
                    category__isnull=True,
                    period__in=months,
                    currency=currency,
                )
            }
        root_ids = {category.pk for category in expense_categories}
        _parent_by_id, children_by_id = category_tree_maps(scope_users)
        root_by_category_id = {
            category_id: root_id
            for root_id in root_ids
            for category_id in subtree_ids(root_id, children_by_id)
        }
        effective_budgets = drop_shadowed_category_budgets(
            self.budget_repository.filter(
                user__in=scope_users,
                period__in=months,
                currency=currency,
            ),
            children_by_id,
        )
        (
            budget_by_key,
            child_limit_by_root,
            monthly_limit_by_period,
            monthly_threshold_by_period,
        ) = _split_budget_rows(
            effective_budgets,
            root_ids,
            use_group_limits,
            root_by_category_id,
        )
        monthly_limits = []
        for month in months:
            fact = sum(
                (fact_map[cat.pk][month] for cat in expense_categories),
                Decimal(0),
            )
            if use_group_limits:
                group_budget = group_overall_by_period.get(month)
                limit = (
                    group_budget.amount_limit
                    if group_budget is not None
                    else Decimal(0)
                )
                threshold = (
                    group_budget.alert_threshold
                    if group_budget is not None
                    else constants.EIGHTY
                )
            else:
                limit = monthly_limit_by_period[month]
                threshold = monthly_threshold_by_period[month]
            monthly_limits.append(
                _build_budget_progress(
                    period=month,
                    category=_('Общий лимит'),
                    category_id=None,
                    fact=fact,
                    limit=limit,
                    alert_threshold=threshold,
                ),
            )

        current_month = months[-1]
        category_limits = []
        include_owner = _should_show_category_owner(
            expense_categories,
            scope_users,
        )
        for category in expense_categories:
            category_budget = budget_by_key.get(
                (current_month, category.pk),
            )
            child_limit = child_limit_by_root[(current_month, category.pk)]
            limit = (
                child_limit
                if child_limit > 0
                else (
                    category_budget.amount_limit
                    if category_budget is not None
                    else Decimal(0)
                )
            )
            category_limits.append(
                _build_budget_progress(
                    period=current_month,
                    category=_category_label(category, include_owner),
                    category_id=category.pk,
                    fact=fact_map[category.pk][current_month],
                    limit=limit,
                    alert_threshold=(
                        category_budget.alert_threshold
                        if category_budget is not None
                        else constants.EIGHTY
                    ),
                ),
            )

        return {
            'current_month': current_month,
            'monthly_limits': monthly_limits,
            'category_limits': category_limits,
        }

    def _get_plan_map_decimal(
        self,
        user: User,
        months: list[date],
        categories: list[Category],
        type_value: str,
        *,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> dict[int, dict[date, Decimal]]:
        scope_users = _scope_users(user, users)
        root_ids = {category.pk for category in categories}
        if not root_ids:
            return {}
        _parent_by_id, children_by_id = category_tree_maps(scope_users)
        root_subtrees = {
            root_id: subtree_ids(root_id, children_by_id)
            for root_id in root_ids
        }
        category_to_root = {
            category_id: root_id
            for root_id, category_ids in root_subtrees.items()
            for category_id in category_ids
        }
        budgets = self.budget_repository.filter(
            user__in=scope_users,
            period__in=months,
            currency=currency,
            category__type=type_value,
            category_id__in=list(category_to_root),
        )
        plan_map: dict[int, dict[date, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: Decimal(0)),
        )
        for budget in drop_shadowed_category_budgets(
            budgets,
            children_by_id,
        ):
            category_id = budget.category_id
            if category_id is None:
                continue
            root_id = category_to_root.get(category_id)
            if root_id is None:
                continue
            plan_map[root_id][budget.period.replace(day=1)] += (
                budget.amount_limit
            )
        return plan_map

    def aggregate_budget_data(
        self,
        user: User,
        months: list[date],
        expense_categories: list[Category],
        income_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        family_scope: bool = False,
    ) -> AggregateBudgetDataDict:
        """Aggregate all budget data for the dashboard context."""
        _validate_budget_inputs(
            user,
            months,
            expense_categories,
            income_categories,
        )
        scope_users = _scope_users(user, users)
        show_expense_owner = _should_show_category_owner(
            expense_categories,
            scope_users,
        )
        show_income_owner = _should_show_category_owner(
            income_categories,
            scope_users,
        )

        expense_fact_map = self._get_fact_map_decimal(
            user,
            months,
            expense_categories,
            TransactionType.EXPENSE,
            currency=currency,
            users=users,
        )
        expense_plan_map = self._get_plan_map_decimal(
            user,
            months,
            expense_categories,
            TransactionType.EXPENSE,
            currency=currency,
            users=users,
        )

        total_fact_expense, total_plan_expense = _calculate_expense_totals(
            expense_fact_map,
            expense_plan_map,
            months,
            expense_categories,
        )
        expense_data = _build_expense_data(
            expense_fact_map,
            expense_plan_map,
            months,
            expense_categories,
            include_owner=show_expense_owner,
        )

        income_fact_map = self._get_fact_map_decimal(
            user,
            months,
            income_categories,
            TransactionType.INCOME,
            currency=currency,
            users=users,
        )
        income_plan_map = self._get_plan_map_decimal(
            user,
            months,
            income_categories,
            TransactionType.INCOME,
            currency=currency,
            users=users,
        )
        total_fact_income, total_plan_income = _calculate_income_totals(
            income_fact_map,
            income_plan_map,
            months,
            income_categories,
        )
        income_data = _build_income_data(
            income_fact_map,
            income_plan_map,
            months,
            income_categories,
            include_owner=show_income_owner,
        )

        chart_data = _build_chart_data(
            months,
            total_fact_income,
            total_plan_income,
            total_fact_expense,
            total_plan_expense,
        )

        return {
            'chart_data': chart_data,
            'budget_limit_overview': self.aggregate_budget_limit_overview(
                user=user,
                months=months,
                expense_categories=expense_categories,
                currency=currency,
                users=users,
                group=group,
                family_scope=family_scope,
            ),
            'months': months,
            'expense_data': expense_data,
            'income_data': income_data,
            'total_fact_expense': total_fact_expense,
            'total_plan_expense': total_plan_expense,
            'total_fact_income': total_fact_income,
            'total_plan_income': total_plan_income,
        }

    def _matrix_categories(
        self,
        scope_users: list[User],
        type_value: str,
    ) -> tuple[
        list[Category],
        dict[int, list[Category]],
        list[Category],
    ]:
        categories = list(
            Category.objects.filter(
                user__in=scope_users,
                type=type_value,
                system_kind='',
            )
            .select_related('user')
            .order_by('user__username', 'name'),
        )
        children_by_parent: dict[int, list[Category]] = defaultdict(list)
        roots: list[Category] = []
        for category in categories:
            if category.parent_category_id is None:
                roots.append(category)
            else:
                children_by_parent[category.parent_category_id].append(category)
        return categories, children_by_parent, roots

    def _matrix_facts(
        self,
        scope_users: list[User],
        months: list[date],
        category_by_id: dict[int, Category],
        type_value: str,
        currency: str,
    ) -> dict[int, dict[date, Decimal]]:
        facts: dict[int, dict[date, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: Decimal(0)),
        )
        if not category_by_id:
            return facts
        start_date, end_date = _month_range(sorted(months))
        rows = (
            self.transaction_repository.filter_analytical(
                user__in=scope_users,
                type=type_value,
                account__currency=currency,
                category_id__in=list(category_by_id),
                date__gte=start_date,
                date__lte=end_date,
            )
            .annotate(month=TruncMonth('date'))
            .values('category_id', 'month')
            .annotate(total=Sum('amount'))
        )
        for row in rows:
            row_category: Category | None = category_by_id.get(
                row['category_id'],
            )
            if row_category is None or row_category.type != type_value:
                continue
            month_value = row['month']
            month_date = (
                month_value.date()
                if hasattr(month_value, 'date')
                else month_value
            )
            facts[row_category.pk][month_date.replace(day=1)] += Decimal(
                str(row['total'] or 0),
            )
        return facts

    def _matrix_plans(
        self,
        scope_users: list[User],
        months: list[date],
        categories: list[Category],
        category_by_id: dict[int, Category],
        currency: str,
    ) -> dict[int, dict[date, Decimal]]:
        plans: dict[int, dict[date, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: Decimal(0)),
        )
        if not category_by_id:
            return plans
        _parent_by_id, children_by_id = category_tree_maps_from_categories(
            categories,
        )
        budgets = self.budget_repository.filter(
            user__in=scope_users,
            period__in=months,
            currency=currency,
            category_id__in=list(category_by_id),
        )
        for budget in drop_shadowed_category_budgets(
            budgets,
            children_by_id,
        ):
            if budget.category_id is None:
                continue
            plans[budget.category_id][budget.period.replace(day=1)] += (
                budget.amount_limit
            )
        return plans

    def _build_matrix_node(
        self,
        *,
        category: Category,
        depth: int,
        children_by_parent: dict[int, list[Category]],
        months: list[date],
        facts_by_category: dict[int, dict[date, Decimal]],
        plans_by_category: dict[int, dict[date, Decimal]],
        type_value: str,
        include_owner: bool,
        ancestor_has_plan: list[bool],
    ) -> tuple[BudgetMatrixRowDict, list[Decimal], list[Decimal]]:
        own_plans = [plans_by_category[category.pk][month] for month in months]
        child_ancestor_plan = [
            ancestor_has_plan[index] or own_plans[index] > constants.ZERO
            for index in range(len(months))
        ]
        child_results = [
            self._build_matrix_node(
                category=child,
                depth=depth + 1,
                children_by_parent=children_by_parent,
                months=months,
                facts_by_category=facts_by_category,
                plans_by_category=plans_by_category,
                type_value=type_value,
                include_owner=include_owner,
                ancestor_has_plan=child_ancestor_plan,
            )
            for child in children_by_parent.get(category.pk, [])
        ]
        cells: list[BudgetMatrixCellDict] = []
        fact_totals: list[Decimal] = []
        plan_totals: list[Decimal] = []
        for index, month in enumerate(months):
            fact = facts_by_category[category.pk][month]
            child_plan = Decimal(0)
            for _child_row, child_facts, child_plans in child_results:
                fact += child_facts[index]
                child_plan += child_plans[index]
            own_plan = own_plans[index]
            has_child_limits = child_plan > constants.ZERO
            plan = child_plan if has_child_limits else own_plan
            cells.append(
                _matrix_cell(
                    month,
                    fact,
                    plan,
                    own_plan,
                    type_value=type_value,
                    has_child_limits=has_child_limits,
                    has_ancestor_plan=ancestor_has_plan[index],
                ),
            )
            fact_totals.append(fact)
            plan_totals.append(plan)
        row: BudgetMatrixRowDict = {
            'category_id': category.pk,
            'parent_id': category.parent_category_id,
            'name': category.name,
            'owner_username': category.user.username if include_owner else '',
            'depth': depth,
            'progress_prefix': f'budget-matrix-progress-{category.pk}',
            'cells': cells,
            'children': [child_row for child_row, _f, _p in child_results],
        }
        return row, fact_totals, plan_totals

    def aggregate_budget_matrix(
        self,
        user: User,
        months: list[date],
        *,
        type_value: str,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> BudgetMatrixDict:
        """Aggregate category-tree facts and plans over a calendar window."""
        if user is None:
            raise BudgetDataError('User is required.')
        if months is None:
            raise BudgetDataError('Months list is required.')
        normalized_months = [month.replace(day=1) for month in months]
        if not normalized_months:
            return {
                'type': type_value,
                'months': [],
                'rows': [],
                'total_cells': [],
            }
        scope_users = _scope_users(user, users)
        categories, children_by_parent, roots = self._matrix_categories(
            scope_users,
            type_value,
        )
        category_by_id = {category.pk: category for category in categories}
        facts_by_category = self._matrix_facts(
            scope_users,
            normalized_months,
            category_by_id,
            type_value,
            currency,
        )
        plans_by_category = self._matrix_plans(
            scope_users,
            normalized_months,
            categories,
            category_by_id,
            currency,
        )
        include_owner = _should_show_category_owner(categories, scope_users)
        root_results = [
            self._build_matrix_node(
                category=root,
                depth=0,
                children_by_parent=children_by_parent,
                months=normalized_months,
                facts_by_category=facts_by_category,
                plans_by_category=plans_by_category,
                type_value=type_value,
                include_owner=include_owner,
                ancestor_has_plan=[False] * len(normalized_months),
            )
            for root in roots
        ]
        total_cells = [
            _matrix_total_cell(month, root_results, index, type_value)
            for index, month in enumerate(normalized_months)
        ]
        return {
            'type': type_value,
            'months': normalized_months,
            'rows': [row for row, _facts, _plans in root_results],
            'total_cells': total_cells,
        }

    def aggregate_budget_trends(
        self,
        user: User,
        months: list[date],
        expense_categories: list[Category],
        income_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> BudgetTrendsDict:
        """Build plan execution chart data and fact/plan rows."""
        _validate_budget_inputs(
            user,
            months,
            expense_categories,
            income_categories,
        )
        expense_fact_map = self._get_fact_map_decimal(
            user,
            months,
            expense_categories,
            TransactionType.EXPENSE,
            currency=currency,
            users=users,
        )
        expense_plan_map = self._get_plan_map_decimal(
            user,
            months,
            expense_categories,
            TransactionType.EXPENSE,
            currency=currency,
            users=users,
        )
        income_fact_map = self._get_fact_map_decimal(
            user,
            months,
            income_categories,
            TransactionType.INCOME,
            currency=currency,
            users=users,
        )
        income_plan_map = self._get_plan_map_decimal(
            user,
            months,
            income_categories,
            TransactionType.INCOME,
            currency=currency,
            users=users,
        )
        labels: list[str] = []
        income_percent: list[float | None] = []
        expense_percent: list[float | None] = []
        month_rows: list[BudgetTrendsMonthDict] = []
        for month in months:
            expense_fact = sum(
                (expense_fact_map[cat.pk][month] for cat in expense_categories),
                Decimal(0),
            )
            expense_plan = sum(
                (expense_plan_map[cat.pk][month] for cat in expense_categories),
                Decimal(0),
            )
            income_fact = sum(
                (income_fact_map[cat.pk][month] for cat in income_categories),
                Decimal(0),
            )
            income_plan = sum(
                (income_plan_map[cat.pk][month] for cat in income_categories),
                Decimal(0),
            )
            expense_pct = _percent_float(
                _calculate_percentage(expense_fact, expense_plan),
            )
            income_pct = _percent_float(
                _calculate_percentage(income_fact, income_plan),
            )
            labels.append(month.strftime('%b %Y'))
            income_percent.append(income_pct)
            expense_percent.append(expense_pct)
            month_rows.append(
                {
                    'month': month,
                    'income_fact': income_fact,
                    'income_plan': income_plan,
                    'expense_fact': expense_fact,
                    'expense_plan': expense_plan,
                    'income_percent': income_pct,
                    'expense_percent': expense_pct,
                },
            )
        return {
            'labels': labels,
            'income_percent': income_percent,
            'expense_percent': expense_percent,
            'months': month_rows,
        }

    def aggregate_expense_table(
        self,
        user: User,
        months: list[date],
        expense_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> AggregateExpenseTableDict:
        """Aggregate data for the expense table view."""
        _validate_expense_table_inputs(user, months, expense_categories)
        scope_users = _scope_users(user, users)

        expense_fact_map = self._get_fact_map_decimal(
            user,
            months,
            expense_categories,
            TransactionType.EXPENSE,
            currency=currency,
            users=users,
        )
        expense_plan_map = self._get_plan_map_decimal(
            user,
            months,
            expense_categories,
            TransactionType.EXPENSE,
            currency=currency,
            users=users,
        )

        expense_data, total_fact_expense, total_plan_expense = (
            _build_expense_table_data(
                expense_fact_map,
                expense_plan_map,
                months,
                expense_categories,
                include_owner=_should_show_category_owner(
                    expense_categories,
                    scope_users,
                ),
            )
        )

        return {
            'months': months,
            'expense_data': expense_data,
            'total_fact_expense': total_fact_expense,
            'total_plan_expense': total_plan_expense,
        }

    def aggregate_income_table(
        self,
        user: User,
        months: list[date],
        income_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> AggregateIncomeTableDict:
        """Aggregate data for the income table view."""
        _validate_income_table_inputs(user, months, income_categories)
        scope_users = _scope_users(user, users)

        income_fact_map = self._get_fact_map_decimal(
            user,
            months,
            income_categories,
            TransactionType.INCOME,
            currency=currency,
            users=users,
        )
        income_plan_map = self._get_plan_map_decimal(
            user,
            months,
            income_categories,
            TransactionType.INCOME,
            currency=currency,
            users=users,
        )

        income_data, total_fact_income, total_plan_income = (
            _build_income_table_data(
                income_fact_map,
                income_plan_map,
                months,
                income_categories,
                include_owner=_should_show_category_owner(
                    income_categories,
                    scope_users,
                ),
            )
        )

        return {
            'months': months,
            'income_data': income_data,
            'total_fact_income': total_fact_income,
            'total_plan_income': total_plan_income,
        }

    def aggregate_expense_api(
        self,
        user: User,
        months: list[date],
        expense_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> AggregateExpenseApiDict:
        """Aggregate data for the expense API endpoint."""
        _validate_expense_api_inputs(user, months, expense_categories)
        scope_users = _scope_users(user, users)

        expense_fact_map = self._get_fact_map_decimal(
            user,
            months,
            expense_categories,
            TransactionType.EXPENSE,
            currency=currency,
            users=users,
        )
        expense_plan_map = self._get_plan_map_decimal(
            user,
            months,
            expense_categories,
            TransactionType.EXPENSE,
            currency=currency,
            users=users,
        )

        data = _build_expense_api_data(
            expense_fact_map,
            expense_plan_map,
            months,
            expense_categories,
            include_owner=_should_show_category_owner(
                expense_categories,
                scope_users,
            ),
        )
        return {'months': [m.isoformat() for m in months], 'data': data}

    def aggregate_income_api(
        self,
        user: User,
        months: list[date],
        income_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> AggregateIncomeApiDict:
        """Aggregate data for the income API endpoint."""
        _validate_income_api_inputs(user, months, income_categories)
        scope_users = _scope_users(user, users)

        income_fact_map = self._get_fact_map_decimal(
            user,
            months,
            income_categories,
            TransactionType.INCOME,
            currency=currency,
            users=users,
        )
        income_plan_map = self._get_plan_map_decimal(
            user,
            months,
            income_categories,
            TransactionType.INCOME,
            currency=currency,
            users=users,
        )

        data = _build_income_api_data(
            income_fact_map,
            income_plan_map,
            months,
            income_categories,
            include_owner=_should_show_category_owner(
                income_categories,
                scope_users,
            ),
        )
        return {'months': [m.isoformat() for m in months], 'data': data}


def get_categories(
    user: User | None,
    type_value: str,
    users: Iterable[User] | None = None,
) -> QuerySet[Category, Category]:
    """Return root categories for a user filtered by type."""
    if user is None:
        error_msg = 'User is required.'
        raise BudgetDataError(error_msg)
    scope_users = _scope_users(user, users)
    return (
        Category.objects.filter(
            user__in=scope_users,
            type=type_value,
            parent_category=None,
            system_kind='',
        )
        .select_related('user')
        .order_by('user__username', 'name')
    )


def _validate_budget_inputs(
    _user: User | None,
    months: list[date] | None,
    expense_categories: list[Category] | None,
    income_categories: list[Category] | None,
) -> None:
    if _user is None:
        raise BudgetDataError('User is required.')
    if months is None:
        raise BudgetDataError('Months list is required.')
    if expense_categories is None:
        raise BudgetDataError('Expense categories are required.')
    if income_categories is None:
        raise BudgetDataError('Income categories are required.')


def _calculate_expense_totals(
    expense_fact_map: dict[int, dict[date, Decimal]],
    expense_plan_map: dict[int, dict[date, Decimal]],
    months: list[date],
    expense_categories: list[Category],
) -> tuple[list[Decimal], list[Decimal]]:
    total_fact_expense = [Decimal(0)] * len(months)
    total_plan_expense = [Decimal(0)] * len(months)
    for i, m in enumerate(months):
        for cat in expense_categories:
            total_fact_expense[i] += expense_fact_map[cat.pk][m]
            total_plan_expense[i] += expense_plan_map[cat.pk][m]
    return total_fact_expense, total_plan_expense


def _build_expense_data(
    expense_fact_map: dict[int, dict[date, Decimal]],
    expense_plan_map: dict[int, dict[date, Decimal]],
    months: list[date],
    expense_categories: list[Category],
    include_owner: bool = False,
) -> list[ExpenseDataRowDict]:
    expense_data = []
    for cat in expense_categories:
        row: ExpenseDataRowDict = {
            'category': _category_label(cat, include_owner),
            'category_id': cat.pk,
            'fact': [],
            'plan': [],
            'diff': [],
            'percent': [],
        }
        for m in months:
            fact = expense_fact_map[cat.pk][m]
            plan = expense_plan_map[cat.pk][m]
            diff = fact - plan
            percent = (fact / plan * 100) if plan else None

            row['fact'].append(fact)
            row['plan'].append(plan)
            row['diff'].append(diff)
            row['percent'].append(
                float(percent) if percent is not None else None,
            )
        expense_data.append(row)
    return expense_data


def _calculate_income_totals(
    income_fact_map: dict[int, dict[date, Decimal]],
    income_plan_map: dict[int, dict[date, Decimal]],
    months: list[date],
    income_categories: list[Category],
) -> tuple[list[Decimal], list[Decimal]]:
    total_fact_income = [Decimal(0)] * len(months)
    total_plan_income = [Decimal(0)] * len(months)
    for i, m in enumerate(months):
        for cat in income_categories:
            total_fact_income[i] += income_fact_map[cat.pk][m]
            total_plan_income[i] += income_plan_map[cat.pk][m]
    return total_fact_income, total_plan_income


def _build_income_data(
    income_fact_map: dict[int, dict[date, Decimal]],
    income_plan_map: dict[int, dict[date, Decimal]],
    months: list[date],
    income_categories: list[Category],
    include_owner: bool = False,
) -> list[IncomeDataRowDict]:
    income_data = []
    for cat in income_categories:
        row: IncomeDataRowDict = {
            'category': _category_label(cat, include_owner),
            'category_id': cat.pk,
            'fact': [],
            'plan': [],
            'diff': [],
            'percent': [],
        }
        for m in months:
            fact = income_fact_map[cat.pk][m]
            plan = income_plan_map[cat.pk][m]
            diff = fact - plan
            percent = (fact / plan * 100) if plan else None

            row['fact'].append(fact)
            row['plan'].append(plan)
            row['diff'].append(diff)
            row['percent'].append(
                float(percent) if percent is not None else None,
            )
        income_data.append(row)
    return income_data


def _percent_float(percent: Decimal | None) -> float | None:
    return None if percent is None else round(float(percent), 2)


def _build_chart_data(
    months: list[date],
    total_fact_income: list[Decimal],
    total_plan_income: list[Decimal],
    total_fact_expense: list[Decimal],
    total_plan_expense: list[Decimal],
) -> BudgetChartDataDict:
    chart_labels = [m.strftime('%b %Y') for m in months]
    chart_plan_execution_income: list[float | None] = []
    chart_plan_execution_expense: list[float | None] = []
    chart_balance: list[float] = []

    for i in range(len(months)):
        income_percent = _calculate_percentage(
            total_fact_income[i],
            total_plan_income[i],
        )
        expense_percent = _calculate_percentage(
            total_fact_expense[i],
            total_plan_expense[i],
        )
        balance = float(total_fact_income[i]) - float(total_fact_expense[i])

        chart_plan_execution_income.append(_percent_float(income_percent))
        chart_plan_execution_expense.append(_percent_float(expense_percent))
        chart_balance.append(balance)

    return {
        'chart_labels': chart_labels,
        'chart_plan_execution_income': chart_plan_execution_income,
        'chart_plan_execution_expense': chart_plan_execution_expense,
        'chart_balance': chart_balance,
    }


def _calculate_percentage(
    fact: Decimal | int,
    plan: Decimal | int,
) -> Decimal | None:
    if plan > 0:
        fact_decimal = Decimal(fact) if isinstance(fact, int) else fact
        plan_decimal = Decimal(plan) if isinstance(plan, int) else plan
        return (fact_decimal / plan_decimal) * 100
    return None


def _validate_expense_table_inputs(
    _user: User | None,
    months: list[date] | None,
    expense_categories: list[Category] | None,
) -> None:
    if _user is None:
        raise BudgetDataError('User is required.')
    if months is None:
        raise BudgetDataError('Months list is required.')
    if expense_categories is None:
        raise BudgetDataError('Expense categories are required.')


def _build_expense_table_data(
    expense_fact_map: dict[int, dict[date, Decimal]],
    expense_plan_map: dict[int, dict[date, Decimal]],
    months: list[date],
    expense_categories: list[Category],
    include_owner: bool = False,
) -> tuple[list[ExpenseDataRowDict], list[Decimal], list[Decimal]]:
    expense_data = []
    total_fact_expense = [Decimal(0)] * len(months)
    total_plan_expense = [Decimal(0)] * len(months)

    for cat in expense_categories:
        row: ExpenseDataRowDict = {
            'category': _category_label(cat, include_owner),
            'category_id': cat.pk,
            'fact': [],
            'plan': [],
            'diff': [],
            'percent': [],
        }
        for i, m in enumerate(months):
            fact = expense_fact_map[cat.pk][m]
            plan = expense_plan_map[cat.pk][m]
            diff = fact - plan
            percent = (fact / plan * 100) if plan else None

            row['fact'].append(fact)
            row['plan'].append(plan)
            row['diff'].append(diff)
            row['percent'].append(
                float(percent) if percent is not None else None,
            )
            total_fact_expense[i] += fact
            total_plan_expense[i] += plan
        expense_data.append(row)

    return expense_data, total_fact_expense, total_plan_expense


def _validate_income_table_inputs(
    _user: User | None,
    months: list[date] | None,
    income_categories: list[Category] | None,
) -> None:
    if _user is None:
        raise BudgetDataError('User is required.')
    if months is None:
        raise BudgetDataError('Months list is required.')
    if income_categories is None:
        raise BudgetDataError('Income categories are required.')


def _build_income_table_data(
    income_fact_map: dict[int, dict[date, Decimal]],
    income_plan_map: dict[int, dict[date, Decimal]],
    months: list[date],
    income_categories: list[Category],
    include_owner: bool = False,
) -> tuple[list[IncomeDataRowDict], list[Decimal], list[Decimal]]:
    income_data = []
    total_fact_income = [Decimal(0)] * len(months)
    total_plan_income = [Decimal(0)] * len(months)

    for cat in income_categories:
        row: IncomeDataRowDict = {
            'category': _category_label(cat, include_owner),
            'category_id': cat.pk,
            'fact': [],
            'plan': [],
            'diff': [],
            'percent': [],
        }
        for i, m in enumerate(months):
            fact = income_fact_map[cat.pk][m]
            plan = income_plan_map[cat.pk][m]
            diff = fact - plan
            percent = (fact / plan * 100) if plan else None

            row['fact'].append(fact)
            row['plan'].append(plan)
            row['diff'].append(diff)
            row['percent'].append(
                float(percent) if percent is not None else None,
            )
            total_fact_income[i] += fact
            total_plan_income[i] += plan
        income_data.append(row)

    return income_data, total_fact_income, total_plan_income


def _validate_expense_api_inputs(
    _user: User | None,
    months: list[date] | None,
    expense_categories: list[Category] | None,
) -> None:
    if _user is None:
        raise BudgetDataError('User is required.')
    if months is None:
        raise BudgetDataError('Months list is required.')
    if expense_categories is None:
        raise BudgetDataError('Expense categories are required.')


def _build_income_api_data(
    income_fact_map: dict[int, dict[date, Decimal]],
    income_plan_map: dict[int, dict[date, Decimal]],
    months: list[date],
    income_categories: list[Category],
    include_owner: bool = False,
) -> list[dict[str, Any]]:
    data = []
    for cat in income_categories:
        row: dict[str, Any] = {
            'category': _category_label(cat, include_owner),
            'category_id': cat.pk,
        }
        for m in months:
            month_str = m.isoformat()
            fact = income_fact_map[cat.pk][m]
            plan = income_plan_map[cat.pk][m]
            diff = fact - plan
            percent = (fact / plan * 100) if plan else None

            row[f'fact_{month_str}'] = float(fact)
            row[f'plan_{month_str}'] = float(plan)
            row[f'diff_{month_str}'] = float(diff)
            row[f'percent_{month_str}'] = (
                float(percent) if percent is not None else None
            )
        data.append(row)
    return data


def _build_expense_api_data(
    expense_fact_map: dict[int, dict[date, Decimal]],
    expense_plan_map: dict[int, dict[date, Decimal]],
    months: list[date],
    expense_categories: list[Category],
    include_owner: bool = False,
) -> list[dict[str, Any]]:
    data = []
    for cat in expense_categories:
        row: dict[str, Any] = {
            'category': _category_label(cat, include_owner),
            'category_id': cat.pk,
        }
        for m in months:
            month_str = m.isoformat()
            fact = expense_fact_map[cat.pk][m]
            plan = expense_plan_map[cat.pk][m]
            diff = fact - plan
            percent = (fact / plan * 100) if plan else None

            row[f'fact_{month_str}'] = float(fact)
            row[f'plan_{month_str}'] = float(plan)
            row[f'diff_{month_str}'] = float(diff)
            row[f'percent_{month_str}'] = (
                float(percent) if percent is not None else None
            )
        data.append(row)
    return data


def _validate_income_api_inputs(
    _user: User | None,
    months: list[date] | None,
    income_categories: list[Category] | None,
) -> None:
    if _user is None:
        raise BudgetDataError('User is required.')
    if months is None:
        raise BudgetDataError('Months list is required.')
    if income_categories is None:
        raise BudgetDataError('Income categories are required.')

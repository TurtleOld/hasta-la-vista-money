"""Aggregation service used by the budget module.

After the income/expense merge this service depends on a single
``TransactionRepository`` and ``Category`` model from the
``transactions`` app, discriminating rows by ``type``.
"""

from calendar import monthrange
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from django.contrib.auth.models import Group
from django.db.models import QuerySet, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone
from django.utils.translation import gettext as _
from typing_extensions import TypedDict

from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.repositories import BudgetRepository
from hasta_la_vista_money.transactions.models import Category, TransactionType
from hasta_la_vista_money.transactions.repositories import TransactionRepository
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from hasta_la_vista_money.budget.models import Budget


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
    chart_plan_execution_income: list[float]
    chart_plan_execution_expense: list[float]
    chart_balance: list[float]


class BudgetProgressDict(TypedDict):
    """Budget limit progress for one month or category."""

    period: date
    category: str
    category_id: int | None
    fact: Decimal
    limit: Decimal
    remaining: Decimal
    percent: float
    progress_width: float
    status: str
    alert_threshold: int


class BudgetLimitOverviewDict(TypedDict):
    """Budget limit progress data for the budget page."""

    current_month: date | None
    monthly_limits: list[BudgetProgressDict]
    category_limits: list[BudgetProgressDict]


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
    category_ids_by_root = {
        category.pk: {category.pk} for category in categories
    }
    if not categories:
        return category_ids_by_root

    children = Category.objects.filter(
        parent_category__in=categories,
    ).values_list(
        'parent_category_id',
        'id',
    )
    for parent_id, child_id in children:
        category_ids_by_root[parent_id].add(child_id)
    return category_ids_by_root


def _get_root_id_by_category_id(
    category_ids_by_root: dict[int, set[int]],
) -> dict[int, int]:
    root_id_by_category_id = {}
    for root_id, category_ids in category_ids_by_root.items():
        for category_id in category_ids:
            root_id_by_category_id[category_id] = root_id
    return root_id_by_category_id


def _scope_users(user: User, users: Iterable[User] | None = None) -> list[User]:
    return list(users) if users is not None else [user]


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
    remaining = limit - fact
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


class BudgetService:
    """Service for budget data aggregation."""

    def __init__(
        self,
        transaction_repository: TransactionRepository,
        budget_repository: BudgetRepository,
    ) -> None:
        self.transaction_repository = transaction_repository
        self.budget_repository = budget_repository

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
        budgets = self.budget_repository.filter(
            user__in=scope_users,
            period__in=months,
            currency=currency,
        )
        budget_by_key: dict[tuple[date, int], Budget] = {}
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
            else:
                budget_by_key[(budget.period, budget.category_id)] = budget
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
            category_limits.append(
                _build_budget_progress(
                    period=current_month,
                    category=_category_label(category, include_owner),
                    category_id=category.pk,
                    fact=fact_map[category.pk][current_month],
                    limit=(
                        category_budget.amount_limit
                        if category_budget is not None
                        else Decimal(0)
                    ),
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
        plans = self.budget_repository.filter(
            user__in=scope_users,
            period__in=months,
            category__in=categories,
            category__type=type_value,
            currency=currency,
        ).values('category_id', 'period', 'amount_limit')

        plan_map: dict[int, dict[date, Decimal]] = defaultdict(
            lambda: defaultdict(lambda: Decimal(0)),
        )
        for row in plans:
            amount = row['amount_limit']
            period = row['period'].replace(day=1)
            plan_map[row['category_id']][period] = (
                Decimal(str(amount)) if amount else Decimal(0)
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


def _build_chart_data(
    months: list[date],
    total_fact_income: list[Decimal],
    total_plan_income: list[Decimal],
    total_fact_expense: list[Decimal],
    total_plan_expense: list[Decimal],
) -> BudgetChartDataDict:
    chart_labels = [m.strftime('%b %Y') for m in months]
    chart_plan_execution_income: list[float] = []
    chart_plan_execution_expense: list[float] = []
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

        chart_plan_execution_income.append(float(income_percent))
        chart_plan_execution_expense.append(float(expense_percent))
        chart_balance.append(balance)

    return {
        'chart_labels': chart_labels,
        'chart_plan_execution_income': chart_plan_execution_income,
        'chart_plan_execution_expense': chart_plan_execution_expense,
        'chart_balance': chart_balance,
    }


def _calculate_percentage(fact: Decimal | int, plan: Decimal | int) -> Decimal:
    if plan > 0:
        fact_decimal = Decimal(fact) if isinstance(fact, int) else fact
        plan_decimal = Decimal(plan) if isinstance(plan, int) else plan
        return (fact_decimal / plan_decimal) * 100
    return Decimal(0) if fact == 0 else Decimal(100)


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

            row[f'fact_{month_str}'] = fact
            row[f'plan_{month_str}'] = plan
            row[f'diff_{month_str}'] = diff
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

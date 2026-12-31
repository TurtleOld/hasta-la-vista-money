from calendar import monthrange
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from dateutil.relativedelta import relativedelta
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db.models import Q, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone
from django.utils.translation import gettext
from typing_extensions import TypedDict

from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.budget.services.category_tree import (
    ancestor_ids,
    category_tree_maps,
    drop_shadowed_category_budgets,
    subtree_ids,
)
from hasta_la_vista_money.transactions.models import (
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.cache import (
    get_dashboard_summary_cache_key,
    statistics_scope_key,
)
from hasta_la_vista_money.users.services.groups import (
    get_family_groups,
    readable_groups,
    readable_users,
)


class MonthDataDict(TypedDict, total=False):
    """Month data.

    Attributes:
        month: Month identifier.
        expenses: Total expenses for month.
        income: Total income for month.
        savings: Savings for month.
        savings_percent: Savings percentage.
        balance: Balance for month.
        planned_income: Planned income for month.
        planned_expenses: Planned expenses for month.
        deviation: Actual savings minus planned savings.
    """

    month: str
    expenses: float
    income: float
    savings: float
    savings_percent: float
    balance: float
    month_start: str
    month_end: str
    planned_income: float
    planned_expenses: float
    deviation: float


class BudgetDataDict(TypedDict):
    """Budget vs actual data for a single budget limit.

    Attributes:
        category_name: Category name or 'Общий лимит'.
        period: Human-readable month string.
        amount_limit: Budget limit amount.
        actual_expenses: Actual expenses in this period/category.
        usage_percent: Percentage of limit used.
        alert_threshold: Warning threshold percentage.
        over_limit: Whether actual exceeds limit.
        near_limit: Whether actual is between threshold and limit.
    """

    category_name: str
    period: str
    amount_limit: float
    actual_expenses: float
    usage_percent: float
    alert_threshold: int
    over_limit: bool
    near_limit: bool


class PlanFactTotalsDict(TypedDict):
    """Aggregated plan vs fact totals for a single transaction type.

    Attributes:
        fact: Actual total amount for the period.
        plan: Total planned amount for the period.
        diff: fact minus plan.
    """

    fact: float
    plan: float
    diff: float


class PlanFactSummaryDict(TypedDict):
    """Plan vs fact summary for the period, split by transaction type."""

    expense: PlanFactTotalsDict
    income: PlanFactTotalsDict


class PlanFactDeviationDict(TypedDict):
    """A single category's plan vs fact deviation.

    Attributes:
        category_id: Category primary key.
        category_name: Category name.
        planning_type: 'expense' or 'income'.
        fact: Actual amount for the category in the period.
        plan: Planned amount for the category in the period.
        diff: fact minus plan (signed).
        abs_diff: Absolute value of diff, used for ranking.
    """

    category_id: int
    category_name: str
    planning_type: str
    fact: float
    plan: float
    diff: float
    abs_diff: float


class PlanFactEngagementDict(TypedDict):
    """Motivating feedback row for the Plan/Fact tab.

    Attributes:
        categories_with_plan: Number of expense categories with a budget
            entry in the period (Y).
        categories_within_plan: Of those, the number where fact <= plan (X).
        diff: fact minus plan, summed over the planned categories only
            (negative means saved overall, positive means overspent).
        abs_diff: Absolute value of diff, for display.
    """

    categories_with_plan: int
    categories_within_plan: int
    diff: float
    abs_diff: float


class SuggestedPlanCategoryDict(TypedDict):
    """A category proposed for planning on the Plan/Fact tab.

    Attributes:
        category_id: Category primary key.
        category_name: Category name.
        suggested_amount: Average actual expense for the category over the
            last 3 calendar months (fixed window).
    """

    category_id: int
    category_name: str
    suggested_amount: float


class StatisticsChoiceDict(TypedDict):
    """Generic select option for the statistics filter form."""

    value: str
    label: str


@dataclass(frozen=True)
class StatisticsFilters:
    """GET parameters shared by all detailed statistics tabs."""

    period: str = '6'
    date_from: date | None = None
    date_to: date | None = None
    account_ids: list[int] = field(default_factory=list)
    currency: str = ''
    category_keys: list[str] = field(default_factory=list)
    member: str = 'my'
    group_id: str = ''
    operations_page: int = 1
    transfers_page: int = 1
    receipts_page: int = 1
    operations_sort: str = '-date'
    transfers_sort: str = '-exchange_date'
    receipts_sort: str = '-receipt_date'
    operations_search: str = ''
    transfers_search: str = ''
    receipts_search: str = ''

    @classmethod
    def from_query(cls, query: Any) -> 'StatisticsFilters':
        period = query.get('period', '6')
        if period not in {'month', '3', '6', '12', 'range'}:
            period = '6'
        raw_member = query.get('member')
        member = _normalize_member_filter(raw_member or 'my')
        direct_group = (
            _normalize_group_filter(query.get('group_id'))
            if raw_member is None
            else ''
        )
        if direct_group:
            member = f'{constants.GROUP_SCOPE_PREFIX}{direct_group}'
        return cls(
            period=period,
            date_from=_parse_filter_date(query.get('date_from')),
            date_to=_parse_filter_date(query.get('date_to')),
            account_ids=[
                int(value)
                for value in query.getlist('account')
                if value.isdigit()
            ],
            currency=query.get('currency', '').strip().upper(),
            category_keys=list(query.getlist('category')),
            member=member,
            group_id=_group_from_member(member) or direct_group,
            operations_page=_positive_int(query.get('operations_page')),
            transfers_page=_positive_int(query.get('transfers_page')),
            receipts_page=_positive_int(query.get('receipts_page')),
            operations_sort=_allowed_sort(
                query.get('operations_sort'),
                {'date', '-date', 'amount', '-amount'},
                '-date',
            ),
            transfers_sort=_allowed_sort(
                query.get('transfers_sort'),
                {'exchange_date', '-exchange_date', 'amount', '-amount'},
                '-exchange_date',
            ),
            receipts_sort=_allowed_sort(
                query.get('receipts_sort'),
                {
                    'receipt_date',
                    '-receipt_date',
                    'total_sum',
                    '-total_sum',
                },
                '-receipt_date',
            ),
            operations_search=query.get('operations_search', '').strip(),
            transfers_search=query.get('transfers_search', '').strip(),
            receipts_search=query.get('receipts_search', '').strip(),
        )

    def _query_params(
        self,
        *,
        with_tables: bool,
    ) -> list[tuple[str, str | int]]:
        params: list[tuple[str, str | int]] = []
        optional_params: list[tuple[str, str | int, bool]] = [
            ('period', self.period, self.period != '6'),
            (
                'date_from',
                (
                    self.date_from.strftime(
                        constants.HTML5_DATE_INPUT_FORMAT,
                    )
                    if self.date_from
                    else ''
                ),
                bool(self.date_from),
            ),
            (
                'date_to',
                (
                    self.date_to.strftime(
                        constants.HTML5_DATE_INPUT_FORMAT,
                    )
                    if self.date_to
                    else ''
                ),
                bool(self.date_to),
            ),
            ('currency', self.currency, bool(self.currency)),
            ('member', self.member, self.member != 'my'),
            (
                'group_id',
                self.group_id,
                bool(self.group_id)
                and not self.member.startswith(constants.GROUP_SCOPE_PREFIX),
            ),
        ]
        if with_tables:
            optional_params.extend(
                [
                    (
                        'operations_page',
                        self.operations_page,
                        self.operations_page != 1,
                    ),
                    (
                        'transfers_page',
                        self.transfers_page,
                        self.transfers_page != 1,
                    ),
                    (
                        'receipts_page',
                        self.receipts_page,
                        self.receipts_page != 1,
                    ),
                    (
                        'operations_sort',
                        self.operations_sort,
                        self.operations_sort != '-date',
                    ),
                    (
                        'transfers_sort',
                        self.transfers_sort,
                        self.transfers_sort != '-exchange_date',
                    ),
                    (
                        'receipts_sort',
                        self.receipts_sort,
                        self.receipts_sort != '-receipt_date',
                    ),
                    (
                        'operations_search',
                        self.operations_search,
                        bool(self.operations_search),
                    ),
                    (
                        'transfers_search',
                        self.transfers_search,
                        bool(self.transfers_search),
                    ),
                    (
                        'receipts_search',
                        self.receipts_search,
                        bool(self.receipts_search),
                    ),
                ],
            )
        params.extend(
            (name, value) for name, value, enabled in optional_params if enabled
        )
        params.extend(
            ('account', account_id) for account_id in self.account_ids
        )
        params.extend(
            ('category', category_key) for category_key in self.category_keys
        )
        return params

    @property
    def query_string(self) -> str:
        return urlencode(self._query_params(with_tables=True))

    @property
    def cache_suffix(self) -> str:
        """Ключ кеша агрегатов: без страниц, сортировок и поиска таблиц."""
        return urlencode(self._query_params(with_tables=False)) or 'default'

    def date_range(self, today: date) -> tuple[date, date]:
        if self.period == 'range':
            start = self.date_from or date(2000, 1, 1)
            end = self.date_to or today
            return (end, start) if start > end else (start, end)
        if self.period == 'month':
            return today.replace(day=1), today

        months_count = int(self.period)
        start = today.replace(day=1) - relativedelta(
            months=months_count - constants.ONE,
        )
        return start, today


def _parse_filter_date(value: str | None) -> date | None:
    if not value:
        return None
    normalized_value = value.strip()
    try:
        if '/' in normalized_value:
            day, month, year = normalized_value.split('/')
            return date(int(year), int(month), int(day))
        return date.fromisoformat(normalized_value)
    except (TypeError, ValueError):
        return None


def _positive_int(value: str | None) -> int:
    if value and value.isdigit():
        return max(1, int(value))
    return 1


def _allowed_sort(
    value: str | None,
    allowed_values: set[str],
    default: str,
) -> str:
    if value in allowed_values:
        return value
    return default


def _normalize_member_filter(value: str | None) -> str:
    result = 'my'
    if value in {'my', 'family'}:
        result = value
    elif value == 'all':
        result = 'family'
    elif value and value.startswith(constants.GROUP_SCOPE_PREFIX):
        group_id = _normalize_group_filter(
            value.removeprefix(constants.GROUP_SCOPE_PREFIX),
        )
        if group_id:
            result = f'{constants.GROUP_SCOPE_PREFIX}{group_id}'
    elif value and value.startswith('user-'):
        user_id = value.removeprefix('user-')
        if user_id.isdigit():
            result = value
    elif value and value.isdigit():
        result = f'user-{value}'
    return result


def _group_from_member(member: str) -> str:
    """Номер группы из значения селекта ``group:<id>``, иначе пусто."""
    if not member.startswith(constants.GROUP_SCOPE_PREFIX):
        return ''
    return _normalize_group_filter(
        member.removeprefix(constants.GROUP_SCOPE_PREFIX),
    )


def _normalize_group_filter(value: str | None) -> str:
    """Группа, выбранная как Область чтения, либо пустая строка."""
    if not value:
        return ''
    normalized = value.strip()
    if normalized in {'my', 'family'}:
        return normalized
    if not normalized.isascii() or not normalized.isdigit():
        return ''
    try:
        int(normalized)
    except ValueError:
        return ''
    return normalized


def _date_to_aware(value: date, *, end_of_day: bool = False) -> datetime:
    edge = time.max if end_of_day else time.min
    return timezone.make_aware(datetime.combine(value, edge))


def _month_ranges_for_filter(
    today: date,
    stats_filter: StatisticsFilters,
) -> list[tuple[date, date, date]]:
    start, end = stats_filter.date_range(today)
    first_month = start.replace(day=1)
    last_month = end.replace(day=1)

    ranges = []
    current = first_month
    while current <= last_month:
        last_day = monthrange(current.year, current.month)[1]
        month_end = current.replace(day=last_day)
        ranges.append((current, max(current, start), min(month_end, end)))
        current = current + relativedelta(months=constants.ONE)
    return ranges


def _period_choices() -> list[StatisticsChoiceDict]:
    return [
        {'value': 'month', 'label': gettext('Текущий месяц')},
        {'value': '3', 'label': gettext('3 месяца')},
        {'value': '6', 'label': gettext('6 месяцев')},
        {'value': '12', 'label': gettext('12 месяцев')},
        {'value': 'range', 'label': gettext('Диапазон')},
    ]


def _resolve_statistics_members(
    user: User,
    stats_filter: StatisticsFilters,
) -> list[User]:
    group_id = stats_filter.group_id or _group_from_member(stats_filter.member)
    if group_id:
        return readable_users(user, group_id)
    if stats_filter.member == 'my':
        return [user]

    family_users = readable_users(user, 'family')
    if stats_filter.member == 'family':
        return family_users
    if stats_filter.member.startswith('user-'):
        user_id = stats_filter.member.removeprefix('user-')
        if user_id.isdigit():
            selected = [
                member for member in family_users if member.pk == int(user_id)
            ]
            if selected:
                return selected
    return [user]


def _member_choices(
    user: User,
    request: Any | None,
) -> list[StatisticsChoiceDict]:
    if request is None:
        return [{'value': 'my', 'label': gettext('Мои данные')}]

    family_groups = get_family_groups(user, request)
    family_users = readable_users(user, 'family')
    choices: list[StatisticsChoiceDict] = [
        {'value': 'my', 'label': gettext('Мои данные')},
    ]
    if family_groups:
        choices.append({'value': 'family', 'label': gettext('Вся семья')})
    choices.extend(
        {
            'value': f'{constants.GROUP_SCOPE_PREFIX}{group.pk}',
            'label': gettext('Группа: %(name)s') % {'name': group.name},
        }
        for group in readable_groups(user)
    )
    choices.extend(
        {'value': f'user-{member.pk}', 'label': member.username}
        for member in family_users
        if member.pk == user.pk or family_groups
    )
    return choices


def _category_tree_maps(
    users: Iterable[User],
) -> tuple[dict[int, int | None], dict[int, set[int]]]:
    return category_tree_maps(users)


def _subtree_ids(
    category_id: int,
    children_by_id: dict[int, set[int]],
) -> set[int]:
    return subtree_ids(category_id, children_by_id)


def _drop_parent_budgets(
    budgets: list[Budget],
    children_by_id: dict[int, set[int]],
) -> list[Budget]:
    return drop_shadowed_category_budgets(budgets, children_by_id)


def _planning_amounts_by_month(
    users: Iterable[User],
    period_start: date,
    period_end: date,
    currency: str,
) -> tuple[dict[date, float], dict[date, float]]:
    """Aggregate planned income and expense amounts by month."""
    users_list = list(users)
    _parent_by_id, children_by_id = _category_tree_maps(users_list)
    budgets = list(
        Budget.objects.filter(
            user__in=users_list,
            category__isnull=False,
            amount_limit__gt=0,
            period__gte=period_start.replace(day=1),
            period__lte=period_end.replace(day=1),
            currency=currency,
        ).select_related('category'),
    )

    income_by_month: dict[date, float] = defaultdict(float)
    expense_by_month: dict[date, float] = defaultdict(float)
    for budget in _drop_parent_budgets(budgets, children_by_id):
        category = budget.category
        if category is None:
            continue
        month_date = budget.period.replace(day=1)
        value = float(budget.amount_limit)
        if category.type == TransactionType.INCOME:
            income_by_month[month_date] += value
        else:
            expense_by_month[month_date] += value
    return dict(income_by_month), dict(expense_by_month)


def _aggregate_amounts_by_month(
    type_value: str,
    users: Iterable[User],
    stats_filter: StatisticsFilters,
    start: date,
    end: date,
) -> dict[date, float]:
    """Aggregate transaction amounts by month for the given period."""
    from hasta_la_vista_money.users.services.category_statistics_service import (
        _filtered_transactions,
    )

    monthly_totals = (
        _filtered_transactions(
            type_value,
            users,
            stats_filter,
            start=start,
            end=end,
        )
        .annotate(month=TruncMonth('date'))
        .values('month')
        .annotate(total=Sum('amount'))
        .order_by('month')
    )

    return {
        item['month'].date(): float(item['total'] or 0)
        for item in monthly_totals
        if item['month'] is not None
    }


def _sum_amount_for_period(
    type_value: str,
    users: Iterable[User],
    start: date,
    end: date,
    stats_filter: StatisticsFilters,
) -> float:
    from hasta_la_vista_money.users.services.category_statistics_service import (
        _filtered_transactions,
    )

    queryset = _filtered_transactions(
        type_value,
        users,
        stats_filter,
        start=start,
        end=end,
    )
    return float(queryset.aggregate(total=Sum('amount'))['total'] or 0)


def _six_months_data(
    users: Iterable[User],
    today: date,
    stats_filter: StatisticsFilters,
) -> list[MonthDataDict]:
    from hasta_la_vista_money.users.services.category_statistics_service import (
        _receipt_amounts_by_bucket,
    )

    out = []

    month_ranges = _month_ranges_for_filter(today, stats_filter)
    if month_ranges:
        period_start = month_ranges[0][1]
        period_end = month_ranges[-1][2]
        expense_by_month = _aggregate_amounts_by_month(
            TransactionType.EXPENSE,
            users,
            stats_filter,
            period_start,
            period_end,
        )
        income_by_month = _aggregate_amounts_by_month(
            TransactionType.INCOME,
            users,
            stats_filter,
            period_start,
            period_end,
        )
        receipt_expenses, receipt_income = _receipt_amounts_by_bucket(
            users,
            stats_filter,
            period_start,
            period_end,
            monthly=True,
        )
        planned_income_by_month, planned_expense_by_month = (
            _planning_amounts_by_month(
                users,
                period_start,
                period_end,
                stats_filter.currency,
            )
        )
    else:
        expense_by_month = {}
        income_by_month = {}
        receipt_expenses = {}
        receipt_income = {}
        planned_income_by_month = {}
        planned_expense_by_month = {}

    for m_start, range_start, range_end in month_ranges:
        exp_sum = expense_by_month.get(m_start, 0.0) + receipt_expenses.get(
            m_start,
            0.0,
        )
        inc_sum = income_by_month.get(m_start, 0.0) + receipt_income.get(
            m_start,
            0.0,
        )
        plan_inc = planned_income_by_month.get(m_start, 0.0)
        plan_exp = planned_expense_by_month.get(m_start, 0.0)
        out.append(
            {
                'month': m_start.strftime('%B %Y'),
                'expenses': exp_sum,
                'income': inc_sum,
                'savings': inc_sum - exp_sum,
                'month_start': range_start.isoformat(),
                'month_end': range_end.isoformat(),
                'planned_income': plan_inc,
                'planned_expenses': plan_exp,
                'deviation': (inc_sum - exp_sum) - (plan_inc - plan_exp),
            },
        )

    if out:
        first_month_start = str(out[0]['month_start'])
        first_month_start_date = date.fromisoformat(first_month_start)
        period_end_date: date = first_month_start_date - timedelta(days=1)

        total_income_before = _sum_amount_for_period(
            TransactionType.INCOME,
            users,
            date(2000, 1, 1),
            period_end_date,
            stats_filter,
        )
        total_expense_before = _sum_amount_for_period(
            TransactionType.EXPENSE,
            users,
            date(2000, 1, 1),
            period_end_date,
            stats_filter,
        )
        receipt_expenses_before, receipt_income_before = (
            _receipt_amounts_by_bucket(
                users,
                stats_filter,
                date(2000, 1, 1),
                period_end_date,
                monthly=False,
            )
        )

        running_balance = (
            total_income_before
            + sum(receipt_income_before.values())
            - total_expense_before
            - sum(receipt_expenses_before.values())
        )
    else:
        running_balance = 0.0

    for m in out:
        income_raw = m.get('income', 0.0) or 0.0
        expenses_raw = m.get('expenses', 0.0) or 0.0
        savings_raw = m.get('savings', 0.0) or 0.0
        income_val = (
            float(income_raw)
            if isinstance(income_raw, int | float | str)
            else 0.0
        )
        expenses_val = (
            float(expenses_raw)
            if isinstance(expenses_raw, int | float | str)
            else 0.0
        )
        savings_val = (
            float(savings_raw)
            if isinstance(savings_raw, int | float | str)
            else 0.0
        )
        m['savings_percent'] = (
            savings_val / income_val * constants.PERCENTAGE_MULTIPLIER
            if income_val > constants.ZERO
            else float(constants.ZERO)
        )

        running_balance = running_balance + income_val - expenses_val
        m['balance'] = round(running_balance, 2)
    return out  # type: ignore[return-value]


def _budgets_data(
    users: Iterable[User],
    period_start: date,
    period_end: date,
    *,
    currency: str,
    group: Group | None = None,
    family_scope: bool = False,
) -> list[BudgetDataDict]:
    """Build budget vs actual data for all budgets within the period."""
    users_list = list(users)
    _parent_by_id, children_by_id = _category_tree_maps(users_list)
    is_family_scope = family_scope or group is not None or len(users_list) > 1
    if is_family_scope:
        owner_filter = Q(user__in=users_list, category__isnull=False)
        if group is not None:
            owner_filter |= Q(
                group=group,
                user__isnull=True,
                category__isnull=True,
            )
    else:
        owner_filter = Q(user__in=users_list)
    budgets = (
        Budget.objects.filter(
            owner_filter,
            currency=currency,
            amount_limit__gt=0,
            period__gte=period_start.replace(day=1),
            period__lte=period_end.replace(day=1),
        )
        .filter(
            Q(category__isnull=True)
            | Q(category__type=TransactionType.EXPENSE),
        )
        .select_related('category')
        .order_by('period', 'category__name')
    )

    budget_list = _drop_parent_budgets(list(budgets), children_by_id)
    category_totals: dict[tuple[date, int | None], Decimal] = defaultdict(
        Decimal,
    )
    month_totals: dict[date, Decimal] = defaultdict(Decimal)
    if budget_list:
        last_month = period_end.replace(day=1)
        last_day = monthrange(last_month.year, last_month.month)[1]
        rows = (
            Transaction.objects.without_adjustments()
            .filter(
                user__in=users_list,
                account__currency=currency,
                type=TransactionType.EXPENSE,
                date__gte=_date_to_aware(period_start.replace(day=1)),
                date__lte=_date_to_aware(
                    last_month.replace(day=last_day),
                    end_of_day=True,
                ),
            )
            .annotate(month=TruncMonth('date'))
            .values('month', 'category_id')
            .annotate(total=Sum('amount'))
        )
        for row in rows:
            month = row['month'].date()
            category_totals[(month, row['category_id'])] += row['total']
            month_totals[month] += row['total']

    result: list[BudgetDataDict] = []
    for budget in budget_list:
        if budget.category_id:
            total = sum(
                (
                    category_totals[(budget.period, category_id)]
                    for category_id in _subtree_ids(
                        budget.category_id,
                        children_by_id,
                    )
                ),
                Decimal(0),
            )
        else:
            total = month_totals[budget.period]
        actual = float(total or 0)
        limit = float(budget.amount_limit)
        usage_pct = (
            round(actual / limit * constants.PERCENTAGE_MULTIPLIER, 1)
            if limit > 0
            else 0.0
        )

        category = budget.category
        result.append(
            {
                'category_name': category.name
                if category is not None
                else gettext('Общий лимит'),
                'period': budget.period.strftime('%B %Y'),
                'amount_limit': limit,
                'actual_expenses': actual,
                'usage_percent': usage_pct,
                'alert_threshold': budget.alert_threshold,
                'over_limit': usage_pct >= constants.ONE_HUNDRED,
                'near_limit': usage_pct >= budget.alert_threshold
                and usage_pct < constants.ONE_HUNDRED,
            },
        )
    return result


def _aware_period_bounds(
    period_start: date,
    period_end: date,
) -> tuple[datetime, datetime]:
    return (
        _date_to_aware(period_start),
        _date_to_aware(period_end, end_of_day=True),
    )


def _plan_fact_summary(
    users: Iterable[User],
    period_start: date,
    period_end: date,
    *,
    currency: str,
) -> PlanFactSummaryDict:
    """Aggregate budget plan vs actual totals for the period, by type."""
    users_list = list(users)
    start_dt, end_dt = _aware_period_bounds(period_start, period_end)
    _parent_by_id, children_by_id = _category_tree_maps(users_list)

    budgets = list(
        Budget.objects.filter(
            user__in=users_list,
            category__isnull=False,
            amount_limit__gt=0,
            currency=currency,
            period__gte=period_start.replace(day=1),
            period__lte=period_end.replace(day=1),
        ).select_related('category'),
    )
    plan_by_type: dict[str, float] = defaultdict(float)
    for budget in _drop_parent_budgets(budgets, children_by_id):
        category = budget.category
        if category is None:
            continue
        plan_by_type[category.type] += float(budget.amount_limit)

    fact_totals = (
        Transaction.objects.without_adjustments()
        .filter(
            user__in=users_list,
            account__currency=currency,
            type__in=(TransactionType.EXPENSE, TransactionType.INCOME),
            date__gte=start_dt,
            date__lte=end_dt,
        )
        .values('type')
        .annotate(total=Sum('amount'))
    )
    fact_by_type = {
        row['type']: float(row['total'] or 0) for row in fact_totals
    }

    def _totals(type_value: str) -> PlanFactTotalsDict:
        fact = fact_by_type.get(type_value, 0.0)
        plan = plan_by_type.get(type_value, 0.0)
        return {'fact': fact, 'plan': plan, 'diff': fact - plan}

    return {
        'expense': _totals(TransactionType.EXPENSE),
        'income': _totals(TransactionType.INCOME),
    }


def _plan_fact_top_deviations(
    users: Iterable[User],
    period_start: date,
    period_end: date,
    limit: int = 5,
    *,
    currency: str,
) -> list[PlanFactDeviationDict]:
    """Top categories by absolute |fact - plan| deviation in the period."""
    users_list = list(users)
    start_dt, end_dt = _aware_period_bounds(period_start, period_end)
    _parent_by_id, children_by_id = _category_tree_maps(users_list)
    budgets = list(
        Budget.objects.filter(
            user__in=users_list,
            category__isnull=False,
            amount_limit__gt=0,
            currency=currency,
            period__gte=period_start.replace(day=1),
            period__lte=period_end.replace(day=1),
        ).select_related('category'),
    )
    plan_by_month: dict[tuple[date, int, str], tuple[str, float]] = {}
    for budget in _drop_parent_budgets(budgets, children_by_id):
        category = budget.category
        category_id = budget.category_id
        if category is None or category_id is None:
            continue
        key = (budget.period.replace(day=1), category_id, category.type)
        name, existing = plan_by_month.get(key, (category.name, 0.0))
        plan_by_month[key] = (name, existing + float(budget.amount_limit))

    needed_ids: set[int] = set()
    for _month, category_id, _planning_type in plan_by_month:
        needed_ids |= _subtree_ids(category_id, children_by_id)

    fact_rows = (
        Transaction.objects.without_adjustments()
        .filter(
            user__in=users_list,
            account__currency=currency,
            type__in=(TransactionType.EXPENSE, TransactionType.INCOME),
            category_id__in=needed_ids,
            date__gte=start_dt,
            date__lte=end_dt,
        )
        .annotate(month=TruncMonth('date'))
        .values('month', 'category_id', 'type')
        .annotate(total=Sum('amount'))
    )
    fact_by_month_category = {
        (
            row['month'].date().replace(day=1),
            row['category_id'],
            row['type'],
        ): float(row['total'] or 0)
        for row in fact_rows
    }
    rolled_plan: dict[tuple[int, str], tuple[str, float]] = {}
    rolled_fact: dict[tuple[int, str], float] = defaultdict(float)
    for (month, category_id, planning_type), (
        category_name,
        plan_amount,
    ) in plan_by_month.items():
        rolled_key = (category_id, planning_type)
        name, existing_plan = rolled_plan.get(
            rolled_key,
            (category_name, 0.0),
        )
        rolled_plan[rolled_key] = (name, existing_plan + plan_amount)
        rolled_fact[rolled_key] += sum(
            (
                fact_by_month_category.get(
                    (month, sub_id, planning_type),
                    0.0,
                )
                for sub_id in _subtree_ids(category_id, children_by_id)
            ),
            0.0,
        )

    result: list[PlanFactDeviationDict] = []
    for (category_id, planning_type), (
        category_name,
        plan_amount,
    ) in rolled_plan.items():
        fact_amount = rolled_fact[(category_id, planning_type)]
        diff = fact_amount - plan_amount
        result.append(
            {
                'category_id': category_id,
                'category_name': category_name,
                'planning_type': planning_type,
                'fact': fact_amount,
                'plan': plan_amount,
                'diff': diff,
                'abs_diff': abs(diff),
            },
        )

    result.sort(key=lambda item: item['abs_diff'], reverse=True)
    return result[:limit]


def _plan_fact_engagement(
    users: Iterable[User],
    period_start: date,
    period_end: date,
    *,
    currency: str,
) -> PlanFactEngagementDict:
    """Motivating feedback: how many expense categories stayed within plan."""
    users_list = list(users)
    start_dt, end_dt = _aware_period_bounds(period_start, period_end)
    _parent_by_id, children_by_id = _category_tree_maps(users_list)
    budgets = list(
        Budget.objects.filter(
            user__in=users_list,
            category__isnull=False,
            category__type=TransactionType.EXPENSE,
            amount_limit__gt=0,
            currency=currency,
            period__gte=period_start.replace(day=1),
            period__lte=period_end.replace(day=1),
        ).select_related('category'),
    )
    plan_by_month: dict[tuple[date, int], float] = defaultdict(float)
    for budget in _drop_parent_budgets(budgets, children_by_id):
        category_id = budget.category_id
        if category_id is None:
            continue
        plan_by_month[(budget.period.replace(day=1), category_id)] += float(
            budget.amount_limit,
        )

    needed_ids: set[int] = set()
    for _month, category_id in plan_by_month:
        needed_ids |= _subtree_ids(category_id, children_by_id)

    fact_rows = (
        Transaction.objects.without_adjustments()
        .filter(
            user__in=users_list,
            account__currency=currency,
            type=TransactionType.EXPENSE,
            category_id__in=needed_ids,
            date__gte=start_dt,
            date__lte=end_dt,
        )
        .annotate(month=TruncMonth('date'))
        .values('month', 'category_id')
        .annotate(total=Sum('amount'))
    )
    fact_by_month_category = {
        (row['month'].date().replace(day=1), row['category_id']): float(
            row['total'] or 0,
        )
        for row in fact_rows
    }
    rolled_plan: dict[int, float] = defaultdict(float)
    rolled_fact: dict[int, float] = defaultdict(float)
    for (month, category_id), plan_amount in plan_by_month.items():
        rolled_plan[category_id] += plan_amount
        rolled_fact[category_id] += sum(
            (
                fact_by_month_category.get((month, sub_id), 0.0)
                for sub_id in _subtree_ids(category_id, children_by_id)
            ),
            0.0,
        )

    categories_within_plan = 0
    diff_total = 0.0
    for category_id, plan_amount in rolled_plan.items():
        fact_amount = rolled_fact[category_id]
        diff_total += fact_amount - plan_amount
        if fact_amount <= plan_amount:
            categories_within_plan += 1

    return {
        'categories_with_plan': len(rolled_plan),
        'categories_within_plan': categories_within_plan,
        'diff': diff_total,
        'abs_diff': abs(diff_total),
    }


def _suggested_plan_categories(
    users: Iterable[User],
    today: date,
    period_start: date,
    period_end: date,
    limit: int = 5,
    *,
    currency: str,
) -> list[SuggestedPlanCategoryDict]:
    """Top expense categories worth planning, from a fixed 3-month window.

    Only categories with no budget entry in the statistics period are
    considered, regardless of how period_start/period_end are set — the
    3-month spending window used to compute the suggested amount is
    always the last 3 calendar months relative to today.
    """
    users_list = list(users)
    window_start = today.replace(day=1) - relativedelta(months=2)
    window_start_dt = _date_to_aware(window_start)
    window_end_dt = _date_to_aware(today, end_of_day=True)
    parent_by_id, children_by_id = _category_tree_maps(users_list)

    planned_category_ids = set(
        Budget.objects.filter(
            user__in=users_list,
            category__isnull=False,
            category__type=TransactionType.EXPENSE,
            amount_limit__gt=0,
            currency=currency,
            period__gte=period_start.replace(day=1),
            period__lte=period_end.replace(day=1),
        ).values_list('category_id', flat=True),
    )
    covered_ids: set[int] = set()
    for category_id in planned_category_ids:
        covered_ids |= _subtree_ids(category_id, children_by_id)
        covered_ids |= ancestor_ids(category_id, parent_by_id)

    fact_rows = (
        Transaction.objects.without_adjustments()
        .filter(
            user__in=users_list,
            account__currency=currency,
            type=TransactionType.EXPENSE,
            category_id__isnull=False,
            category__system_kind='',
            date__gte=window_start_dt,
            date__lte=window_end_dt,
        )
        .exclude(category_id__in=covered_ids)
        .values('category_id', 'category__name')
        .annotate(total=Sum('amount'))
        .order_by('-total')[:limit]
    )

    return [
        {
            'category_id': row['category_id'],
            'category_name': row['category__name'],
            'suggested_amount': float(row['total'] or 0) / constants.THREE,
        }
        for row in fact_rows
    ]


class DashboardSummaryStatisticsDict(TypedDict):
    """Lean dashboard payload for the SPA widgets."""

    months_data: list[MonthDataDict]
    top_expense_categories: list[dict[str, Any]]


def get_dashboard_summary_statistics(
    user: User,
    currency: str,
    users: Iterable[User] | None = None,
) -> DashboardSummaryStatisticsDict:
    """Return the dashboard widget payload in one currency."""
    selected_users = list(users or [user])
    scope = statistics_scope_key(member.pk for member in selected_users)
    cache_key = get_dashboard_summary_cache_key(
        user.pk,
        currency,
        scope,
    )
    cached_stats = cache.get(cache_key)

    if cached_stats is not None:
        return cached_stats  # type: ignore[no-any-return]

    now = timezone.now()
    today = now.date()
    stats_filter = StatisticsFilters(currency=currency)
    start, end = stats_filter.date_range(today)

    from hasta_la_vista_money.users.services.category_statistics_service import (
        _top_categories_qs,
    )

    stats: DashboardSummaryStatisticsDict = {
        'months_data': _six_months_data(
            selected_users,
            today,
            stats_filter,
        ),
        'top_expense_categories': list(
            _top_categories_qs(
                TransactionType.EXPENSE,
                selected_users,
                stats_filter,
                start,
                end,
            ),
        ),
    }

    cache.set(cache_key, stats, constants.DASHBOARD_CACHE_TIMEOUT)
    return stats


# ---------------------------------------------------------------------------
# Re-exported from original location for internal cross-module use
# ---------------------------------------------------------------------------

__all__ = [
    'BudgetDataDict',
    'DashboardSummaryStatisticsDict',
    'MonthDataDict',
    'PlanFactDeviationDict',
    'PlanFactEngagementDict',
    'PlanFactSummaryDict',
    'PlanFactTotalsDict',
    'StatisticsChoiceDict',
    'StatisticsFilters',
    'SuggestedPlanCategoryDict',
    '_aggregate_amounts_by_month',
    '_allowed_sort',
    '_aware_period_bounds',
    '_budgets_data',
    '_date_to_aware',
    '_member_choices',
    '_month_ranges_for_filter',
    '_normalize_member_filter',
    '_parse_filter_date',
    '_period_choices',
    '_plan_fact_engagement',
    '_plan_fact_summary',
    '_plan_fact_top_deviations',
    '_planning_amounts_by_month',
    '_positive_int',
    '_resolve_statistics_members',
    '_six_months_data',
    '_suggested_plan_categories',
    '_sum_amount_for_period',
    'get_dashboard_summary_statistics',
]

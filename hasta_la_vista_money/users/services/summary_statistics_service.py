import json
from calendar import monthrange
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from dateutil.relativedelta import relativedelta
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.paginator import Page, Paginator
from django.db.models import Min, Q, QuerySet, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone
from django.utils.translation import gettext, gettext_noop
from typing_extensions import TypedDict

from core.protocols.services import AccountServiceProtocol

if TYPE_CHECKING:
    from config.containers import ApplicationContainer

from hasta_la_vista_money import constants
from hasta_la_vista_money.constants import (
    RECEIPT_OPERATION_PURCHASE,
    RECEIPT_OPERATION_RETURN,
)
from hasta_la_vista_money.core.ids import positive_int
from hasta_la_vista_money.core.timezones import local_date
from hasta_la_vista_money.finance_account.bank_constants import (
    BANK_RAIFFEISENBANK,
    BANK_SBERBANK,
)
from hasta_la_vista_money.finance_account.models import (
    Account,
    TransferMoneyLog,
)
from hasta_la_vista_money.finance_account.prepare import (
    collect_info_expense,
    collect_info_income,
    sort_expense_income,
)
from hasta_la_vista_money.finance_account.services.credit_debt import (
    card_debt_for_balance,
    split_withdrawal_total,
)
from hasta_la_vista_money.finance_account.services.types import (
    CreditCardGraceObligation,
)
from hasta_la_vista_money.notifications.obligation_messages import (
    credit_card_grace_level,
    credit_card_grace_message,
)
from hasta_la_vista_money.receipts.models import Receipt
from hasta_la_vista_money.receipts.services.receipt_creator import (
    receipt_balance_delta,
)
from hasta_la_vista_money.transactions.models import (
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import BankStatementRow, User
from hasta_la_vista_money.users.services.cache import (
    get_user_detailed_statistics_cache_key,
)
from hasta_la_vista_money.users.services.category_statistics_service import (
    _category_choices,
    _category_ids,
    _filter_transaction_queryset,
    _filtered_accounts,
    _filtered_receipts,
    _filtered_transactions,
    _match_income_expense_search,
    _receipt_amounts_by_bucket,
    _top_categories_with_comparison,
    _transfer_logs,
)
from hasta_la_vista_money.users.services.forecast import (
    CashflowForecastDict,
    build_cashflow_forecast,
    build_payment_calendar,
)
from hasta_la_vista_money.users.services.groups import readable_groups
from hasta_la_vista_money.users.services.monthly_statistics_service import (
    BudgetDataDict,
    MonthDataDict,
    PlanFactDeviationDict,
    PlanFactEngagementDict,
    PlanFactSummaryDict,
    StatisticsChoiceDict,
    StatisticsFilters,
    SuggestedPlanCategoryDict,
    _budgets_data,
    _date_to_aware,
    _member_choices,
    _month_ranges_for_filter,
    _period_choices,
    _plan_fact_engagement,
    _plan_fact_summary,
    _plan_fact_top_deviations,
    _resolve_statistics_members,
    _six_months_data,
    _suggested_plan_categories,
    _sum_amount_for_period,
)

# ---------------------------------------------------------------------------
# TypedDicts (credit-card and output types)
# ---------------------------------------------------------------------------


class ChartDataDict(TypedDict):
    """Chart data.

    Attributes:
        labels: List of chart labels.
        expense_data: List of expense values.
        income_data: List of income values.
    """

    labels: list[str]
    expense_data: list[float | None]
    income_data: list[float | None]
    expense_moving_average: list[float | None]
    forecast_balance: list[float | None]
    forecast_lower: list[float | None]
    forecast_upper: list[float | None]


class DeltaByCurrencyDict(TypedDict, total=False):
    """Balance change by currency.

    Attributes:
        delta: Balance change amount.
        percent: Balance change percentage.
    """

    delta: float
    percent: float | None


class SummaryCardDict(TypedDict):
    """Summary card shown above the dynamics block.

    Attributes:
        key: Card identifier ('expenses', 'income' or 'savings').
        label: Human-readable card title.
        value: Value for the current month of the statistics period.
        delta: Change vs. the previous month, or None if there is no
            previous month in the statistics period to compare against.
        delta_percent: Percentage change vs. the previous month, or None
            if it cannot be computed (no previous month or it is zero).
        positive_is_good: Whether a positive delta should be shown as
            favorable (green); expenses invert this (a rise is bad).
    """

    key: str
    label: str
    value: float
    delta: float | None
    delta_percent: float | None
    positive_is_good: bool


class CardMonthDict(TypedDict):
    """Credit card month data."""

    month: str
    purchase_start: datetime
    purchase_end: datetime
    grace_end: datetime
    debt_for_month: Decimal
    is_overdue: bool
    days_until_due: int
    payments_made: Decimal
    remaining_debt: Decimal
    is_paid: bool
    cash_debt: Decimal


class CardHistoryDict(TypedDict):
    """Credit card history by month."""

    month: str
    debt: Decimal
    final_debt: Decimal
    grace_end: str
    is_overdue: bool


class PaymentItemDict(TypedDict):
    """Payment item."""

    amount: Decimal
    date: date | datetime


class CashWithdrawalItemDict(TypedDict):
    """Cash withdrawn from a credit card in a month, outside grace."""

    month: str
    amount: Decimal


class PaymentScheduleItemDict(TypedDict):
    """Payment schedule item."""

    month: str
    sum_expense: Decimal
    payments_made: Decimal
    remaining_debt: Decimal
    payment_due: str
    is_overdue: bool
    days_until_due: int
    is_paid: bool
    grace_end_date: date


class _BalanceMovement(NamedTuple):
    moment: datetime
    delta: Decimal


class CardGraceSummaryDict(TypedDict):
    """Credit card grace period summary, as the bank app shows it."""

    nearest_due_date: date | None
    nearest_due_amount: Decimal
    current_period_end: date | None
    current_grace_end: date | None
    current_purchases: Decimal
    mandatory_payment: Decimal | None
    mandatory_payment_due: date | None
    mandatory_payment_unknown: bool


class CreditCardDataDict(TypedDict, total=False):
    """Credit card data."""

    name: str
    limit: Decimal | None
    debt_now: Decimal | None
    grace_summary: CardGraceSummaryDict
    history: list[CardHistoryDict]
    currency: str
    card_obj: Account
    card_obj_id: int
    limit_left: Decimal
    payment_schedule: list[PaymentScheduleItemDict]
    cash_withdrawals: list[CashWithdrawalItemDict]
    schedule_debt: Decimal
    schedule_mismatch: bool
    utilization_chart: dict[str, list[float] | list[str]]
    utilization_chart_id: str
    pending_transfers_count: int


class CreditCardSummaryDict(TypedDict):
    """Credit card risk summary."""

    overdue_count: int
    expiring_count: int
    at_risk_count: int
    total_remaining_debt: Decimal


class IncomeExpenseDict(TypedDict):
    """Income/expense data."""

    id: int
    date: date
    account__name_account: str
    category__name: str
    user__username: str
    amount: Decimal
    type: str


class UserDetailedStatisticsDict(TypedDict):
    """User detailed statistics."""

    months_data: list[MonthDataDict]
    summary_cards: list[SummaryCardDict]
    budgets_data: list[BudgetDataDict]
    plan_fact_summary: PlanFactSummaryDict
    plan_fact_top_deviations: list[PlanFactDeviationDict]
    plan_fact_engagement: PlanFactEngagementDict
    suggested_plan_categories: list[SuggestedPlanCategoryDict]
    top_expense_categories: list[dict[str, Any]]
    top_income_categories: list[dict[str, Any]]
    income_expense: list[IncomeExpenseDict]
    transfer_money_log: QuerySet[TransferMoneyLog]
    accounts: QuerySet[Account]
    balances_by_currency: dict[str, float]
    delta_by_currency: dict[str, DeltaByCurrencyDict]
    chart_combined: ChartDataDict
    user: User
    credit_cards_data: list[CreditCardDataDict]
    statistics_filter: StatisticsFilters
    statistics_period_choices: list[StatisticsChoiceDict]
    statistics_account_choices: QuerySet[Account]
    statistics_selected_account_count: int
    statistics_category_choices: list[StatisticsChoiceDict]
    statistics_selected_category_count: int
    statistics_member_choices: list[StatisticsChoiceDict]
    statistics_members: list[User]
    statistics_alerts: list[dict[str, Any]]
    receipt_page: Page[Receipt]
    income_expense_page: Page[Any]
    transfer_money_log_page: Page[TransferMoneyLog]
    credit_cards_summary: CreditCardSummaryDict
    payment_calendar: list[dict[str, Any]]
    chart_combined_json: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _paginate(queryset: Any, page_number: int) -> Page[Any]:
    return Paginator(queryset, constants.PAGINATE_BY_DEFAULT).get_page(
        page_number,
    )


def _dates_amounts(
    dataset: Iterable[dict[str, Any]],
) -> tuple[list[str], list[float]]:
    dates, amounts = [], []
    for item in dataset:
        dates.append(item['date'].strftime('%Y-%m-%d'))
        amounts.append(float(item['total_amount']))
    return dates, amounts


def _expense_moving_average_by_month(
    months_data: list[MonthDataDict],
) -> dict[str, float | None]:
    """3-month trailing moving average of expenses, keyed by 'YYYY-MM'.

    The first months of the statistics period (fewer than the window
    size) have no full trailing window and map to None.
    """
    window = constants.EXPENSE_MOVING_AVERAGE_WINDOW_MONTHS
    expenses = [float(m.get('expenses', 0.0) or 0.0) for m in months_data]

    result: dict[str, float | None] = {}
    for index, month in enumerate(months_data):
        month_key = str(month.get('month_start', ''))[:7]
        if index + 1 < window:
            result[month_key] = None
        else:
            window_values = expenses[index + 1 - window : index + 1]
            result[month_key] = sum(window_values) / window
    return result


def _build_chart(
    users: Iterable[User],
    stats_filter: StatisticsFilters,
    start: date,
    end: date,
    *,
    forecast: CashflowForecastDict | None = None,
    months_data: list[MonthDataDict] | None = None,
) -> ChartDataDict:
    exp_ds = (
        _filtered_transactions(
            TransactionType.EXPENSE,
            users,
            stats_filter,
            start=start,
            end=end,
        )
        .values('date')
        .annotate(total_amount=Sum('amount'))
        .order_by('date')
    )
    inc_ds = (
        _filtered_transactions(
            TransactionType.INCOME,
            users,
            stats_filter,
            start=start,
            end=end,
        )
        .values('date')
        .annotate(total_amount=Sum('amount'))
        .order_by('date')
    )

    exp_dates, exp_amts = _dates_amounts(exp_ds)
    inc_dates, inc_amts = _dates_amounts(inc_ds)
    exp_map = dict(zip(exp_dates, exp_amts, strict=False))
    inc_map = dict(zip(inc_dates, inc_amts, strict=False))

    receipt_expenses, receipt_income = _receipt_amounts_by_bucket(
        users,
        stats_filter,
        start,
        end,
        monthly=False,
    )
    for day, amount in receipt_expenses.items():
        key = day.isoformat()
        exp_map[key] = exp_map.get(key, constants.ZERO) + amount
    for day, amount in receipt_income.items():
        key = day.isoformat()
        inc_map[key] = inc_map.get(key, constants.ZERO) + amount

    all_dates = sorted(set(exp_map) | set(inc_map))
    if not all_dates:
        all_dates = []

    exp_series: list[float | None] = [
        exp_map.get(d, constants.ZERO) for d in all_dates
    ]
    inc_series: list[float | None] = [
        inc_map.get(d, constants.ZERO) for d in all_dates
    ]

    if len(all_dates) == constants.ONE:
        d = date.fromisoformat(all_dates[0])
        dt = datetime.combine(d, time.min)
        aware = timezone.make_aware(dt)
        prev = (aware - timedelta(days=constants.ONE)).date().isoformat()

        all_dates = [prev, *all_dates]
        exp_series = [constants.ZERO, *exp_series]
        inc_series = [constants.ZERO, *inc_series]

    moving_average_by_month = _expense_moving_average_by_month(
        months_data or [],
    )
    moving_average_series: list[float | None] = [
        moving_average_by_month.get(d[:7]) for d in all_dates
    ]

    forecast_labels = forecast['forecast_labels'] if forecast else []
    forecast_balance = forecast['forecast_balance'] if forecast else []
    forecast_lower = forecast['forecast_lower'] if forecast else []
    forecast_upper = forecast['forecast_upper'] if forecast else []
    labels = [*all_dates, *forecast_labels]
    padding = [None] * len(all_dates)
    forecast_padding = [None] * len(forecast_labels)

    return {
        'labels': labels,
        'expense_data': [*exp_series, *forecast_padding],
        'income_data': [*inc_series, *forecast_padding],
        'expense_moving_average': [*moving_average_series, *forecast_padding],
        'forecast_balance': [
            *padding,
            *forecast_balance,
        ],
        'forecast_lower': [
            *padding,
            *forecast_lower,
        ],
        'forecast_upper': [
            *padding,
            *forecast_upper,
        ],
    }


class _SummaryCardDefinition(NamedTuple):
    """A summary card's identity, independent of any month's values."""

    key: str
    label: str
    positive_is_good: bool


_SUMMARY_CARD_DEFINITIONS: tuple[_SummaryCardDefinition, ...] = (
    _SummaryCardDefinition(
        key='expenses',
        label=gettext_noop('Расходы за месяц'),
        positive_is_good=False,
    ),
    _SummaryCardDefinition(
        key='income',
        label=gettext_noop('Доходы за месяц'),
        positive_is_good=True,
    ),
    _SummaryCardDefinition(
        key='savings',
        label=gettext_noop('Сбережения за месяц'),
        positive_is_good=True,
    ),
)


def _month_field(month: MonthDataDict | None, key: str) -> float:
    """Read a numeric field off a month row by name.

    ``key`` is always one of the fixed strings in
    ``_SUMMARY_CARD_DEFINITIONS``, but a TypedDict can't be subscripted
    with a runtime string, hence the cast.
    """
    if month is None:
        return 0.0
    return float(cast('dict[str, float]', month).get(key, 0.0) or 0.0)


def _summary_card_delta(
    current_value: float,
    previous_value: float | None,
) -> tuple[float | None, float | None]:
    if previous_value is None:
        return None, None

    delta = current_value - previous_value
    percent = (
        delta / previous_value * constants.PERCENTAGE_MULTIPLIER
        if previous_value
        else None
    )
    return delta, percent


def _summary_cards(months_data: list[MonthDataDict]) -> list[SummaryCardDict]:
    """Expenses/income/savings cards for the current month of the period."""
    current = months_data[-1] if months_data else None
    previous = months_data[-2] if len(months_data) >= constants.TWO else None

    cards: list[SummaryCardDict] = []
    for definition in _SUMMARY_CARD_DEFINITIONS:
        current_value = _month_field(current, definition.key)
        previous_value = (
            _month_field(previous, definition.key)
            if previous is not None
            else None
        )
        delta, percent = _summary_card_delta(current_value, previous_value)
        cards.append(
            {
                'key': definition.key,
                'label': gettext(definition.label),
                'value': current_value,
                'delta': delta,
                'delta_percent': percent,
                'positive_is_good': definition.positive_is_good,
            },
        )
    return cards


def _balances_and_delta(
    accounts: QuerySet[Account],
    today: date,
) -> tuple[dict[str, float], dict[str, DeltaByCurrencyDict]]:
    balances_now: dict[str, float] = defaultdict(float)
    for acc in accounts:
        balances_now[acc.currency] += float(acc.balance)

    prev_day = today - timedelta(days=1)
    balances_prev: dict[str, float] = defaultdict(float)
    for acc in accounts:
        if acc.created_at and acc.created_at.date() <= prev_day:
            balances_prev[acc.currency] += float(acc.balance)

    delta = {}
    for cur in balances_now:
        now_val = balances_now.get(cur, 0.0)
        prev_val = balances_prev.get(cur, 0.0)
        diff = now_val - prev_val
        pct = (
            (diff / prev_val * constants.PERCENTAGE_MULTIPLIER)
            if prev_val
            else None
        )
        delta[cur] = {'delta': diff, 'percent': pct}

    return dict(balances_now), delta  # type: ignore[return-value]


def _grace_alert_payload(
    *,
    card_name: str,
    currency: str,
    amount: Decimal,
    due_date: date,
    today: date,
    grace_remind_days: int,
) -> dict[str, Any] | None:
    days_left = (due_date - today).days
    overdue = days_left < constants.ZERO
    days_until_due = max(days_left, constants.ZERO)
    severity = credit_card_grace_level(
        days_until_due,
        overdue,
        grace_remind_days,
    )
    if severity is None:
        return None
    return {
        'type': severity,
        'title': gettext('Кредитная карта'),
        'message': credit_card_grace_message(
            card_name,
            days_until_due=days_until_due,
            overdue=overdue,
            amount=amount,
            currency=currency,
        ),
    }


def _statistics_alerts(
    users: Iterable[User],
    stats_filter: StatisticsFilters,
    budgets: list[BudgetDataDict],
    credit_cards: list[CreditCardDataDict],
    today: date,
    *,
    grace_obligations: Sequence[CreditCardGraceObligation] | None = None,
    grace_remind_days: int = constants.CREDIT_CARD_GRACE_REMIND_DAYS,
) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    alerts.extend(
        [
            {
                'type': 'danger' if budget['over_limit'] else 'warning',
                'title': gettext('Бюджет'),
                'message': '{}: {:.1f}%'.format(
                    budget['category_name'],
                    budget['usage_percent'],
                ),
            }
            for budget in budgets
            if budget['over_limit'] or budget['near_limit']
        ],
    )

    if grace_obligations is not None:
        for obligation in grace_obligations:
            payload = _grace_alert_payload(
                card_name=obligation.card_name,
                currency=obligation.currency,
                amount=obligation.amount,
                due_date=obligation.due_date,
                today=obligation.evaluation_date or today,
                grace_remind_days=grace_remind_days,
            )
            if payload is not None:
                alerts.append(payload)
    else:
        for card in credit_cards:
            for payment in card.get('payment_schedule', []):
                if payment['remaining_debt'] <= 0:
                    continue
                overdue = bool(payment['is_overdue'])
                days_until_due = int(payment['days_until_due'])
                severity = credit_card_grace_level(
                    days_until_due,
                    overdue,
                    grace_remind_days,
                )
                if severity is None:
                    continue
                alerts.append(
                    {
                        'type': severity,
                        'title': gettext('Кредитная карта'),
                        'message': credit_card_grace_message(
                            str(card['name']),
                            days_until_due=days_until_due,
                            overdue=overdue,
                            amount=Decimal(str(payment['remaining_debt'])),
                            currency=str(card.get('currency', '')),
                        ),
                    },
                )

    month_start = today.replace(day=1)
    income = _sum_amount_for_period(
        TransactionType.INCOME,
        users,
        month_start,
        today,
        stats_filter,
    )
    expenses = _sum_amount_for_period(
        TransactionType.EXPENSE,
        users,
        month_start,
        today,
        stats_filter,
    )
    if expenses > income:
        alerts.append(
            {
                'type': 'danger',
                'title': gettext('Расходы выше доходов'),
                'message': gettext('Превышение за месяц: %(amount).2f ₽')
                % {'amount': expenses - income},
            },
        )
    return alerts[: constants.TEN]


# ---------------------------------------------------------------------------
# Credit-card helpers
# ---------------------------------------------------------------------------


def _calculate_grace_period_end(
    card: Account,
    purchase_start_date: date,
    purchase_end: datetime,
    raiffeisen_schedule: Mapping[str, Any] | None = None,
) -> datetime:
    """Calculate grace period end date.

    Args:
        card: Account (credit card) instance.
        purchase_start_date: Purchase period start date.
        purchase_end: Purchase period end datetime.
        raiffeisen_schedule: Payment schedule of the card for the month,
            already calculated for Raiffeisenbank cards.

    Returns:
        Grace period end datetime.
    """
    bank = getattr(card.bank, 'code', None)
    if bank == 'SBERBANK':
        grace_end_date = purchase_start_date + relativedelta(
            months=constants.GRACE_PERIOD_MONTHS_SBERBANK,
        )
        last_grace_day = monthrange(
            grace_end_date.year,
            grace_end_date.month,
        )[1]
        return timezone.make_aware(
            datetime.combine(
                grace_end_date.replace(day=last_grace_day),
                time.max,
            ),
        )
    if bank == BANK_RAIFFEISENBANK:
        if raiffeisen_schedule and 'grace_end_date' in raiffeisen_schedule:
            return cast('datetime', raiffeisen_schedule['grace_end_date'])
        return purchase_end
    return purchase_end


def _build_expenses_receipts_dicts(
    expenses_by_month: Any,
    receipts_by_month: Any,
) -> tuple[dict[date, Decimal], dict[date, dict[int, Decimal]]]:
    """Build expenses and receipts dictionaries by month."""
    expenses_dict: dict[date, Decimal] = {}
    for item in expenses_by_month:
        month_date = item['month'].date().replace(day=1)
        expenses_dict[month_date] = Decimal(str(item['total'] or 0))

    receipts_dict: dict[date, dict[int, Decimal]] = defaultdict(
        lambda: defaultdict(lambda: Decimal(0)),
    )
    for item in receipts_by_month:
        month_date = item['month'].date().replace(day=1)
        operation_type = item['operation_type']
        receipts_dict[month_date][operation_type] = Decimal(
            str(item['total'] or 0),
        )
    return expenses_dict, receipts_dict


def _build_single_card_month(
    month_date: date,
    expenses_dict: dict[date, Decimal],
    receipts_dict: dict[date, dict[int, Decimal]],
    card: Account,
    account_service: AccountServiceProtocol,
    *,
    now: datetime,
) -> tuple[CardMonthDict, Decimal]:
    """Build data for single card month.

    Args:
        month_date: Month date to build data for.
        expenses_dict: Dictionary mapping month date to expense amount.
        receipts_dict: Dictionary mapping month date to receipts by
            operation type.
        card: Account (credit card) instance.
        account_service: Account service for payment schedule calculations.
        now: Current datetime.

    Returns:
        Tuple of (month_data, final_debt) where month_data contains
        card statistics for the month and final_debt is the calculated debt.
    """
    purchase_start_date = month_date.replace(day=1)
    last_day = monthrange(
        purchase_start_date.year,
        purchase_start_date.month,
    )[1]
    purchase_start = timezone.make_aware(
        datetime.combine(purchase_start_date, time.min),
    )
    purchase_end = timezone.make_aware(
        datetime.combine(
            purchase_start_date.replace(day=last_day),
            time.max,
        ),
    )

    exp_sum = expenses_dict.get(purchase_start_date, Decimal(0))
    rcpt_expense = receipts_dict[purchase_start_date].get(
        RECEIPT_OPERATION_PURCHASE,
        Decimal(0),
    )
    rcpt_return = receipts_dict[purchase_start_date].get(
        RECEIPT_OPERATION_RETURN,
        Decimal(0),
    )

    debt = exp_sum + rcpt_expense - rcpt_return
    is_raiffeisen = getattr(card.bank, 'code', None) == BANK_RAIFFEISENBANK
    schedule = (
        account_service.calculate_raiffeisenbank_payment_schedule(
            card,
            purchase_start,
        )
        if is_raiffeisen
        else None
    )
    grace_end = _calculate_grace_period_end(
        card,
        purchase_start_date,
        purchase_end,
        schedule,
    )

    days_left = (
        (grace_end.date() - now.date()).days
        if now <= grace_end
        else constants.ZERO
    )
    overdue = now > grace_end and debt > constants.ZERO

    month_data: CardMonthDict = {
        'month': purchase_start_date.strftime('%m.%Y'),
        'purchase_start': purchase_start,
        'purchase_end': purchase_end,
        'grace_end': grace_end,
        'debt_for_month': debt,
        'is_overdue': overdue,
        'days_until_due': days_left,
        'payments_made': Decimal(0),
        'remaining_debt': Decimal(0),
        'is_paid': False,
        'cash_debt': Decimal(0),
    }

    final_debt = debt
    if schedule and debt > constants.ZERO and 'final_debt' in schedule:
        final_debt = Decimal(schedule['final_debt'])

    return month_data, final_debt


def _card_months_block(
    card: Account,
    today: date,
    stats_filter: StatisticsFilters,
    account_service: AccountServiceProtocol,
    now: datetime | None = None,
) -> tuple[list[CardMonthDict], list[CardHistoryDict]]:
    """Build months data block for card."""
    current = now or timezone.now()
    month_ranges = _month_ranges_for_filter(today, stats_filter)
    if not month_ranges:
        return [], []
    period_start = month_ranges[0][1]
    period_end = month_ranges[-1][2]

    expenses_by_month = (
        _filter_transaction_queryset(
            Transaction.objects.without_adjustments().filter(
                user=card.user,
                account=card,
                type=TransactionType.EXPENSE,
            ),
            stats_filter=stats_filter,
            type_value=TransactionType.EXPENSE,
            start=period_start,
            end=period_end,
        )
        .annotate(month=TruncMonth('date'))
        .values('month')
        .annotate(total=Sum('amount'))
    )

    receipts_by_month = (
        _filtered_receipts(
            [card.user],
            stats_filter,
            period_start,
            period_end,
            account=card,
        )
        .annotate(month=TruncMonth('receipt_date'))
        .values('month', 'operation_type')
        .annotate(total=Sum('total_sum'))
    )

    expenses_dict, receipts_dict = _build_expenses_receipts_dicts(
        expenses_by_month,
        receipts_by_month,
    )

    withdrawals_by_month = (
        TransferMoneyLog.objects.by_date_range(period_start, period_end)
        .filter(from_account=card)
        .annotate(month=TruncMonth('exchange_date'))
        .values('month')
        .annotate(total=Sum('amount'))
    )
    cash_by_month: dict[date, Decimal] = {}
    for item in withdrawals_by_month:
        month_date = item['month'].date().replace(day=1)
        grace_part, cash_part = split_withdrawal_total(
            card.bank.code,
            Decimal(str(item['total'] or 0)),
        )
        # The grace part of withdrawals counts as month debt like purchases.
        expenses_dict[month_date] = (
            expenses_dict.get(month_date, Decimal(0)) + grace_part
        )
        cash_by_month[month_date] = cash_part

    months: list[CardMonthDict] = []
    history: list[CardHistoryDict] = []

    for month_date, _range_start, _range_end in month_ranges:
        month_data, final_debt = _build_single_card_month(
            month_date,
            expenses_dict,
            receipts_dict,
            card,
            account_service,
            now=current,
        )
        month_data['cash_debt'] = cash_by_month.get(month_date, Decimal(0))
        months.append(month_data)

        history.append(
            {
                'month': str(month_data['month']),
                'debt': month_data['debt_for_month'],
                'final_debt': final_debt,
                'grace_end': month_data['grace_end'].strftime('%d.%m.%Y'),
                'is_overdue': month_data['is_overdue'],
            },
        )

    return months, history


def _earliest_card_movement(card: Account) -> date | None:
    """Earliest date of any movement on a credit card account.

    Args:
        card: Credit card account.

    Returns:
        Local date of the earliest transaction, receipt or transfer, or
        None when the card has no movements.
    """
    transaction_date = Transaction.objects.filter(account=card).aggregate(
        earliest=Min('date'),
    )['earliest']
    receipt_date = Receipt.objects.filter(account=card).aggregate(
        earliest=Min('receipt_date'),
    )['earliest']
    transfer_date = TransferMoneyLog.objects.filter(
        Q(to_account=card) | Q(from_account=card),
    ).aggregate(earliest=Min('exchange_date'))['earliest']
    moments: list[datetime] = [
        moment
        for moment in (transaction_date, receipt_date, transfer_date)
        if isinstance(moment, datetime)
    ]
    if not moments:
        return None
    return timezone.localtime(min(moments)).date()


def _card_grace_months(
    card: Account,
    today: date,
    account_service: AccountServiceProtocol,
    now: datetime | None = None,
) -> tuple[list[CardMonthDict], date]:
    """Months for the grace block, ignoring the statistics filters.

    The block mirrors the bank, so it must see every card movement:
    debt predating the selected period or filed under a filtered-out
    category still counts.

    Args:
        card: Credit card account.
        today: Current date.
        account_service: Account service for grace and debt calculations.

    Returns:
        Tuple of (months, period_start) covering all card movements up to
        today.
    """
    month_start = today.replace(day=1)
    earliest = _earliest_card_movement(card)
    if earliest is None or earliest > month_start:
        earliest = month_start
    grace_filter = StatisticsFilters(
        period='range',
        date_from=earliest,
        date_to=today,
    )
    months, _ = _card_months_block(
        card,
        today,
        grace_filter,
        account_service=account_service,
        now=now,
    )
    return months, earliest


def _collect_card_payments(
    card: Account,
    period_start: date,
    period_end: date,
) -> list[PaymentItemDict]:
    """Collect all credit-card repayments in the period.

    Includes both TransferMoneyLog entries (canonical repayments) and
    income transactions, since users sometimes record repayments as
    income rather than inter-account transfers.
    """
    transfers = list(
        TransferMoneyLog.objects.filter(
            user=card.user,
            to_account=card,
            exchange_date__date__gte=period_start,
            exchange_date__date__lte=period_end,
        ).values('amount', 'exchange_date'),
    )
    income_txns = list(
        Transaction.objects.filter(
            user=card.user,
            account=card,
            type=TransactionType.INCOME,
            date__date__gte=period_start,
            date__date__lte=period_end,
        ).values('amount', 'date'),
    )
    payments: list[PaymentItemDict] = [
        {'amount': Decimal(str(item['amount'])), 'date': item['exchange_date']}
        for item in transfers
    ]
    payments.extend(
        {'amount': Decimal(str(item['amount'])), 'date': item['date']}
        for item in income_txns
    )
    return payments


def _pre_period_debt_for_card(
    card: Account,
    payments: list[PaymentItemDict],
    months: list[CardMonthDict],
) -> Decimal:
    """Compute the credit-card debt that existed before the tracked period.

    Uses the current account balance as an anchor:
        debt_at_period_start =
            (limit - balance) + period_income - period_expenses

    Payments are applied to this old debt first; only the surplus is
    available to reduce current-period month balances.
    """
    if Decimal(card.limit_credit or 0) <= constants.ZERO:
        return Decimal(0)
    total_income = sum((p['amount'] for p in payments), Decimal(0))
    total_expenses = sum((m['debt_for_month'] for m in months), Decimal(0))
    return max(
        card_debt_for_balance(card, Decimal(card.balance))
        + total_income
        - total_expenses,
        Decimal(0),
    )


def _apply_payments_to_months(
    months: list[CardMonthDict],
    payments: list[PaymentItemDict],
    pre_period_debt: Decimal = Decimal(0),
) -> None:
    total_payments = sum(
        (Decimal(str(payment['amount'])) for payment in payments),
        Decimal(0),
    )
    pool = max(total_payments - pre_period_debt, Decimal(0))
    for m in sorted(months, key=lambda item: item['grace_end']):
        debt = Decimal(str(m['debt_for_month']))
        if debt <= constants.ZERO:
            m['payments_made'] = Decimal(0)
            m['remaining_debt'] = Decimal(0)
            m['is_paid'] = True
            continue
        paid = min(pool, debt)
        pool -= paid
        m['payments_made'] = paid
        m['remaining_debt'] = debt - paid
        m['is_paid'] = m['remaining_debt'] <= constants.ZERO


def _apply_card_payments_for_period(
    card: Account,
    months: list[CardMonthDict],
    period_start: date,
    period_end: date,
) -> None:
    """Apply the repayments of a period to the card's month balances."""
    payments = _collect_card_payments(card, period_start, period_end)
    pre_period_debt = _pre_period_debt_for_card(card, payments, months)
    _apply_payments_to_months(months, payments, pre_period_debt)


def _build_payment_schedule(
    months: list[CardMonthDict],
    history: list[CardHistoryDict],
    card: Account,
) -> list[PaymentScheduleItemDict]:
    schedule: list[PaymentScheduleItemDict] = []
    for m in months:
        if m['debt_for_month'] <= constants.ZERO:
            continue
        due = m['grace_end'].strftime('%d.%m.%Y')
        if getattr(card.bank, 'code', None) == BANK_RAIFFEISENBANK:
            for h in history:
                if h['month'] == m['month']:
                    due = h['grace_end']
                    break
        schedule.append(
            {
                'month': m['month'],
                'sum_expense': m['debt_for_month'],
                'payments_made': m['payments_made'],
                'remaining_debt': m['remaining_debt'],
                'payment_due': due,
                'is_overdue': m['is_overdue'],
                'days_until_due': m['days_until_due'],
                'is_paid': m['is_paid'],
                'grace_end_date': local_date(card.user, m['grace_end']),
            },
        )
    return schedule


def _credit_card_utilization_chart(
    card: Account,
    months: list[CardMonthDict],
    movements: list[_BalanceMovement],
) -> dict[str, list[float] | list[str]]:
    """Утилизация лимита: задолженность на конец месяца к лимиту, в %."""
    limit = Decimal(card.limit_credit or 0)
    labels: list[str] = []
    values: list[float] = []
    for month in months[-constants.MONTHS_IN_YEAR :]:
        labels.append(month['month'])
        if limit <= constants.ZERO:
            values.append(constants.ZERO)
            continue
        debt = _card_debt_at(card, month['purchase_end'], movements)
        values.append(
            float(
                (debt / limit * constants.PERCENTAGE_MULTIPLIER).quantize(
                    constants.MIN_MONEY_AMOUNT,
                    rounding=ROUND_HALF_UP,
                ),
            ),
        )
    return {'labels': labels, 'values': values}


def _card_limit_left(card: Account) -> Decimal:
    """Остаток лимита: остаток счёта в пределах от нуля до лимита."""
    limit = Decimal(card.limit_credit or 0)
    return min(max(Decimal(card.balance), Decimal(0)), limit)


def _card_balance_movements_after(
    card: Account,
    since: datetime,
) -> list[_BalanceMovement]:
    """Все изменения остатка кредитного счёта после ``since``."""
    movements = [
        _BalanceMovement(
            row['date'],
            -row['amount']
            if row['type'] == TransactionType.EXPENSE
            else row['amount'],
        )
        for row in Transaction.objects.filter(
            account=card,
            date__gt=since,
        ).values('type', 'amount', 'date')
    ]
    movements.extend(
        _BalanceMovement(
            row['receipt_date'],
            receipt_balance_delta(row['operation_type'], row['total_sum']),
        )
        for row in Receipt.objects.filter(
            account=card,
            receipt_date__gt=since,
        ).values('operation_type', 'total_sum', 'receipt_date')
    )
    transfers = TransferMoneyLog.objects.filter(exchange_date__gt=since)
    movements.extend(
        _BalanceMovement(row['exchange_date'], row['amount'])
        for row in transfers.filter(to_account=card).values(
            'amount',
            'exchange_date',
        )
    )
    movements.extend(
        _BalanceMovement(row['exchange_date'], -row['amount'])
        for row in transfers.filter(from_account=card).values(
            'amount',
            'exchange_date',
        )
    )
    return movements


def _previous_month_end(today: date) -> datetime:
    return timezone.make_aware(
        datetime.combine(today.replace(day=1) - timedelta(days=1), time.max),
    )


def _card_debt_at(
    card: Account,
    moment: datetime,
    movements: list[_BalanceMovement],
) -> Decimal:
    """Задолженность по кредитной карте на момент ``moment``.

    Остаток счёта на момент восстанавливается от текущего остатка
    откатом всех движений, проведённых позже.
    """
    later = sum(
        (m.delta for m in movements if m.moment > moment),
        Decimal(0),
    )
    return card_debt_for_balance(card, Decimal(card.balance) - later)


def _card_grace_summary(
    card: Account,
    months: list[CardMonthDict],
    debt_now: Decimal,
    movements: list[_BalanceMovement],
    today: date,
) -> CardGraceSummaryDict:
    """Блок беспроцентного периода в том виде, как его показывает банк."""
    bank = getattr(card.bank, 'code', None)
    unpaid = [m for m in months if m['remaining_debt'] > constants.ZERO]
    nearest = min(unpaid, key=lambda m: m['grace_end'], default=None)
    summary: CardGraceSummaryDict = {
        'nearest_due_date': None,
        'nearest_due_amount': Decimal(0),
        'current_period_end': None,
        'current_grace_end': None,
        'current_purchases': Decimal(0),
        'mandatory_payment': None,
        'mandatory_payment_due': None,
        'mandatory_payment_unknown': False,
    }
    if nearest is not None:
        summary['nearest_due_date'] = timezone.localtime(
            nearest['grace_end'],
        ).date()
        summary['nearest_due_amount'] = (
            debt_now
            if bank == BANK_RAIFFEISENBANK
            else nearest['remaining_debt']
        )
    if bank != BANK_SBERBANK:
        return summary

    current_month = today.strftime('%m.%Y')
    current = next((m for m in months if m['month'] == current_month), None)
    if current is not None:
        summary['current_period_end'] = timezone.localtime(
            current['purchase_end'],
        ).date()
        summary['current_grace_end'] = timezone.localtime(
            current['grace_end'],
        ).date()
        summary['current_purchases'] = max(
            current['debt_for_month'],
            Decimal(0),
        )

    if any(m['is_overdue'] for m in unpaid):
        summary['mandatory_payment_unknown'] = True
        return summary
    month_start = today.replace(day=1)
    statement_moment = _previous_month_end(today)
    statement_debt = _card_debt_at(card, statement_moment, movements)
    # Пополнения карты после выписки засчитываются в обязательный платёж.
    repaid = sum(
        (
            m.delta
            for m in movements
            if m.moment > statement_moment and m.delta > constants.ZERO
        ),
        Decimal(0),
    )
    mandatory_payment = min(
        (
            statement_debt * Decimal(str(constants.MIN_PAYMENT_PERCENTAGE))
        ).quantize(constants.MIN_MONEY_AMOUNT, rounding=ROUND_HALF_UP)
        - repaid,
        debt_now,
    )
    if mandatory_payment > constants.ZERO:
        summary['mandatory_payment'] = mandatory_payment
        summary['mandatory_payment_due'] = month_start.replace(
            day=monthrange(today.year, today.month)[1],
        )
    return summary


def _credit_cards_summary(
    credit_cards: list[CreditCardDataDict],
) -> CreditCardSummaryDict:
    overdue_count = 0
    expiring_count = 0
    total_remaining_debt = Decimal(0)
    for card in credit_cards:
        total_remaining_debt += card.get('debt_now') or Decimal(0)
        for payment in card.get('payment_schedule', []):
            if payment['remaining_debt'] <= constants.ZERO:
                continue
            if payment['is_overdue']:
                overdue_count += constants.ONE
            elif (
                constants.ZERO
                < payment['days_until_due']
                <= constants.NUMBER_SEVENTH_MONTH_YEAR
            ):
                expiring_count += constants.ONE
    return {
        'overdue_count': overdue_count,
        'expiring_count': expiring_count,
        'at_risk_count': overdue_count + expiring_count,
        'total_remaining_debt': total_remaining_debt,
    }


def _payment_schedule_remaining_debt(
    schedule: list[PaymentScheduleItemDict],
) -> Decimal:
    return sum(
        (Decimal(str(payment['remaining_debt'])) for payment in schedule),
        Decimal(str(constants.ZERO)),
    )


def _credit_cards_block(
    accounts: QuerySet[Account],
    stats_filter: StatisticsFilters,
    account_service: AccountServiceProtocol,
    today: date | None = None,
) -> list[CreditCardDataDict]:
    out: list[CreditCardDataDict] = []
    if today is None:
        evaluation_today = timezone.now().date()
        now = timezone.now()
    else:
        evaluation_today = today
        now = timezone.make_aware(
            datetime.combine(evaluation_today, time.max),
        )
    period_start, period_end = stats_filter.date_range(evaluation_today)

    credit_cards = accounts.filter(
        type_account__in=constants.CREDIT_ACCOUNT_TYPES,
    )

    # The schedule sums to the card debt only when it spans every month up
    # to today and is not narrowed down to some categories.
    schedule_covers_debt = (
        period_end >= evaluation_today and not stats_filter.category_keys
    )

    for card in credit_cards:
        debt_now = card_debt_for_balance(card, Decimal(card.balance))
        months, history = _card_months_block(
            card,
            evaluation_today,
            stats_filter,
            account_service=account_service,
            now=now,
        )

        _apply_card_payments_for_period(
            card,
            months,
            period_start,
            period_end,
        )
        schedule = _build_payment_schedule(months, history, card)

        grace_months, grace_start = _card_grace_months(
            card,
            evaluation_today,
            account_service,
            now=now,
        )
        _apply_card_payments_for_period(
            card,
            grace_months,
            grace_start,
            evaluation_today,
        )
        movements_since = min(
            [m['purchase_end'] for m in grace_months]
            + [_previous_month_end(evaluation_today)],
        )
        movements = _card_balance_movements_after(card, movements_since)
        grace_summary = _card_grace_summary(
            card,
            grace_months,
            debt_now,
            movements,
            evaluation_today,
        )

        limit_left = _card_limit_left(card)
        schedule_debt = _payment_schedule_remaining_debt(schedule)

        out.append(
            {
                'name': card.name_account,
                'limit': card.limit_credit,
                'debt_now': debt_now,
                'grace_summary': grace_summary,
                'history': history,
                'currency': card.currency,
                'card_obj': card,
                'limit_left': limit_left,
                'payment_schedule': schedule,
                'cash_withdrawals': [
                    {'month': m['month'], 'amount': m['cash_debt']}
                    for m in months
                    if m['cash_debt'] > constants.ZERO
                ],
                'schedule_debt': schedule_debt,
                'schedule_mismatch': (
                    schedule_covers_debt
                    and Decimal(card.limit_credit or 0) > constants.ZERO
                    and abs(schedule_debt - debt_now)
                    > constants.MIN_MONEY_AMOUNT
                ),
                'utilization_chart': _credit_card_utilization_chart(
                    card,
                    months,
                    movements,
                ),
                'utilization_chart_id': f'credit-utilization-{card.pk}',
                'pending_transfers_count': BankStatementRow.objects.filter(
                    upload__account=card,
                    decision=BankStatementRow.Decision.NEEDS_TRANSFER,
                ).count(),
            },
        )
    return out


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def get_user_detailed_statistics(
    user: User,
    container: 'ApplicationContainer',
    stats_filter: StatisticsFilters,
    request: Any | None = None,
    members: list[User] | None = None,
) -> UserDetailedStatisticsDict:
    """Получение детальной статистики пользователя с кешированием.

    Args:
        user: Пользователь для которого собирается статистика
        container: DI контейнер приложения
        stats_filter: Параметры фильтрации
        request: HTTP запрос (опционально)
        members: Список пользователей (опционально)

    Returns:
        Словарь с детальной статистикой пользователя
    """
    today = local_date(user)
    period_start, period_end = stats_filter.date_range(today)
    users = members or _resolve_statistics_members(user, stats_filter)
    group = _resolve_statistics_group(user, stats_filter)
    scope_days = ''
    if {member.pk for member in users} != {user.pk}:
        scope_days = ','.join(
            f'{member.pk}:{local_date(member).isoformat()}'
            for member in sorted(users, key=lambda item: item.pk)
        )

    cache_key = get_user_detailed_statistics_cache_key(
        user.pk,
        stats_filter.cache_suffix,
        local_day=today,
        scope_days=scope_days,
    )
    aggregates = cache.get(cache_key)
    if aggregates is None:
        aggregates = _build_statistics_aggregates(
            user,
            container,
            stats_filter,
            users,
            today,
            group=group,
        )
        cache.set(cache_key, aggregates, constants.STATISTICS_CACHE_TIMEOUT)

    return _with_statistics_tables(
        aggregates,
        user=user,
        users=users,
        stats_filter=stats_filter,
        request=request,
        container=container,
        period_start=period_start,
        period_end=period_end,
    )


def _resolve_statistics_group(
    user: User,
    stats_filter: StatisticsFilters,
) -> Group | None:
    group_pk = positive_int(stats_filter.group_id or '')
    if group_pk is None:
        return None
    return readable_groups(user).filter(pk=group_pk).first()


def _build_statistics_aggregates(
    user: User,
    container: 'ApplicationContainer',
    stats_filter: StatisticsFilters,
    users: list[User],
    today: date,
    *,
    group: Group | None = None,
) -> dict[str, Any]:
    """Тяжёлые агрегаты для кеша: только примитивы, без таблиц."""
    period_start, period_end = stats_filter.date_range(today)

    months_data = _six_months_data(
        users,
        today,
        stats_filter,
    )
    currency = stats_filter.currency
    family_scope = (
        stats_filter.member
        in {
            constants.FAMILY_SCOPE,
            f'{constants.GROUP_SCOPE_PREFIX}{constants.FAMILY_SCOPE}',
        }
        or stats_filter.group_id == constants.FAMILY_SCOPE
    )
    budgets_data = _budgets_data(
        users,
        period_start,
        period_end,
        currency=currency,
        group=group,
        family_scope=family_scope,
    )
    plan_fact_summary = _plan_fact_summary(
        users,
        period_start,
        period_end,
        currency=currency,
    )
    plan_fact_top_deviations = _plan_fact_top_deviations(
        users,
        period_start,
        period_end,
        currency=currency,
    )
    plan_fact_engagement = _plan_fact_engagement(
        users,
        period_start,
        period_end,
        currency=currency,
    )
    suggested_plan_categories = _suggested_plan_categories(
        users,
        today,
        period_start,
        period_end,
        currency=currency,
    )
    top_expense_categories = _top_categories_with_comparison(
        TransactionType.EXPENSE,
        users,
        stats_filter,
        period_start,
        period_end,
    )
    top_income_categories = _top_categories_with_comparison(
        TransactionType.INCOME,
        users,
        stats_filter,
        period_start,
        period_end,
    )

    start_dt = _date_to_aware(period_start)
    end_dt = _date_to_aware(period_end, end_of_day=True)

    income_category_ids = _category_ids(
        stats_filter.category_keys,
        'income-',
    )
    expense_category_ids = _category_ids(
        stats_filter.category_keys,
        'expense-',
    )
    incomes = (
        collect_info_income(
            user,
            users=users,
            start=start_dt,
            end=end_dt,
            account_ids=stats_filter.account_ids,
            currency=stats_filter.currency,
            category_ids=income_category_ids,
        )
        if not stats_filter.category_keys or income_category_ids
        else []
    )
    for it in incomes:
        it['type'] = 'income'  # type: ignore[typeddict-unknown-key]

    expenses = (
        collect_info_expense(
            user,
            users=users,
            start=start_dt,
            end=end_dt,
            account_ids=stats_filter.account_ids,
            currency=stats_filter.currency,
            category_ids=expense_category_ids,
        )
        if not stats_filter.category_keys or expense_category_ids
        else []
    )
    for it in expenses:
        it['type'] = 'expense'  # type: ignore[typeddict-unknown-key]

    income_expense = sort_expense_income(expenses, incomes)

    account_choices = _account_choices(users)
    accounts = _filtered_accounts(account_choices, stats_filter)
    balances_by_currency, delta_by_currency = _balances_and_delta(
        accounts,
        today,
    )

    account_service = container.core.account_service()
    credit_cards_data = _credit_cards_block(
        accounts,
        stats_filter=stats_filter,
        account_service=account_service,
        today=today,
    )
    grace_obligations = (
        account_service.get_credit_card_grace_obligations_for_accounts(
            accounts,
        )
    )
    preference = container.notifications.preference_repository().get_existing(
        user,
    )
    grace_remind_days = (
        preference.grace_remind_days
        if preference is not None
        else constants.CREDIT_CARD_GRACE_REMIND_DAYS
    )
    cashflow_forecast = build_cashflow_forecast(
        users=users,
        accounts=accounts,
        today=today,
        currency=currency,
    )
    chart_combined = _build_chart(
        users,
        stats_filter,
        period_start,
        period_end,
        forecast=cashflow_forecast,
        months_data=months_data,
    )
    credit_cards_summary = _credit_cards_summary(credit_cards_data)
    statistics_alerts = _statistics_alerts(
        users,
        stats_filter,
        budgets_data,
        credit_cards_data,
        today,
        grace_obligations=grace_obligations,
        grace_remind_days=grace_remind_days,
    )
    return {
        'months_data': months_data,
        'summary_cards': _summary_cards(months_data),
        'budgets_data': budgets_data,
        'plan_fact_summary': plan_fact_summary,
        'plan_fact_top_deviations': plan_fact_top_deviations,
        'plan_fact_engagement': plan_fact_engagement,
        'suggested_plan_categories': suggested_plan_categories,
        'top_expense_categories': top_expense_categories,
        'top_income_categories': top_income_categories,
        'income_expense': income_expense,
        'balances_by_currency': dict(balances_by_currency),
        'delta_by_currency': delta_by_currency,
        'chart_combined': chart_combined,
        'chart_combined_json': json.dumps(chart_combined),
        'credit_cards_data': [
            _detach_card_object(card) for card in credit_cards_data
        ],
        'credit_cards_summary': credit_cards_summary,
        'statistics_period_choices': _period_choices(),
        'statistics_category_choices': _category_choices(users),
        'statistics_alerts': statistics_alerts,
    }


def _account_choices(users: list[User]) -> QuerySet[Account]:
    return Account.objects.filter(user__in=users).select_related('user')


def _detach_card_object(card: CreditCardDataDict) -> CreditCardDataDict:
    """Заменяет модель счёта на её pk, чтобы в кеше остались примитивы."""
    detached = cast('CreditCardDataDict', dict(card))
    card_obj = detached.pop('card_obj', None)
    if card_obj is not None:
        detached['card_obj_id'] = card_obj.pk
    return detached


def _attach_card_objects(
    cards: list[CreditCardDataDict],
    accounts: QuerySet[Account],
) -> list[CreditCardDataDict]:
    card_ids = [card['card_obj_id'] for card in cards if 'card_obj_id' in card]
    if not card_ids:
        return cards
    accounts_by_pk = accounts.in_bulk(card_ids)
    attached: list[CreditCardDataDict] = []
    for card in cards:
        restored = cast('CreditCardDataDict', dict(card))
        card_obj = accounts_by_pk.get(restored.get('card_obj_id', 0))
        if card_obj is not None:
            restored['card_obj'] = card_obj
        attached.append(restored)
    return attached


def _with_statistics_tables(
    aggregates: dict[str, Any],
    *,
    user: User,
    users: list[User],
    stats_filter: StatisticsFilters,
    request: Any | None,
    container: 'ApplicationContainer',
    period_start: date,
    period_end: date,
) -> UserDetailedStatisticsDict:
    """Достраивает после чтения кеша таблицы и объекты контекста шаблона."""
    account_choices = _account_choices(users)
    accounts = _filtered_accounts(account_choices, stats_filter)
    filtered_account_choices = account_choices.filter(
        currency=stats_filter.currency,
    )
    category_choices = cast(
        'list[StatisticsChoiceDict]',
        aggregates['statistics_category_choices'],
    )
    selected_account_ids = set(stats_filter.account_ids)
    selected_category_keys = set(stats_filter.category_keys)
    selected_account_count = 0
    if selected_account_ids:
        selected_account_count = sum(
            1
            for account in filtered_account_choices
            if account.pk in selected_account_ids
        )
    selected_category_count = sum(
        1
        for choice in category_choices
        if choice['value'] in selected_category_keys
    )

    reverse_operations = stats_filter.operations_sort.startswith('-')
    operations_sort_key = stats_filter.operations_sort.removeprefix('-')
    income_expense = sorted(
        aggregates['income_expense'],
        key=lambda item: item[operations_sort_key],
        reverse=reverse_operations,
    )
    if stats_filter.operations_search:
        income_expense = [
            item
            for item in income_expense
            if _match_income_expense_search(
                item,
                stats_filter.operations_search,
            )
        ]

    transfer_money_log = _transfer_logs(
        users,
        stats_filter,
        period_start,
        period_end,
    ).order_by(stats_filter.transfers_sort)

    receipt_page = _paginate(
        _filtered_receipts(users, stats_filter, period_start, period_end)
        .select_related('account', 'user', 'seller')
        .order_by(stats_filter.receipts_sort),
        stats_filter.receipts_page,
    )

    payment_calendar = build_payment_calendar(
        users=users,
        credit_cards=aggregates['credit_cards_data'],
        today=local_date(user),
        recurring=container.recurring.recurring_operation_service(),
    )

    return cast(
        'UserDetailedStatisticsDict',
        {
            **aggregates,
            'payment_calendar': payment_calendar,
            'credit_cards_data': _attach_card_objects(
                aggregates['credit_cards_data'],
                accounts,
            ),
            'income_expense': income_expense,
            'income_expense_page': _paginate(
                income_expense,
                stats_filter.operations_page,
            ),
            'transfer_money_log': transfer_money_log,
            'transfer_money_log_page': _paginate(
                transfer_money_log,
                stats_filter.transfers_page,
            ),
            'receipt_page': receipt_page,
            'accounts': accounts,
            'user': user,
            'statistics_filter': stats_filter,
            'statistics_account_choices': filtered_account_choices,
            'statistics_selected_account_count': selected_account_count,
            'statistics_selected_category_count': selected_category_count,
            'statistics_member_choices': _member_choices(user, request),
            'statistics_members': users,
        },
    )


__all__ = [
    'CardHistoryDict',
    'CardMonthDict',
    'ChartDataDict',
    'CreditCardDataDict',
    'CreditCardSummaryDict',
    'DeltaByCurrencyDict',
    'IncomeExpenseDict',
    'PaymentItemDict',
    'PaymentScheduleItemDict',
    'SummaryCardDict',
    'UserDetailedStatisticsDict',
    '_apply_payments_to_months',
    '_balances_and_delta',
    '_build_chart',
    '_build_expenses_receipts_dicts',
    '_build_payment_schedule',
    '_build_single_card_month',
    '_calculate_grace_period_end',
    '_card_months_block',
    '_collect_card_payments',
    '_credit_card_utilization_chart',
    '_credit_cards_block',
    '_credit_cards_summary',
    '_dates_amounts',
    '_paginate',
    '_payment_schedule_remaining_debt',
    '_pre_period_debt_for_card',
    '_statistics_alerts',
    '_summary_card_delta',
    '_summary_cards',
    'get_user_detailed_statistics',
]

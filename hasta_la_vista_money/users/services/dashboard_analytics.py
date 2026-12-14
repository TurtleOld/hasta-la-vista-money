"""Dashboard analytics services.

This module provides analytics functions for dashboard widgets,
including trend calculation, period comparison, and drill-down data.
"""

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
from django.core.cache import cache
from django.db.models import Q, Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.deposits.reporting import (
    actual_interest_totals_for_periods,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.cache import (
    get_period_comparison_cache_key,
    statistics_scope_key,
)
from hasta_la_vista_money.users.utils.date_utils import (
    get_month_start_end,
    get_period_dates,
)


def calculate_linear_trend(
    dates: list[date],
    values: list[Decimal],
) -> dict[str, Any]:
    """Calculate linear regression and forecast.

    Args:
        dates: List of dates.
        values: List of values for each date.

    Returns:
        Dictionary with trend coefficients, trend line, and forecast.
        Keys: 'slope', 'intercept', 'r_squared', 'trend_line',
        'forecast'. If insufficient data, returns error dict with
        zero values.
    """
    min_data_points_for_trend = 2
    if len(dates) < min_data_points_for_trend:
        return {
            'error': _('Недостаточно данных для расчёта динамики'),
            'slope': 0.0,
            'intercept': 0.0,
            'r_squared': 0.0,
            'trend_line': [],
            'forecast': [],
        }

    # Преобразуем даты в числа (дни от начала)
    days_from_start = np.array([(d - dates[0]).days for d in dates])
    transaction_amounts = np.array([float(v) for v in values])

    # Линейная регрессия: y = mx + b
    regression_coefficients = np.polyfit(
        days_from_start,
        transaction_amounts,
        1,
    )
    slope, intercept = regression_coefficients

    fitted_values = np.polyval(regression_coefficients, days_from_start)
    sum_squared_residuals = np.sum((transaction_amounts - fitted_values) ** 2)
    total_sum_squares = np.sum(
        (transaction_amounts - np.mean(transaction_amounts)) ** 2,
    )
    r_squared = (
        1 - (sum_squared_residuals / total_sum_squares)
        if total_sum_squares > 0
        else 0.0
    )

    trend_line = [
        {'date': dates[i].isoformat(), 'value': float(fitted_values[i])}
        for i in range(len(dates))
    ]

    # Прогноз на 30 дней вперёд
    last_day = days_from_start[-1]
    forecast_days = np.arange(last_day + 1, last_day + 31)
    forecast_values = np.polyval(regression_coefficients, forecast_days)
    forecast = [
        {
            'date': (dates[-1] + timedelta(days=int(d - last_day))).isoformat(),
            'value': float(forecast_values[i]),
        }
        for i, d in enumerate(forecast_days)
    ]

    return {
        'slope': float(slope),
        'intercept': float(intercept),
        'r_squared': float(r_squared),
        'trend_line': trend_line,
        'forecast': forecast,
    }


def get_period_comparison(
    user: User,
    period_type: str,
    currency: str,
    *,
    users: Iterable[User] | None = None,
) -> dict[str, Any]:
    """Compare current and previous period in one currency.

    Args:
        user: User to compare periods for.
        period_type: Period type ('month', 'quarter', 'year').
        currency: Only accounts in this currency are counted.
        users: Users in scope; defaults to the user alone.

    Returns:
        Dictionary with current and previous period data.
        Keys: 'current', 'previous', 'change_percent'. Each period
        contains: 'start', 'end', 'expenses', 'income', 'savings'.
    """
    selected_users = list(users or [user])
    scope = statistics_scope_key(member.pk for member in selected_users)
    cache_key = get_period_comparison_cache_key(
        user.pk,
        period_type,
        currency,
        scope,
    )
    cached_data = cache.get(cache_key)
    if cached_data is not None:
        return cached_data  # type: ignore[no-any-return]

    period_dates = get_period_dates(period_type=period_type)
    current_start_dt = period_dates['current_start']
    today_dt = period_dates['current_end']
    previous_start_dt = period_dates['previous_start']
    previous_end_dt = period_dates['previous_end']

    transaction_totals = (
        Transaction.objects.without_adjustments()
        .filter(user__in=selected_users, account__currency=currency)
        .aggregate(
            current_expense=Sum(
                'amount',
                filter=Q(
                    type=TransactionType.EXPENSE,
                    date__gte=current_start_dt,
                    date__lte=today_dt,
                ),
            ),
            previous_expense=Sum(
                'amount',
                filter=Q(
                    type=TransactionType.EXPENSE,
                    date__gte=previous_start_dt,
                    date__lte=previous_end_dt,
                ),
            ),
            current_income=Sum(
                'amount',
                filter=Q(
                    type=TransactionType.INCOME,
                    date__gte=current_start_dt,
                    date__lte=today_dt,
                ),
            ),
            previous_income=Sum(
                'amount',
                filter=Q(
                    type=TransactionType.INCOME,
                    date__gte=previous_start_dt,
                    date__lte=previous_end_dt,
                ),
            ),
        )
    )
    interest_totals = actual_interest_totals_for_periods(
        selected_users,
        {
            'current': (current_start_dt.date(), today_dt.date()),
            'previous': (
                previous_start_dt.date(),
                previous_end_dt.date(),
            ),
        },
        currency,
    )
    current_interest_income, current_interest_expense = interest_totals[
        'current'
    ]
    previous_interest_income, previous_interest_expense = interest_totals[
        'previous'
    ]
    current_expenses = (
        Decimal(
            transaction_totals['current_expense'] or constants.ZERO,
        )
        + current_interest_expense
    )
    previous_expenses = (
        Decimal(
            transaction_totals['previous_expense'] or constants.ZERO,
        )
        + previous_interest_expense
    )
    current_income = (
        Decimal(
            transaction_totals['current_income'] or constants.ZERO,
        )
        + current_interest_income
    )
    previous_income = (
        Decimal(
            transaction_totals['previous_income'] or constants.ZERO,
        )
        + previous_interest_income
    )

    expenses_change_percent = (
        float((current_expenses - previous_expenses) / previous_expenses * 100)
        if previous_expenses > 0
        else 0.0
    )

    income_change_percent = (
        float((current_income - previous_income) / previous_income * 100)
        if previous_income > 0
        else 0.0
    )

    previous_savings = previous_income - previous_expenses
    current_savings = current_income - current_expenses
    savings_change_percent = (
        float((current_savings - previous_savings) / previous_savings * 100)
        if previous_savings > 0
        else 0.0
    )

    today = timezone.localdate()

    result = {
        'current': {
            'start': period_dates['current_start'].date().isoformat(),
            'end': today.isoformat(),
            'expenses': float(current_expenses),
            'income': float(current_income),
            'savings': float(current_savings),
        },
        'previous': {
            'start': period_dates['previous_start'].date().isoformat(),
            'end': period_dates['previous_end'].date().isoformat(),
            'expenses': float(previous_expenses),
            'income': float(previous_income),
            'savings': float(previous_savings),
        },
        'change_percent': {
            'expenses': expenses_change_percent,
            'income': income_change_percent,
            'savings': savings_change_percent,
        },
    }
    cache.set(cache_key, result, constants.DASHBOARD_COMPARISON_CACHE_TIMEOUT)
    return result


def get_drill_down_data(
    user: User,
    category_id: str | None,
    date_str: str | None,
    data_type: str = 'expense',
    *,
    currency: str,
) -> dict[str, Any]:
    """Get category drill-down data in one currency.

    Args:
        user: User to get data for.
        category_id: Category ID (if None, returns top categories).
        date_str: Date in YYYY-MM format (if None, current month).
        data_type: Data type ('expense' or 'income').
        currency: Only accounts in this currency are counted.

    Returns:
        Dictionary with drill-down chart data. Keys: 'period', 'data',
        'level', optionally 'category_id', 'category_name'. If category
        not found, returns error dict.
    """
    if date_str:
        try:
            period_date = date.fromisoformat(date_str + '-01')
        except ValueError:
            period_date = timezone.localdate()
    else:
        period_date = timezone.localdate()

    month_start, month_end = get_month_start_end(period_date)

    month_start_dt = timezone.make_aware(
        datetime.combine(month_start, time.min),
    )
    month_end_dt = timezone.make_aware(datetime.combine(month_end, time.max))

    type_value = (
        TransactionType.EXPENSE
        if data_type == 'expense'
        else TransactionType.INCOME
    )

    if category_id is None:
        top_categories = (
            Transaction.objects.without_adjustments()
            .filter(
                user=user,
                account__currency=currency,
                type=type_value,
                date__gte=month_start_dt,
                date__lte=month_end_dt,
                category__parent_category__isnull=True,
            )
            .values('category__id', 'category__name')
            .annotate(total=Sum('amount'))
            .order_by('-total')[: constants.TOP_CATEGORIES_LIMIT]
        )

        data = [
            {
                'name': cat['category__name'],
                'value': float(cat['total']),
                'category_id': cat['category__id'],
            }
            for cat in top_categories
        ]

        return {
            'period': date_str or month_start.strftime('%Y-%m'),
            'data': data,
            'level': 0,
        }

    if not category_id.isdigit():
        return {'error': _('Категория не найдена'), 'data': []}
    category_pk = int(category_id)

    category = Category.objects.filter(
        user=user,
        id=category_pk,
        type=type_value,
    ).first()

    if not category:
        return {'error': _('Категория не найдена'), 'data': []}

    subcategories = (
        Transaction.objects.without_adjustments()
        .filter(
            user=user,
            account__currency=currency,
            type=type_value,
            date__gte=month_start_dt,
            date__lte=month_end_dt,
            category__parent_category_id=category_pk,
        )
        .values('category__id', 'category__name')
        .annotate(total=Sum('amount'))
        .order_by('-total')
    )

    data = [
        {
            'name': subcat['category__name'],
            'value': float(subcat['total']),
            'category_id': subcat['category__id'],
        }
        for subcat in subcategories
    ]

    if not data:
        transactions = list(
            Transaction.objects.without_adjustments()
            .filter(
                user=user,
                account__currency=currency,
                type=type_value,
                date__gte=month_start_dt,
                date__lte=month_end_dt,
                category__id=category_id,
            )
            .order_by('-date')[: constants.RECENT_RECEIPTS_LIMIT],
        )

        data = [
            {
                'name': trans.date.strftime('%d.%m.%Y'),
                'value': float(trans.amount),
                'transaction_id': trans.pk,
            }
            for trans in transactions
        ]

    return {
        'period': date_str or month_start.strftime('%Y-%m'),
        'category_id': category_id,
        'category_name': category.name,
        'data': data,
        'level': 1,
    }

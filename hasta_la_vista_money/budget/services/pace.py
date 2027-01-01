"""Shared budget spending pace calculations."""

from calendar import monthrange
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from hasta_la_vista_money import constants


def remaining_days_in_month(period: date, today: date) -> int:
    if period != today.replace(day=1):
        return 0
    last_day = monthrange(period.year, period.month)[1]
    return max(last_day - today.day + 1, constants.ONE)


def elapsed_month_percent(period: date, today: date) -> Decimal:
    days = monthrange(period.year, period.month)[1]
    return Decimal(today.day) / Decimal(days) * Decimal(constants.ONE_HUNDRED)


def daily_allowance(
    remaining: Decimal,
    remaining_days: int,
) -> Decimal | None:
    if remaining_days <= 0 or remaining <= Decimal(constants.ZERO):
        return None
    return (remaining / Decimal(remaining_days)).quantize(
        Decimal('0.01'),
        rounding=ROUND_HALF_UP,
    )


def is_burn_rate_exceeded(
    period: date,
    today: date,
    used_percent: Decimal,
    alert_threshold: int,
    *,
    is_mandatory: bool = False,
) -> bool:
    if is_mandatory:
        return False
    if period != today.replace(day=1):
        return False
    if today.day <= constants.BUDGET_BURN_RATE_START_DAY:
        return False
    if used_percent < Decimal(constants.BUDGET_BURN_RATE_MIN_USED_PERCENT):
        return False
    if used_percent >= Decimal(alert_threshold):
        return False
    elapsed = elapsed_month_percent(period, today)
    lead = Decimal(constants.BUDGET_BURN_RATE_LEAD_PERCENT)
    return used_percent > elapsed + lead

from calendar import monthrange
from datetime import UTC, date, datetime, time
from typing import Any

from hasta_la_vista_money.core.timezones import local_date, user_timezone


def month_start(value: date) -> date:
    return value.replace(day=1)


def add_months(value: date, offset: int) -> date:
    index = value.year * 12 + value.month - 1 + offset
    return date(index // 12, index % 12 + 1, 1)


def month_days(value: date) -> int:
    return monthrange(value.year, value.month)[1]


def local_month_bounds(user: Any, month: date) -> tuple[datetime, datetime]:
    tz = user_timezone(user)
    start = datetime.combine(month, time.min, tzinfo=tz).astimezone(UTC)
    next_month = add_months(month, 1)
    end = datetime.combine(
        next_month,
        time.min,
        tzinfo=tz,
    ).astimezone(UTC)
    return start, end


def owner_today(
    owner: Any,
    today: date,
    now: datetime | None,
) -> date:
    if now is not None:
        return local_date(owner, now)
    return today

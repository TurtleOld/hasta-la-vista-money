"""User-local calendar date helpers."""

from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.utils import timezone


def user_timezone(user: Any) -> ZoneInfo:
    name = getattr(user, 'timezone_name', '') or settings.TIME_ZONE
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(settings.TIME_ZONE)


def local_date(user: Any, moment: datetime | None = None) -> date:
    value = moment or timezone.now()
    if timezone.is_naive(value):
        value = value.replace(tzinfo=UTC)
    return value.astimezone(user_timezone(user)).date()


def _local_boundary_to_utc(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError:
        offset = value.utcoffset()
        if offset is not None and offset > timedelta(0):
            return datetime.min.replace(tzinfo=UTC)
        return datetime.max.replace(tzinfo=UTC)


def user_month_bounds(
    user: Any,
    month: date,
) -> tuple[datetime, datetime]:
    """Return a user's local calendar month as a UTC half-open range."""
    tz = user_timezone(user)
    first = month.replace(day=1)
    start = _local_boundary_to_utc(
        datetime.combine(first, time.min, tzinfo=tz),
    )
    if (first.year, first.month) == (date.max.year, date.max.month):
        return start, datetime.max.replace(tzinfo=UTC)
    next_year = first.year + first.month // 12
    next_month = date(next_year, first.month % 12 + 1, 1)
    end = _local_boundary_to_utc(
        datetime.combine(next_month, time.min, tzinfo=tz),
    )
    return start, end

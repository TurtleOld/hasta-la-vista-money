"""User-local calendar date helpers."""

from datetime import UTC, date, datetime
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

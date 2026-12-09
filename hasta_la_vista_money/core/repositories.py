"""Database cache for the shared production calendar.

Cache failures never break the caller: an unreadable year is reported as
absent, and a year that cannot be stored is still returned to the caller.
"""

from __future__ import annotations

from datetime import date

import structlog
from django.db import DatabaseError, transaction

from hasta_la_vista_money.core.models import ProductionCalendarYear
from hasta_la_vista_money.core.production_calendar import YearCalendar

logger = structlog.get_logger(__name__)


def _read_days(values: list[str]) -> frozenset[date]:
    return frozenset(date.fromisoformat(value) for value in values)


def _write_days(days: frozenset[date]) -> list[str]:
    return sorted(day.isoformat() for day in days)


class ProductionCalendarRepository:
    """Keep fetched calendar years between requests.

    Only ORM access lives here. A cache failure is not an application
    failure: a stored year that cannot be read back is reported as absent
    so the caller refetches and overwrites it.
    """

    def get_year(self, year: int) -> YearCalendar | None:
        """Read one cached year, keeping the caller's transaction usable.

        The savepoint matters on PostgreSQL: without it a failed query
        would leave the outer transaction aborted even though the cache
        miss is harmless.
        """
        try:
            with transaction.atomic():
                row = ProductionCalendarYear.objects.filter(
                    year=year,
                ).first()
        except DatabaseError:
            logger.warning('production_calendar_cache_read_failed', year=year)
            return None
        if row is None:
            return None
        try:
            return YearCalendar(
                year=row.year,
                non_working_days=_read_days(row.non_working_days),
                working_weekends=_read_days(row.working_weekends),
            )
        except (TypeError, ValueError):
            return None

    def save_year(self, calendar: YearCalendar) -> None:
        """Store one year, keeping the caller's transaction usable on failure.

        The savepoint keeps a failed cache write from aborting the outer
        transaction that owns the user's deposit operation.
        """
        values = {
            'non_working_days': _write_days(calendar.non_working_days),
            'working_weekends': _write_days(calendar.working_weekends),
        }
        try:
            with transaction.atomic():
                ProductionCalendarYear.objects.update_or_create(
                    year=calendar.year,
                    defaults=values,
                )
        except DatabaseError:
            logger.warning(
                'production_calendar_cache_write_failed',
                year=calendar.year,
            )

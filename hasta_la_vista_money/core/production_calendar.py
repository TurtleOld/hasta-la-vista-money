"""Working-day calendar implementations shared by the whole app.

The calendar answers two questions about a date: whether it is a working
day, and whether that answer accounts for public holidays or only for
weekends. A response that does not account for holidays cannot certify a
rolled payout date, so callers mark such dates tentative.
"""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING, Final

import structlog
from django.conf import settings

if TYPE_CHECKING:
    from datetime import date

    from hasta_la_vista_money.core.holidays_calendar import (
        HolidaysCalendarClient,
    )
    from hasta_la_vista_money.core.protocols.production_calendar import (
        ProductionCalendar,
    )
    from hasta_la_vista_money.core.repositories import (
        ProductionCalendarRepository,
    )

logger = structlog.get_logger(__name__)

WEEKEND_DAYS: Final[frozenset[int]] = frozenset({5, 6})


class ProductionCalendarError(Exception):
    """Production calendar data could not be obtained or understood."""


class ProductionCalendarUnavailableError(ProductionCalendarError):
    """The service could not be reached within the allotted time.

    It says nothing about a particular year: retrying other years against
    the same instance would most likely wait just as long.
    """


class ProductionCalendarDataError(ProductionCalendarError):
    """The service answered without usable data for one requested year."""


class WeekendOnlyCalendar:
    """Treats Saturday and Sunday as non-working; ignores public holidays.

    Nothing it returns can be certified: it does not know about Russian
    public holidays or the working weekends that replace them.
    """

    def is_working_day(self, day: date) -> bool:
        return day.weekday() not in WEEKEND_DAYS

    def is_complete_on(self, day: date) -> bool:
        return False

    def prepare(self, first_day: date, last_day: date) -> None:
        return None


@dataclass(frozen=True)
class YearCalendar:
    """Working-day data of one year, as published for the whole country."""

    year: int
    non_working_days: frozenset[date]
    working_weekends: frozenset[date]

    def is_working_day(self, day: date) -> bool:
        if day in self.working_weekends:
            return True
        if day in self.non_working_days:
            return False
        return day.weekday() not in WEEKEND_DAYS


class RfProductionCalendar:
    """Russian production calendar with a database cache and soft fallback.

    A year is read from the database when it was fetched before and from
    calendar.kuzyak.in otherwise. When the external service is unreachable
    or answers without usable data for that year, only that year degrades
    to weekend rules: the rest of the calendar stays certified.

    The instance keeps its own in-memory year cache and its own network
    budget, so a single failure never degrades later instances, one slow
    service never costs more than the budget, and a year the service does
    not publish never blocks the years it does.
    """

    def __init__(
        self,
        *,
        repository: ProductionCalendarRepository,
        client: HolidaysCalendarClient,
        fallback: ProductionCalendar | None = None,
        network_budget_seconds: float | None = None,
    ) -> None:
        self._repository = repository
        self._client = client
        self._fallback: ProductionCalendar = fallback or WeekendOnlyCalendar()
        self._network_budget_seconds = float(
            network_budget_seconds
            if network_budget_seconds is not None
            else settings.PRODUCTION_CALENDAR_NETWORK_BUDGET_SECONDS,
        )
        self._network_spent_seconds = 0.0
        self._network_unavailable = False
        self._years: dict[int, YearCalendar | None] = {}

    def is_working_day(self, day: date) -> bool:
        year = self._year(day.year)
        if year is None:
            return self._fallback.is_working_day(day)
        return year.is_working_day(day)

    def is_complete_on(self, day: date) -> bool:
        return self._year(day.year) is not None

    def prepare(self, first_day: date, last_day: date) -> None:
        for year in range(first_day.year, last_day.year + 1):
            self._year(year)

    def _year(self, year: int) -> YearCalendar | None:
        if year not in self._years:
            self._years[year] = self._load(year)
        return self._years[year]

    def _load(self, year: int) -> YearCalendar | None:
        cached = self._repository.get_year(year)
        if cached is not None:
            return cached
        fetched = self._fetch(year)
        if fetched is None:
            return None
        self._repository.save_year(fetched)
        return fetched

    def _fetch(self, year: int) -> YearCalendar | None:
        remaining_budget = (
            self._network_budget_seconds - self._network_spent_seconds
        )
        if self._network_unavailable or remaining_budget <= 0:
            return None
        started_at = monotonic()
        try:
            return self._client.fetch_year(year, timeout=remaining_budget)
        except ProductionCalendarUnavailableError:
            self._network_unavailable = True
            logger.warning('production_calendar_unavailable', year=year)
            return None
        except ProductionCalendarDataError:
            logger.warning('production_calendar_year_without_data', year=year)
            return None
        finally:
            self._network_spent_seconds += monotonic() - started_at

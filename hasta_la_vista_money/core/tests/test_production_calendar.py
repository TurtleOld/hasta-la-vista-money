import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from django.conf import settings
from django.db import DatabaseError, connection
from django.test import SimpleTestCase, TestCase

from hasta_la_vista_money.core.holidays_calendar import HolidaysCalendarClient
from hasta_la_vista_money.core.models import ProductionCalendarYear
from hasta_la_vista_money.core.production_calendar import (
    ProductionCalendarError,
    RfProductionCalendar,
    WeekendOnlyCalendar,
    YearCalendar,
)
from hasta_la_vista_money.core.repositories import ProductionCalendarRepository

FIXTURES = Path(__file__).with_name('fixtures')
BASE_URL = 'https://calendar.example'
FIXTURE_YEAR = 2024
MISSING_YEAR = 2022


def _payload(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))


def _response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json=_payload('calendar_2024_holidays.json'),
        request=request,
    )


def _year_payload(year: int) -> dict[str, Any]:
    return {
        'year': year,
        'holidays': [{'date': f'{year}-01-01T00:00:00.000Z', 'name': 'day'}],
        'shortDays': [],
        'transferredHolidays': [],
        'workingWeekends': [],
        'status': 200,
    }


class WeekendOnlyCalendarTests(SimpleTestCase):
    def test_weekends_are_not_working_days(self) -> None:
        calendar = WeekendOnlyCalendar()

        self.assertFalse(calendar.is_working_day(date(2024, 4, 27)))
        self.assertFalse(calendar.is_working_day(date(2024, 4, 28)))

    def test_weekdays_are_working_days(self) -> None:
        calendar = WeekendOnlyCalendar()

        self.assertTrue(calendar.is_working_day(date(2024, 1, 1)))
        self.assertTrue(calendar.is_working_day(date(2024, 5, 6)))

    def test_calendar_is_never_complete(self) -> None:
        calendar = WeekendOnlyCalendar()

        self.assertFalse(calendar.is_complete_on(date(2024, 1, 1)))
        self.assertFalse(calendar.is_complete_on(date(2024, 4, 27)))


class YearCalendarTests(SimpleTestCase):
    def setUp(self) -> None:
        self.calendar = YearCalendar(
            year=2024,
            non_working_days=frozenset({date(2024, 1, 1), date(2024, 4, 29)}),
            working_weekends=frozenset({date(2024, 4, 27)}),
        )

    def test_holiday_on_weekday_is_not_working(self) -> None:
        self.assertFalse(self.calendar.is_working_day(date(2024, 1, 1)))
        self.assertFalse(self.calendar.is_working_day(date(2024, 4, 29)))

    def test_working_weekend_is_working(self) -> None:
        self.assertTrue(self.calendar.is_working_day(date(2024, 4, 27)))

    def test_plain_weekday_is_working(self) -> None:
        self.assertTrue(self.calendar.is_working_day(date(2024, 5, 6)))

    def test_plain_weekend_is_not_working(self) -> None:
        self.assertFalse(self.calendar.is_working_day(date(2024, 5, 4)))


class ProductionCalendarRepositoryTests(TestCase):
    def setUp(self) -> None:
        self.repository = ProductionCalendarRepository()
        self.calendar = YearCalendar(
            year=2024,
            non_working_days=frozenset({date(2024, 1, 1)}),
            working_weekends=frozenset({date(2024, 4, 27)}),
        )

    def test_missing_year_is_not_in_the_cache(self) -> None:
        self.assertIsNone(self.repository.get_year(2024))

    def test_saved_year_is_read_back(self) -> None:
        self.repository.save_year(self.calendar)

        stored = self.repository.get_year(2024)

        if stored is None:
            self.fail('saved year must be readable from the cache')
        self.assertEqual(stored, self.calendar)

    def test_saving_the_same_year_twice_keeps_a_single_row(self) -> None:
        self.repository.save_year(self.calendar)
        self.repository.save_year(self.calendar)

        self.assertEqual(ProductionCalendarYear.objects.count(), 1)

    def test_unreadable_cache_row_is_treated_as_missing(self) -> None:
        ProductionCalendarYear.objects.create(
            year=2024,
            non_working_days=['not-a-date'],
            working_weekends=[],
        )

        self.assertIsNone(self.repository.get_year(2024))

    def test_save_failure_does_not_break_the_outgoing_transaction(self) -> None:
        self.repository.save_year(self.calendar)

        with patch.object(
            ProductionCalendarYear.objects,
            'update_or_create',
            side_effect=DatabaseError('cache is down'),
        ):
            self.repository.save_year(self.calendar)

        self.assertEqual(ProductionCalendarYear.objects.count(), 1)

    def test_failed_read_keeps_the_outer_transaction_usable(self) -> None:
        def failing_filter(*_args: Any, **_kwargs: Any) -> Any:
            with connection.cursor() as cursor:
                cursor.execute('SELECT * FROM missing_calendar_cache_table')

        with patch.object(
            ProductionCalendarYear.objects,
            'filter',
            failing_filter,
        ):
            self.assertIsNone(self.repository.get_year(2024))

        self.assertEqual(ProductionCalendarYear.objects.count(), 0)


class ProductionCalendarSettingsTests(SimpleTestCase):
    def test_testing_never_enables_the_external_api(self) -> None:
        self.assertEqual(settings.PRODUCTION_CALENDAR_BASE_URL, '')

    def test_default_client_is_offline_in_tests(self) -> None:
        with self.assertRaises(ProductionCalendarError):
            HolidaysCalendarClient().fetch_year(2024)


class RfProductionCalendarTests(TestCase):
    def setUp(self) -> None:
        self.repository = ProductionCalendarRepository()
        self.requests: list[str] = []

    def _calendar(
        self,
        handler: Callable[[httpx.Request], httpx.Response],
        *,
        network_budget_seconds: float | None = None,
    ) -> RfProductionCalendar:
        transport = httpx.MockTransport(handler)

        def factory(**kwargs: Any) -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=transport, **kwargs)

        client = HolidaysCalendarClient(
            base_url=BASE_URL,
            timeout_seconds=1,
            http_client_factory=factory,
        )
        return RfProductionCalendar(
            repository=self.repository,
            client=client,
            network_budget_seconds=network_budget_seconds,
        )

    def _recording_calendar(self) -> RfProductionCalendar:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(str(request.url))
            year = int(request.url.path.split('/')[-2])
            if year == FIXTURE_YEAR:
                return _response(request)
            return httpx.Response(
                200,
                json=_year_payload(year),
                request=request,
            )

        return self._calendar(handler)

    def test_missing_year_is_fetched_and_stored(self) -> None:
        calendar = self._recording_calendar()

        self.assertFalse(calendar.is_working_day(date(2024, 1, 1)))
        self.assertTrue(calendar.is_working_day(date(2024, 4, 27)))
        self.assertTrue(
            ProductionCalendarYear.objects.filter(year=2024).exists(),
        )

    def test_cached_year_is_served_without_network_access(self) -> None:
        self.repository.save_year(
            YearCalendar(
                year=2024,
                non_working_days=frozenset({date(2024, 1, 1)}),
                working_weekends=frozenset({date(2024, 4, 27)}),
            ),
        )
        calendar = self._recording_calendar()

        self.assertFalse(calendar.is_working_day(date(2024, 1, 1)))
        self.assertTrue(calendar.is_working_day(date(2024, 4, 27)))
        self.assertEqual(self.requests, [])

    def test_second_calendar_instance_reuses_the_stored_year(self) -> None:
        self._recording_calendar().is_working_day(date(2024, 1, 1))
        fetched = len(self.requests)

        def forbidden(request: httpx.Request) -> httpx.Response:
            self.fail(f'unexpected request to {request.url}')

        calendar = self._calendar(forbidden)

        self.assertFalse(calendar.is_working_day(date(2024, 5, 1)))
        self.assertTrue(calendar.is_complete_on(date(2024, 5, 1)))
        self.assertEqual(len(self.requests), fetched)

    def test_one_lookup_per_year_reaches_the_network(self) -> None:
        calendar = self._recording_calendar()

        for day in (date(2024, 1, 1), date(2024, 5, 6), date(2024, 12, 31)):
            calendar.is_working_day(day)

        self.assertEqual(len(self.requests), 1)

    def test_failed_fetch_falls_back_to_weekend_rules(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError('connection refused', request=request)

        calendar = self._calendar(handler)

        self.assertTrue(calendar.is_working_day(date(2024, 1, 1)))
        self.assertFalse(calendar.is_working_day(date(2024, 1, 6)))
        self.assertFalse(calendar.is_complete_on(date(2024, 1, 1)))
        self.assertFalse(
            ProductionCalendarYear.objects.filter(year=2024).exists(),
        )

    def test_incomplete_year_does_not_degrade_a_complete_one(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if '/2025/' in str(request.url):
                return httpx.Response(
                    422,
                    json={'error': 'Invalid year', 'status': 422},
                    request=request,
                )
            return _response(request)

        calendar = self._calendar(handler)

        self.assertFalse(calendar.is_working_day(date(2024, 1, 1)))
        self.assertTrue(calendar.is_complete_on(date(2024, 1, 1)))
        self.assertTrue(calendar.is_working_day(date(2025, 1, 6)))
        self.assertFalse(calendar.is_complete_on(date(2025, 1, 6)))
        self.assertTrue(calendar.is_complete_on(date(2024, 1, 1)))

    def test_missing_year_does_not_block_other_years(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(str(request.url))
            year = int(request.url.path.split('/')[-2])
            if year == MISSING_YEAR:
                return httpx.Response(
                    422,
                    json={'error': 'Invalid year', 'status': 422},
                    request=request,
                )
            return httpx.Response(
                200,
                json=_year_payload(year),
                request=request,
            )

        calendar = self._calendar(handler)

        calendar.prepare(date(MISSING_YEAR, 1, 1), date(2024, 12, 31))

        self.assertFalse(calendar.is_complete_on(date(MISSING_YEAR, 1, 1)))
        self.assertTrue(calendar.is_complete_on(date(2023, 1, 1)))
        self.assertTrue(calendar.is_complete_on(date(2024, 1, 1)))
        self.assertEqual(len(self.requests), 3)

    def test_server_error_stops_further_attempts(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(str(request.url))
            return httpx.Response(503, request=request)

        calendar = self._calendar(handler)

        calendar.prepare(date(2024, 1, 1), date(2026, 12, 31))

        self.assertEqual(len(self.requests), 1)
        self.assertFalse(calendar.is_complete_on(date(2026, 1, 1)))

    def test_remaining_budget_bounds_the_next_request_timeout(self) -> None:
        timeouts: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            timeouts.append(request.extensions['timeout']['read'])
            year = int(request.url.path.split('/')[-2])
            return httpx.Response(
                200,
                json=_year_payload(year),
                request=request,
            )

        calendar = self._calendar(handler, network_budget_seconds=5)

        with patch(
            'hasta_la_vista_money.core.production_calendar.monotonic',
            side_effect=[100.0, 104.5, 200.0, 200.1],
        ):
            calendar.prepare(date(2024, 1, 1), date(2025, 12, 31))

        self.assertEqual(timeouts, [1.0, 0.5])

    def test_disabled_client_falls_back_to_weekend_rules(self) -> None:
        client = HolidaysCalendarClient(base_url='', timeout_seconds=1)

        calendar = RfProductionCalendar(
            repository=self.repository,
            client=client,
        )

        self.assertTrue(calendar.is_working_day(date(2024, 1, 1)))
        self.assertFalse(calendar.is_complete_on(date(2024, 1, 1)))

    def test_a_failed_instance_does_not_degrade_the_next_one(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError('connection refused', request=request)

        failed = self._calendar(handler)

        self.assertFalse(failed.is_complete_on(date(2024, 1, 1)))

        calendar = self._recording_calendar()

        self.assertFalse(calendar.is_working_day(date(2024, 1, 1)))
        self.assertTrue(calendar.is_complete_on(date(2024, 1, 1)))
        self.assertEqual(len(self.requests), 1)

    def test_prepare_loads_every_year_of_the_period(self) -> None:
        calendar = self._recording_calendar()

        calendar.prepare(date(2024, 1, 1), date(2026, 12, 31))

        self.assertEqual(len(self.requests), 3)
        for day in (date(2024, 1, 1), date(2025, 1, 1), date(2026, 1, 1)):
            self.assertFalse(calendar.is_working_day(day))
            self.assertTrue(calendar.is_complete_on(day))
        self.assertEqual(len(self.requests), 3)

    def test_prepare_stops_at_the_first_network_failure(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(str(request.url))
            raise httpx.ReadTimeout('timed out', request=request)

        calendar = self._calendar(handler)

        calendar.prepare(date(2024, 1, 1), date(2026, 12, 31))

        self.assertEqual(len(self.requests), 1)
        self.assertTrue(calendar.is_working_day(date(2026, 1, 1)))
        self.assertFalse(calendar.is_complete_on(date(2026, 1, 1)))
        self.assertEqual(len(self.requests), 1)

    def test_exhausted_network_budget_skips_the_api(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(str(request.url))
            return _response(request)

        calendar = self._calendar(handler, network_budget_seconds=0)

        calendar.prepare(date(2024, 1, 1), date(2024, 12, 31))

        self.assertEqual(self.requests, [])
        self.assertTrue(calendar.is_working_day(date(2024, 1, 1)))
        self.assertFalse(calendar.is_complete_on(date(2024, 1, 1)))

    def test_cache_write_failure_keeps_the_fetched_year(self) -> None:
        calendar = self._recording_calendar()

        with patch.object(
            ProductionCalendarYear.objects,
            'update_or_create',
            side_effect=DatabaseError('cache is down'),
        ):
            self.assertFalse(calendar.is_working_day(date(2024, 1, 1)))

        self.assertTrue(calendar.is_complete_on(date(2024, 1, 1)))
        self.assertTrue(calendar.is_working_day(date(2024, 4, 27)))
        self.assertFalse(
            ProductionCalendarYear.objects.filter(year=2024).exists(),
        )

    def test_cache_read_failure_falls_back_to_the_api(self) -> None:
        calendar = self._recording_calendar()

        with patch.object(
            ProductionCalendarYear.objects,
            'filter',
            side_effect=DatabaseError('cache is down'),
        ):
            self.assertFalse(calendar.is_working_day(date(2024, 1, 1)))

        self.assertTrue(calendar.is_complete_on(date(2024, 1, 1)))
        self.assertEqual(len(self.requests), 1)

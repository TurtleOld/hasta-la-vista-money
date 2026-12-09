import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

import httpx
from django.test import SimpleTestCase

from hasta_la_vista_money.constants import PRODUCTION_CALENDAR_DNS_WORKERS
from hasta_la_vista_money.core.holidays_calendar import (
    _DNS_EXECUTOR,
    HolidaysCalendarClient,
    _BoundedDnsExecutor,
)
from hasta_la_vista_money.core.production_calendar import (
    ProductionCalendarDataError,
    ProductionCalendarError,
    ProductionCalendarUnavailableError,
)

FIXTURES = Path(__file__).with_name('fixtures')
BASE_URL = 'https://calendar.example'


def _payload(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    base_url: str = BASE_URL,
) -> HolidaysCalendarClient:
    transport = httpx.MockTransport(handler)

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=transport, **kwargs)

    return HolidaysCalendarClient(
        base_url=base_url,
        timeout_seconds=1,
        http_client_factory=factory,
    )


class HolidaysCalendarClientFetchTests(SimpleTestCase):
    def test_requests_the_holidays_endpoint_of_the_requested_year(self) -> None:
        requested: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested.append(str(request.url))
            return httpx.Response(
                200,
                json=_payload('calendar_2024_holidays.json'),
                request=request,
            )

        _client(handler).fetch_year(2024)

        self.assertEqual(
            requested,
            ['https://calendar.example/api/calendar/2024/holidays'],
        )

    def test_returns_year_calendar_from_the_api_payload(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=_payload('calendar_2024_holidays.json'),
                request=request,
            )

        calendar = _client(handler).fetch_year(2024)

        self.assertEqual(calendar.year, 2024)
        self.assertFalse(calendar.is_working_day(date(2024, 1, 1)))
        self.assertFalse(calendar.is_working_day(date(2024, 2, 23)))
        self.assertFalse(calendar.is_working_day(date(2024, 4, 29)))
        self.assertFalse(calendar.is_working_day(date(2024, 5, 4)))
        self.assertTrue(calendar.is_working_day(date(2024, 4, 27)))
        self.assertTrue(calendar.is_working_day(date(2024, 5, 6)))

    def test_requests_use_the_timeout_given_by_the_caller(self) -> None:
        timeouts: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            timeouts.append(request.extensions['timeout']['read'])
            return httpx.Response(
                200,
                json=_payload('calendar_2024_holidays.json'),
                request=request,
            )

        _client(handler).fetch_year(2024, timeout=0.25)

        self.assertEqual(timeouts, [0.25])


class HolidaysCalendarClientFailureTests(SimpleTestCase):
    def test_unconfigured_base_url_never_calls_the_network(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(200, json={}, request=request)

        with self.assertRaises(ProductionCalendarError):
            _client(handler, base_url='').fetch_year(2024)

        self.assertEqual(calls, [])

    def test_raises_when_the_api_reports_an_error_status(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                422,
                json={'error': 'Invalid year', 'status': 422},
                request=request,
            )

        with self.assertRaises(ProductionCalendarError):
            _client(handler).fetch_year(1999)

    def test_raises_when_the_transport_fails(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError('connection refused', request=request)

        with self.assertRaises(ProductionCalendarError):
            _client(handler).fetch_year(2024)

    def test_raises_when_the_transport_times_out(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout('timed out', request=request)

        with self.assertRaises(ProductionCalendarError):
            _client(handler).fetch_year(2024)

    def test_raises_when_the_body_is_not_json(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text='<html>', request=request)

        with self.assertRaises(ProductionCalendarError):
            _client(handler).fetch_year(2024)

    def test_raises_when_the_base_url_is_invalid(self) -> None:
        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return httpx.Response(200, json={}, request=request)

        with self.assertRaises(ProductionCalendarError):
            _client(
                handler,
                base_url='http://calendar.example:calendar',
            ).fetch_year(2024)

        self.assertEqual(calls, [])

    def test_raises_when_the_payload_shape_is_unexpected(self) -> None:
        for payload in (
            {'year': 2024, 'status': 200},
            {'year': 2024, 'holidays': 'nope', 'status': 200},
            {'year': 2024, 'holidays': [{}], 'status': 200},
            {'year': 2024, 'holidays': [{'date': 'not-a-date'}], 'status': 200},
        ):
            with (
                self.subTest(payload=payload),
                self.assertRaises(ProductionCalendarError),
            ):

                def handler(
                    request: httpx.Request,
                    body: dict[str, Any] = payload,
                ) -> httpx.Response:
                    return httpx.Response(200, json=body, request=request)

                _client(handler).fetch_year(2024)

    def test_raises_when_the_payload_covers_another_year(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=_payload('calendar_2024_holidays.json'),
                request=request,
            )

        with self.assertRaises(ProductionCalendarError):
            _client(handler).fetch_year(2025)

    def test_raises_when_a_listed_day_belongs_to_another_year(self) -> None:
        for key in ('holidays', 'transferredHolidays', 'workingWeekends'):
            payload = _payload('calendar_2024_holidays.json')
            payload[key][0]['date'] = '2025-01-01T00:00:00.000Z'

            def handler(
                request: httpx.Request,
                body: dict[str, Any] = payload,
            ) -> httpx.Response:
                return httpx.Response(200, json=body, request=request)

            with (
                self.subTest(key=key),
                self.assertRaises(ProductionCalendarError),
            ):
                _client(handler).fetch_year(2024)

    def test_raises_when_a_required_list_is_missing(self) -> None:
        for key in ('holidays', 'transferredHolidays', 'workingWeekends'):
            payload = _payload('calendar_2024_holidays.json')
            del payload[key]

            def handler(
                request: httpx.Request,
                body: dict[str, Any] = payload,
            ) -> httpx.Response:
                return httpx.Response(200, json=body, request=request)

            with (
                self.subTest(key=key),
                self.assertRaises(ProductionCalendarError),
            ):
                _client(handler).fetch_year(2024)

    def test_transfer_source_day_may_belong_to_another_year(self) -> None:
        payload = _payload('calendar_2024_holidays.json')
        payload['transferredHolidays'][0]['date'] = '2024-01-09T00:00:00.000Z'
        payload['transferredHolidays'][0]['from'] = '2023-12-30T00:00:00.000Z'

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        calendar = _client(handler).fetch_year(2024)

        self.assertFalse(calendar.is_working_day(date(2024, 1, 9)))

    def test_raises_when_the_year_has_no_calendar_data(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    'year': 2024,
                    'holidays': [],
                    'shortDays': [],
                    'transferredHolidays': [],
                    'workingWeekends': [],
                    'status': 200,
                },
                request=request,
            )

        with self.assertRaises(ProductionCalendarError):
            _client(handler).fetch_year(2024)


class HolidaysCalendarClientPayloadConsistencyTests(SimpleTestCase):
    def _fetch_with_working_weekend(self, day: str) -> None:
        payload = _payload('calendar_2024_holidays.json')
        payload['workingWeekends'][0]['date'] = day

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        _client(handler).fetch_year(2024)

    def test_rejects_a_weekday_marked_as_a_working_weekend(self) -> None:
        with self.assertRaises(ProductionCalendarDataError):
            self._fetch_with_working_weekend('2024-04-24T00:00:00.000Z')

    def test_rejects_a_working_weekend_that_is_also_a_holiday(self) -> None:
        with self.assertRaises(ProductionCalendarDataError):
            self._fetch_with_working_weekend('2024-01-01T00:00:00.000Z')

    def test_rejects_a_working_weekend_from_transferred_holidays(self) -> None:
        with self.assertRaises(ProductionCalendarDataError):
            self._fetch_with_working_weekend('2024-04-29T00:00:00.000Z')


class _TricklingStream(httpx.AsyncByteStream):
    """Deliver chunks slower in total than the request deadline allows."""

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for _chunk in range(4):
            await asyncio.sleep(0.05)
            yield b'{"year": 2024}'


class HolidaysCalendarClientDeadlineTests(SimpleTestCase):
    def test_slow_body_read_stops_at_the_overall_deadline(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                stream=_TricklingStream(),
                request=request,
            )

        transport = httpx.MockTransport(handler)

        def factory(**kwargs: Any) -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=transport, **kwargs)

        client = HolidaysCalendarClient(
            base_url=BASE_URL,
            timeout_seconds=0.12,
            http_client_factory=factory,
        )

        with self.assertRaises(ProductionCalendarUnavailableError):
            client.fetch_year(2024)


class HolidaysCalendarClientDayParsingTests(SimpleTestCase):
    def test_raises_when_a_day_is_not_an_iso_date(self) -> None:
        payload = _payload('calendar_2024_holidays.json')
        payload['holidays'][0]['date'] = '2024-01-01NOT-A-TIMESTAMP'

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        with self.assertRaises(ProductionCalendarDataError):
            _client(handler).fetch_year(2024)

    def test_accepts_an_iso_datetime_with_a_utc_suffix(self) -> None:
        payload = _payload('calendar_2024_holidays.json')
        payload['holidays'][0]['date'] = '2024-01-01T00:00:00.000Z'

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=payload, request=request)

        calendar = _client(handler).fetch_year(2024)

        self.assertFalse(calendar.is_working_day(date(2024, 1, 1)))


class _StalledStream(httpx.AsyncByteStream):
    """Withhold the first chunk longer than the whole request budget."""

    def __init__(self) -> None:
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        await asyncio.sleep(0.4)
        yield b'{"year": 2024}'

    async def aclose(self) -> None:
        self.closed = True


class HolidaysCalendarClientStalledResponseTests(SimpleTestCase):
    def test_stalled_body_returns_within_the_deadline(self) -> None:
        stream = _StalledStream()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, stream=stream, request=request)

        transport = httpx.MockTransport(handler)

        def factory(**kwargs: Any) -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=transport, **kwargs)

        client = HolidaysCalendarClient(
            base_url=BASE_URL,
            timeout_seconds=0.15,
            http_client_factory=factory,
        )

        started_at = time.monotonic()
        with self.assertRaises(ProductionCalendarUnavailableError):
            client.fetch_year(2024)
        elapsed = time.monotonic() - started_at

        self.assertLess(elapsed, 0.35)
        self.assertTrue(stream.closed)
        self.assertEqual(
            [
                thread
                for thread in threading.enumerate()
                if thread.name.startswith('ThreadPoolExecutor')
            ],
            [],
        )


class _SlowResolvingTransport(httpx.AsyncBaseTransport):
    """Resolve on the loop's default executor slower than the deadline."""

    async def handle_async_request(
        self,
        request: httpx.Request,
    ) -> httpx.Response:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, time.sleep, 0.3)
        return httpx.Response(200, json={'year': 2024}, request=request)


class HolidaysCalendarClientNameResolutionTests(SimpleTestCase):
    def test_slow_name_resolution_does_not_extend_the_deadline(self) -> None:
        transport = _SlowResolvingTransport()

        def factory(**kwargs: Any) -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=transport, **kwargs)

        client = HolidaysCalendarClient(
            base_url=BASE_URL,
            timeout_seconds=0.05,
            http_client_factory=factory,
        )

        started_at = time.monotonic()
        with self.assertRaises(ProductionCalendarUnavailableError):
            client.fetch_year(2024)
        elapsed = time.monotonic() - started_at

        self.assertLess(elapsed, 0.2)


class HolidaysCalendarClientDnsPoolTests(SimpleTestCase):
    def test_stuck_resolutions_keep_the_dns_pool_bounded(self) -> None:
        transport = _SlowResolvingTransport()

        def factory(**kwargs: Any) -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=transport, **kwargs)

        client = HolidaysCalendarClient(
            base_url=BASE_URL,
            timeout_seconds=0.05,
            http_client_factory=factory,
        )

        for _attempt in range(PRODUCTION_CALENDAR_DNS_WORKERS):
            with self.assertRaises(ProductionCalendarUnavailableError):
                client.fetch_year(2024)

        for _attempt in range(2):
            started_at = time.monotonic()
            with self.assertRaises(ProductionCalendarUnavailableError):
                client.fetch_year(2024)
            self.assertLess(time.monotonic() - started_at, 0.03)

        dns_threads = [
            thread
            for thread in threading.enumerate()
            if thread.name.startswith('prod-cal-dns')
        ]
        self.assertLessEqual(len(dns_threads), PRODUCTION_CALENDAR_DNS_WORKERS)
        work_queue = _DNS_EXECUTOR._work_queue
        self.assertEqual(work_queue.qsize(), 0)


class BoundedDnsExecutorTests(SimpleTestCase):
    def test_cancelled_future_releases_its_slot(self) -> None:
        executor = _BoundedDnsExecutor(
            max_workers=1,
            thread_name_prefix='prod-cal-cancel',
        )
        blocker = threading.Event()
        try:
            # Occupy the only worker without consuming a slot, so the next
            # submission is granted a slot but stays queued.
            ThreadPoolExecutor.submit(executor, blocker.wait, 1)
            queued = executor.submit(lambda: None)
            self.assertTrue(queued.cancel())

            following = executor.submit(lambda: None)

            self.assertFalse(following.cancelled())
        finally:
            blocker.set()
            executor.shutdown(wait=True)

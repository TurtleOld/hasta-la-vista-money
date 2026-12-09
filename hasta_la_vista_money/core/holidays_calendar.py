"""HTTP client for the public Russian production calendar.

Data comes from calendar.kuzyak.in (project iposho/holidays-calendar-ru,
MIT). Transport failures and unusable answers are reported separately so
callers can degrade without breaking a request.
"""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime
from threading import BoundedSemaphore
from typing import TYPE_CHECKING, Any, Final, ParamSpec, TypeVar

import httpx
from django.conf import settings

from hasta_la_vista_money.constants import (
    PRODUCTION_CALENDAR_DNS_WORKERS,
    PRODUCTION_CALENDAR_MAX_PAYLOAD_BYTES,
    SERVER_ERROR,
    SUCCESS_CODE,
    WEEKEND_DAYS,
)
from hasta_la_vista_money.core.production_calendar import (
    ProductionCalendarDataError,
    ProductionCalendarError,
    ProductionCalendarUnavailableError,
    YearCalendar,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

_Params = ParamSpec('_Params')
_ResultType = TypeVar('_ResultType')


class _BoundedDnsExecutor(ThreadPoolExecutor):
    """Executor that refuses work while all of its workers are busy.

    Python's pool queues submissions without limit, so stuck name
    resolutions would pile up waiting requests behind two threads. A full
    set of slots raises instead, which the caller reports as the calendar
    being unavailable.
    """

    def __init__(self, max_workers: int, thread_name_prefix: str) -> None:
        super().__init__(
            max_workers=max_workers,
            thread_name_prefix=thread_name_prefix,
        )
        self._slots = BoundedSemaphore(max_workers)

    def _release_slot(self, future: Future[Any]) -> None:
        """Free a slot once its future settles, however it settles."""
        self._slots.release()

    def submit(
        self,
        fn: Callable[_Params, _ResultType],
        /,
        *args: _Params.args,
        **kwargs: _Params.kwargs,
    ) -> Future[_ResultType]:
        if not self._slots.acquire(blocking=False):
            busy_message = 'production calendar name resolution is busy'
            raise ProductionCalendarUnavailableError(busy_message)
        try:
            future = super().submit(fn, *args, **kwargs)
        except BaseException:
            self._slots.release()
            raise
        future.add_done_callback(self._release_slot)
        return future


_DNS_EXECUTOR: Final[_BoundedDnsExecutor] = _BoundedDnsExecutor(
    max_workers=PRODUCTION_CALENDAR_DNS_WORKERS,
    thread_name_prefix='prod-cal-dns',
)


def _parse_day(value: Any) -> date:
    message = f'unsupported calendar day: {value!r}'
    if not isinstance(value, str):
        raise ProductionCalendarDataError(message)
    try:
        return date.fromisoformat(value)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(value).date()
    except ValueError as error:
        raise ProductionCalendarDataError(message) from error


def _parse_days(
    payload: dict[str, Any],
    key: str,
    year: int,
) -> frozenset[date]:
    missing_message = f'calendar payload has no {key}'
    if key not in payload:
        raise ProductionCalendarDataError(missing_message)
    entries = payload[key]
    shape_message = f'unsupported calendar {key} payload'
    if not isinstance(entries, list):
        raise ProductionCalendarDataError(shape_message)
    entry_message = f'unsupported {key} entry'
    year_message = f'{key} entry is outside {year}'
    days: set[date] = set()
    for entry in entries:
        if not isinstance(entry, dict) or 'date' not in entry:
            raise ProductionCalendarDataError(entry_message)
        day = _parse_day(entry['date'])
        if day.year != year:
            raise ProductionCalendarDataError(year_message)
        days.add(day)
    return frozenset(days)


def _validate_working_weekends(
    year: int,
    working_weekends: frozenset[date],
    non_working_days: frozenset[date],
) -> None:
    for day in sorted(working_weekends):
        if day.weekday() not in WEEKEND_DAYS:
            weekday_message = f'working weekend {day} of {year} is a weekday'
            raise ProductionCalendarDataError(weekday_message)
    overlapping = sorted(working_weekends & non_working_days)
    if overlapping:
        clash_message = (
            f'calendar for {year} marks {overlapping[0]} as both working '
            'and non-working'
        )
        raise ProductionCalendarDataError(clash_message)


def year_calendar_from_payload(year: int, payload: Any) -> YearCalendar:
    """Build a year calendar from a holidays payload of calendar.kuzyak.in."""
    if not isinstance(payload, dict):
        raise ProductionCalendarDataError('calendar payload is not an object')
    year_message = f'calendar payload is not for {year}'
    if payload.get('year') != year:
        raise ProductionCalendarDataError(year_message)
    non_working_days = _parse_days(payload, 'holidays', year) | _parse_days(
        payload,
        'transferredHolidays',
        year,
    )
    working_weekends = _parse_days(payload, 'workingWeekends', year)
    if not non_working_days and not working_weekends:
        empty_message = f'calendar has no data for {year}'
        raise ProductionCalendarDataError(empty_message)
    _validate_working_weekends(year, working_weekends, non_working_days)
    return YearCalendar(
        year=year,
        non_working_days=non_working_days,
        working_weekends=working_weekends,
    )


class HolidaysCalendarClient:
    """Fetch yearly working-day data from calendar.kuzyak.in."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        timeout_seconds: float | None = None,
        http_client_factory: Callable[..., httpx.AsyncClient] = (
            httpx.AsyncClient
        ),
    ) -> None:
        self._base_url = (
            base_url
            if base_url is not None
            else settings.PRODUCTION_CALENDAR_BASE_URL
        ).rstrip('/')
        self._timeout_seconds = float(
            timeout_seconds
            if timeout_seconds is not None
            else settings.PRODUCTION_CALENDAR_TIMEOUT_SECONDS,
        )
        self._http_client_factory = http_client_factory

    def fetch_year(
        self,
        year: int,
        *,
        timeout: float | None = None,
    ) -> YearCalendar:
        """Return the calendar of one year.

        Args:
            year: Calendar year to fetch.
            timeout: Upper bound for this request; the client's own timeout
                still applies when it is smaller.

        Raises:
            ProductionCalendarUnavailableError: If the API is not
                configured, is unreachable, or does not answer in time.
            ProductionCalendarDataError: If the API answers without
                usable data for this year.
        """
        if not self._base_url:
            raise ProductionCalendarUnavailableError(
                'production calendar API is not configured',
            )
        url = f'{self._base_url}/api/calendar/{year}/holidays'
        request_timeout = (
            self._timeout_seconds
            if timeout is None
            else min(self._timeout_seconds, timeout)
        )
        try:
            status, payload = _run_until_deadline(
                _exchange(
                    self._http_client_factory,
                    url,
                    self._timeout_seconds,
                    request_timeout,
                ),
                request_timeout,
            )
        except TimeoutError as error:
            deadline_message = f'calendar request to {url} missed its deadline'
            raise ProductionCalendarUnavailableError(
                deadline_message,
            ) from error
        if status != SUCCESS_CODE:
            raise _error_for_status(status, year)
        return year_calendar_from_payload(year, payload)


def _run_until_deadline(
    exchange: Coroutine[Any, Any, tuple[int, Any]],
    request_timeout: float,
) -> tuple[int, Any]:
    """Run one exchange under a deadline without joining leftover threads.

    asyncio.run waits for the loop's default executor on exit, so a slow
    name resolution would keep the caller waiting after the timeout. The
    loop is managed here instead: on timeout its tasks are cancelled and
    the loop closes without waiting, while the detached resolution thread
    finishes on its own. Every loop shares one bounded executor, so
    repeated stuck resolutions cannot grow the process thread count; the
    loop is closed with a throwaway executor so the shared one keeps
    accepting work.
    """
    loop = asyncio.new_event_loop()
    loop.set_default_executor(_DNS_EXECUTOR)
    try:
        return loop.run_until_complete(
            asyncio.wait_for(exchange, timeout=request_timeout),
        )
    finally:
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(
                asyncio.gather(*pending, return_exceptions=True),
            )
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        loop.close()


async def _exchange(
    http_client_factory: Callable[..., httpx.AsyncClient],
    url: str,
    client_timeout: float,
    request_timeout: float,
) -> tuple[int, Any]:
    """Fetch the response, letting the deadline cancel the whole exchange.

    Cancellation unwinds the async context managers, so a stalled response
    closes its socket at once instead of holding a thread until its own
    timeout expires.
    """
    try:
        async with (
            http_client_factory(timeout=client_timeout) as client,
            client.stream('GET', url, timeout=request_timeout) as response,
        ):
            if response.status_code != SUCCESS_CODE:
                return response.status_code, None
            return response.status_code, await _read_payload(response, url)
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        request_message = f'calendar request to {url} failed: {error}'
        raise ProductionCalendarUnavailableError(request_message) from error


def _error_for_status(status: int, year: int) -> ProductionCalendarError:
    message = f'calendar API answered {status} for {year}'
    if status >= SERVER_ERROR:
        return ProductionCalendarUnavailableError(message)
    return ProductionCalendarDataError(message)


async def _read_payload(response: httpx.Response, url: str) -> Any:
    """Read the body under the caller's deadline and size limit."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > PRODUCTION_CALENDAR_MAX_PAYLOAD_BYTES:
            too_large = f'calendar response from {url} is too large'
            raise ProductionCalendarDataError(too_large)
        chunks.append(chunk)
    try:
        return json.loads(b''.join(chunks))
    except ValueError as error:
        payload_message = f'calendar response from {url} is not JSON'
        raise ProductionCalendarDataError(payload_message) from error

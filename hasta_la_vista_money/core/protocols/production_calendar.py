"""Contract for calendars that answer which dates are working days."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from datetime import date


class ProductionCalendar(Protocol):
    """A source of truth for which calendar dates are working days."""

    def is_working_day(self, day: date) -> bool: ...

    def is_complete_on(self, day: date) -> bool:
        """Whether every non-working day of this date's year is known."""
        ...

    def prepare(self, first_day: date, last_day: date) -> None:
        """Load what is needed to answer for this period without I/O."""
        ...

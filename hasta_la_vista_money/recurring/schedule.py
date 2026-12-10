"""Calendar arithmetic of a recurring schedule.

The module only turns a rule plus a start date into dates: it reads no
models and writes nothing. Both the lazy materialisation of planned
operations and the form's preview call it, so one implementation decides
what the schedule means.

Two guarantees shape the arithmetic:

* the schedule is always computed from the start date, never from the
  previous occurrence, so a monthly rule anchored to the 31st stays
  anchored to the 31st after passing through February;
* a date is only moved when the roll rule asks for it, and any date a roll
  rule was applied to is tentative while the calendar cannot certify its
  year — an uncertified Thursday may still be a public holiday.
"""

from calendar import monthrange
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, timedelta

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.protocols.production_calendar import (
    ProductionCalendar,
)
from hasta_la_vista_money.recurring.models import (
    FrequencyUnit,
    RollRule,
    StopRule,
)


@dataclass(frozen=True, slots=True)
class Occurrence:
    """One date of a schedule, before and after the roll rule."""

    anchor_date: date
    due_date: date
    is_tentative: bool


def add_months(source: date, months: int) -> date:
    """Shift a date by whole months, keeping its day where the month allows.

    A day the target month does not have clamps to the month's last day:
    the 31st becomes the 30th of April and the 29th of February in a
    non-leap year. The clamp never moves the anchor the caller holds, so
    the next call from the original date still asks for the 31st.
    """
    month_index = source.month - constants.ONE + months
    year = source.year + month_index // constants.MONTHS_IN_YEAR
    month = month_index % constants.MONTHS_IN_YEAR + constants.ONE
    return source.replace(
        year=year,
        month=month,
        day=min(source.day, monthrange(year, month)[1]),
    )


def shift(
    start_date: date,
    steps: int,
    interval: int,
    frequency_unit: str,
) -> date:
    """Return the schedule date ``steps`` periods after ``start_date``."""
    if frequency_unit == FrequencyUnit.DAYS:
        return start_date + timedelta(days=interval * steps)
    if frequency_unit == FrequencyUnit.WEEKS:
        return start_date + timedelta(
            days=interval * steps * constants.RECURRING_WEEK_DAYS,
        )
    months = interval * steps
    if frequency_unit == FrequencyUnit.YEARS:
        months *= constants.MONTHS_IN_YEAR
    return add_months(start_date, months)


def roll_to_working_day(
    day: date,
    roll_rule: str,
    calendar: ProductionCalendar,
) -> tuple[date, bool]:
    """Apply the roll rule to one schedule date.

    Returns the date to plan on and whether it is tentative. A rule of
    none moves nothing and certifies nothing, so such a date is never
    tentative. With a rule in force the result is tentative while any date
    visited — the original, the skipped ones and the result — lies in a
    year the calendar cannot certify, because an uncertified working day
    may still turn out to be a public holiday.
    """
    if roll_rule == RollRule.NONE:
        return day, False
    step = timedelta(
        days=(
            constants.ONE if roll_rule == RollRule.FOLLOWING else -constants.ONE
        ),
    )
    visited = [day]
    rolled = day
    while not calendar.is_working_day(rolled):
        try:
            rolled += step
        except OverflowError:
            # The calendar claims every day up to the edge of the range is
            # non-working; the date cannot be certified any better than it
            # already is.
            return day, True
        visited.append(rolled)
    is_complete = all(
        calendar.is_complete_on(visited_day) for visited_day in visited
    )
    return rolled, not is_complete


def _keep(
    occurrence: Occurrence,
    *,
    not_before: date | None,
    before: date | None,
) -> bool:
    """Whether a computed date falls inside the requested day range."""
    if not_before is not None and occurrence.due_date < not_before:
        return False
    return before is None or occurrence.due_date < before


def _horizon(until: date, stop_rule: str, stop_date: date | None) -> date:
    """Where the schedule stops naming new dates."""
    if stop_rule == StopRule.UNTIL_DATE and stop_date is not None:
        return min(until, stop_date)
    return until


def occurrences(
    *,
    start_date: date,
    interval: int,
    frequency_unit: str,
    roll_rule: str,
    stop_rule: str,
    stop_date: date | None,
    repeat_count: int | None,
    until: date,
    calendar: ProductionCalendar,
    skip: Collection[date] | None = None,
    not_before: date | None = None,
    before: date | None = None,
    limit: int | None = None,
) -> list[Occurrence]:
    """Build the schedule from ``start_date`` up to ``until``.

    Every date from the start of the schedule is walked — past ones
    included — because a user who has been away for months must get the
    periods that already arrived, not a schedule that resumes from today.

    ``skip`` names schedule dates that already exist. They are dropped one
    by one, never as a prefix: a single future date that is already
    fulfilled or skipped must not hide the earlier dates still missing.
    The check happens before the roll rule runs, so a stored date is not
    computed again. Neither skipped nor filtered dates count toward
    ``limit``, so a limit always means “this many new dates”.

    ``not_before`` and ``before`` bound the resulting planned date: the
    first is how an edited rule plans only its new rhythm, the second is
    how a rule collects what already arrived, including a schedule date
    the roll rule moved into the past.

    The schedule ends at ``until``, at the stop date, after the allowed
    number of repetitions, or at ``limit`` occurrences — whichever comes
    first. The repetition counter counts every occurrence the schedule
    names, including the ones already planned, skipped or overdue.

    A step that would run past the last representable date ends the
    schedule instead of raising: the horizon itself is always reachable,
    so such a rule cannot produce anything the screen could show.
    """
    if interval < constants.RECURRING_INTERVAL_MIN:
        message = 'interval must be at least one period'
        raise ValueError(message)

    horizon = _horizon(until, stop_rule, stop_date)
    if roll_rule != RollRule.NONE:
        calendar.prepare(start_date, horizon)

    result: list[Occurrence] = []
    steps = constants.ZERO
    while True:
        if (
            stop_rule == StopRule.AFTER_COUNT
            and repeat_count is not None
            and steps >= repeat_count
        ):
            break
        if limit is not None and len(result) >= limit:
            break
        try:
            anchor_date = shift(start_date, steps, interval, frequency_unit)
        except (OverflowError, ValueError):
            break
        if anchor_date > horizon:
            break
        steps += constants.ONE
        if skip is not None and anchor_date in skip:
            continue
        due_date, is_tentative = roll_to_working_day(
            anchor_date,
            roll_rule,
            calendar,
        )
        occurrence = Occurrence(
            anchor_date=anchor_date,
            due_date=due_date,
            is_tentative=is_tentative,
        )
        if not _keep(occurrence, not_before=not_before, before=before):
            continue
        result.append(occurrence)
    return result

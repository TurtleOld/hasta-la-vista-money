"""Calendar arithmetic of a recurring schedule."""

from datetime import date
from typing import TYPE_CHECKING

from django.test import SimpleTestCase

from hasta_la_vista_money import constants
from hasta_la_vista_money.recurring import schedule
from hasta_la_vista_money.recurring.models import (
    FrequencyUnit,
    RollRule,
    StopRule,
)

if TYPE_CHECKING:
    from collections.abc import Iterable


class FixedCalendar:
    """A calendar with explicit holidays and an explicit completeness."""

    def __init__(
        self,
        *,
        holidays: 'Iterable[date]' = (),
        complete: bool = True,
    ) -> None:
        self.holidays = frozenset(holidays)
        self.is_complete = complete
        self.prepared: list[date] = []

    def is_working_day(self, day: date) -> bool:
        if day in self.holidays:
            return False
        return day.weekday() not in constants.WEEKEND_DAYS

    def is_complete_on(self, day: date) -> bool:
        del day
        return self.is_complete

    def prepare(self, first_day: date, last_day: date) -> None:
        del last_day
        self.prepared.append(first_day)


def _anchors(occurrences: 'list[schedule.Occurrence]') -> list[date]:
    return [occurrence.anchor_date for occurrence in occurrences]


def _build(
    start_date: date,
    until: date,
    *,
    interval: int = 1,
    frequency_unit: str = FrequencyUnit.MONTHS,
    roll_rule: str = RollRule.NONE,
    stop_rule: str = StopRule.NEVER,
    stop_date: date | None = None,
    repeat_count: int | None = None,
    calendar: FixedCalendar | None = None,
) -> 'list[schedule.Occurrence]':
    return schedule.occurrences(
        start_date=start_date,
        interval=interval,
        frequency_unit=frequency_unit,
        roll_rule=roll_rule,
        stop_rule=stop_rule,
        stop_date=stop_date,
        repeat_count=repeat_count,
        until=until,
        calendar=calendar or FixedCalendar(),
    )


class FrequencyTests(SimpleTestCase):
    """Four units, each with its own step."""

    def test_days_step(self) -> None:
        dates = _anchors(
            _build(
                date(2026, 1, 5),
                date(2026, 1, 20),
                interval=3,
                frequency_unit=FrequencyUnit.DAYS,
            ),
        )

        self.assertEqual(
            dates,
            [
                date(2026, 1, 5),
                date(2026, 1, 8),
                date(2026, 1, 11),
                date(2026, 1, 14),
                date(2026, 1, 17),
                date(2026, 1, 20),
            ],
        )

    def test_weeks_step(self) -> None:
        dates = _anchors(
            _build(
                date(2026, 1, 5),
                date(2026, 2, 3),
                interval=2,
                frequency_unit=FrequencyUnit.WEEKS,
            ),
        )

        self.assertEqual(
            dates,
            [date(2026, 1, 5), date(2026, 1, 19), date(2026, 2, 2)],
        )

    def test_months_step(self) -> None:
        dates = _anchors(
            _build(
                date(2026, 1, 11),
                date(2026, 4, 30),
                interval=1,
                frequency_unit=FrequencyUnit.MONTHS,
            ),
        )

        self.assertEqual(
            dates,
            [
                date(2026, 1, 11),
                date(2026, 2, 11),
                date(2026, 3, 11),
                date(2026, 4, 11),
            ],
        )

    def test_years_step(self) -> None:
        dates = _anchors(
            _build(
                date(2024, 3, 1),
                date(2027, 1, 1),
                interval=1,
                frequency_unit=FrequencyUnit.YEARS,
            ),
        )

        self.assertEqual(
            dates,
            [date(2024, 3, 1), date(2025, 3, 1), date(2026, 3, 1)],
        )


class AnchorDayTests(SimpleTestCase):
    """The schedule keeps its day of the month, not the last one it used."""

    def test_thirty_first_keeps_asking_for_the_thirty_first(self) -> None:
        dates = _anchors(
            _build(
                date(2026, 1, 31),
                date(2026, 6, 30),
            ),
        )

        self.assertEqual(
            dates,
            [
                date(2026, 1, 31),
                date(2026, 2, 28),
                date(2026, 3, 31),
                date(2026, 4, 30),
                date(2026, 5, 31),
                date(2026, 6, 30),
            ],
        )

    def test_leap_day_returns_in_a_leap_year(self) -> None:
        dates = _anchors(
            _build(
                date(2024, 2, 29),
                date(2029, 1, 1),
                frequency_unit=FrequencyUnit.YEARS,
            ),
        )

        self.assertEqual(
            dates,
            [
                date(2024, 2, 29),
                date(2025, 2, 28),
                date(2026, 2, 28),
                date(2027, 2, 28),
                date(2028, 2, 29),
            ],
        )

    def test_short_month_clamps_without_moving_the_anchor(self) -> None:
        self.assertEqual(
            schedule.add_months(date(2026, 1, 31), 1),
            date(2026, 2, 28),
        )
        self.assertEqual(
            schedule.add_months(date(2026, 1, 31), 2),
            date(2026, 3, 31),
        )
        self.assertEqual(
            schedule.add_months(date(2026, 1, 29), 12),
            date(2027, 1, 29),
        )


class RollRuleTests(SimpleTestCase):
    """Three roll rules over weekends and holidays."""

    def test_no_roll_keeps_the_weekend_date(self) -> None:
        occurrence = _build(date(2026, 12, 20), date(2026, 12, 31))[0]

        self.assertEqual(occurrence.due_date, date(2026, 12, 20))
        self.assertFalse(occurrence.is_tentative)

    def test_preceding_roll_steps_back_to_friday(self) -> None:
        occurrence = _build(
            date(2026, 12, 20),
            date(2026, 12, 31),
            roll_rule=RollRule.PRECEDING,
        )[0]

        self.assertEqual(occurrence.anchor_date, date(2026, 12, 20))
        self.assertEqual(occurrence.due_date, date(2026, 12, 18))

    def test_following_roll_steps_to_monday(self) -> None:
        occurrence = _build(
            date(2026, 12, 20),
            date(2026, 12, 31),
            roll_rule=RollRule.FOLLOWING,
        )[0]

        self.assertEqual(occurrence.due_date, date(2026, 12, 21))

    def test_roll_skips_a_holiday(self) -> None:
        occurrences = _build(
            date(2026, 12, 20),
            date(2026, 12, 31),
            roll_rule=RollRule.PRECEDING,
            calendar=FixedCalendar(holidays=[date(2026, 12, 18)]),
        )

        self.assertEqual(occurrences[0].due_date, date(2026, 12, 17))

    def test_roll_on_a_working_day_changes_nothing(self) -> None:
        occurrence = _build(
            date(2026, 12, 18),
            date(2026, 12, 31),
            roll_rule=RollRule.FOLLOWING,
        )[0]

        self.assertEqual(occurrence.due_date, date(2026, 12, 18))
        self.assertFalse(occurrence.is_tentative)

    def test_incomplete_calendar_marks_the_moved_date_tentative(self) -> None:
        occurrence = _build(
            date(2026, 12, 20),
            date(2026, 12, 31),
            roll_rule=RollRule.FOLLOWING,
            calendar=FixedCalendar(complete=False),
        )[0]

        self.assertEqual(occurrence.due_date, date(2026, 12, 21))
        self.assertTrue(occurrence.is_tentative)

    def test_uncertified_working_day_is_tentative(self) -> None:
        occurrence = _build(
            date(2026, 12, 18),
            date(2026, 12, 31),
            roll_rule=RollRule.FOLLOWING,
            calendar=FixedCalendar(complete=False),
        )[0]

        self.assertEqual(occurrence.due_date, date(2026, 12, 18))
        self.assertTrue(occurrence.is_tentative)

    def test_date_without_a_roll_rule_is_never_tentative(self) -> None:
        occurrence = _build(
            date(2026, 12, 18),
            date(2026, 12, 31),
            calendar=FixedCalendar(complete=False),
        )[0]

        self.assertFalse(occurrence.is_tentative)

    def test_roll_near_the_last_date_keeps_the_date(self) -> None:
        calendar = FixedCalendar(holidays=[date.max])

        due_date, is_tentative = schedule.roll_to_working_day(
            date.max,
            RollRule.FOLLOWING,
            calendar,
        )

        self.assertEqual(due_date, date.max)
        self.assertTrue(is_tentative)


class StopRuleTests(SimpleTestCase):
    """The schedule ends when the rule says it does."""

    def test_until_date_stops_the_schedule(self) -> None:
        dates = _anchors(
            _build(
                date(2026, 1, 31),
                date(2026, 12, 31),
                stop_rule=StopRule.UNTIL_DATE,
                stop_date=date(2026, 4, 15),
            ),
        )

        self.assertEqual(
            dates,
            [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)],
        )

    def test_after_count_stops_the_schedule(self) -> None:
        dates = _anchors(
            _build(
                date(2026, 1, 11),
                date(2026, 12, 31),
                stop_rule=StopRule.AFTER_COUNT,
                repeat_count=3,
            ),
        )

        self.assertEqual(
            dates,
            [date(2026, 1, 11), date(2026, 2, 11), date(2026, 3, 11)],
        )

    def test_until_date_narrower_than_the_horizon_wins(self) -> None:
        dates = _anchors(
            _build(
                date(2026, 1, 11),
                date(2026, 3, 1),
                stop_rule=StopRule.UNTIL_DATE,
                stop_date=date(2026, 12, 31),
            ),
        )

        self.assertEqual(
            dates,
            [date(2026, 1, 11), date(2026, 2, 11)],
        )


class PrepareTests(SimpleTestCase):
    """The calendar is only warmed up when a rule can ask it questions."""

    def test_no_roll_rule_does_not_touch_the_calendar(self) -> None:
        calendar = FixedCalendar()

        _build(date(2026, 1, 11), date(2026, 12, 31), calendar=calendar)

        self.assertEqual(calendar.prepared, [])

    def test_a_roll_rule_warms_the_calendar_up(self) -> None:
        calendar = FixedCalendar()

        _build(
            date(2026, 1, 11),
            date(2026, 12, 31),
            roll_rule=RollRule.FOLLOWING,
            calendar=calendar,
        )

        self.assertEqual(calendar.prepared, [date(2026, 1, 11)])


class OverflowTests(SimpleTestCase):
    """A step past the last representable date ends the schedule."""

    def test_day_step_past_the_last_date(self) -> None:
        dates = _anchors(
            _build(
                date.max.replace(day=30),
                date.max,
                interval=2,
                frequency_unit=FrequencyUnit.DAYS,
            ),
        )

        self.assertEqual(dates, [date.max.replace(day=30)])

    def test_month_step_past_the_last_date(self) -> None:
        dates = _anchors(
            _build(
                date(9999, 11, 30),
                date.max,
                interval=2,
                frequency_unit=FrequencyUnit.MONTHS,
            ),
        )

        self.assertEqual(dates, [date(9999, 11, 30)])

    def test_year_step_past_the_last_date(self) -> None:
        dates = _anchors(
            _build(
                date(9998, 6, 1),
                date.max,
                interval=2,
                frequency_unit=FrequencyUnit.YEARS,
            ),
        )

        self.assertEqual(dates, [date(9998, 6, 1)])


class LimitsTests(SimpleTestCase):
    """Guards that keep a schedule finite and readable."""

    def test_interval_below_one_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            _build(
                date(2026, 1, 11),
                date(2026, 12, 31),
                interval=0,
            )

    def test_skip_drops_stored_dates_one_by_one(self) -> None:
        occurrences = schedule.occurrences(
            start_date=date(2026, 1, 11),
            interval=1,
            frequency_unit=FrequencyUnit.MONTHS,
            roll_rule=RollRule.NONE,
            stop_rule=StopRule.NEVER,
            stop_date=None,
            repeat_count=None,
            until=date(2026, 5, 1),
            calendar=FixedCalendar(),
            skip={date(2026, 1, 11), date(2026, 3, 11)},
        )

        self.assertEqual(
            _anchors(occurrences),
            [date(2026, 2, 11), date(2026, 4, 11)],
        )

    def test_skip_does_not_hide_earlier_missing_dates(self) -> None:
        occurrences = schedule.occurrences(
            start_date=date(2026, 1, 11),
            interval=1,
            frequency_unit=FrequencyUnit.MONTHS,
            roll_rule=RollRule.NONE,
            stop_rule=StopRule.NEVER,
            stop_date=None,
            repeat_count=None,
            until=date(2026, 5, 1),
            calendar=FixedCalendar(),
            skip={date(2026, 4, 11)},
        )

        self.assertEqual(
            _anchors(occurrences),
            [
                date(2026, 1, 11),
                date(2026, 2, 11),
                date(2026, 3, 11),
            ],
        )

    def test_not_before_drops_earlier_planned_dates(self) -> None:
        occurrences = schedule.occurrences(
            start_date=date(2026, 1, 11),
            interval=1,
            frequency_unit=FrequencyUnit.MONTHS,
            roll_rule=RollRule.NONE,
            stop_rule=StopRule.NEVER,
            stop_date=None,
            repeat_count=None,
            until=date(2026, 5, 1),
            calendar=FixedCalendar(),
            not_before=date(2026, 3, 11),
        )

        self.assertEqual(
            _anchors(occurrences),
            [date(2026, 3, 11), date(2026, 4, 11)],
        )

    def test_limit_caps_the_result(self) -> None:
        occurrences = schedule.occurrences(
            start_date=date(2026, 1, 11),
            interval=1,
            frequency_unit=FrequencyUnit.DAYS,
            roll_rule=RollRule.NONE,
            stop_rule=StopRule.NEVER,
            stop_date=None,
            repeat_count=None,
            until=date(2026, 12, 31),
            calendar=FixedCalendar(),
            limit=5,
        )

        self.assertEqual(len(occurrences), 5)

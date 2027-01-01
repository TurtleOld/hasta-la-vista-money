from datetime import date
from decimal import Decimal

from django.test import SimpleTestCase

from hasta_la_vista_money.budget.services.pace import (
    daily_allowance,
    elapsed_month_percent,
    is_burn_rate_exceeded,
    remaining_days_in_month,
)


class PaceFunctionsTest(SimpleTestCase):
    def test_remaining_days_include_today_and_last_day(self) -> None:
        period = date(2026, 2, 1)

        self.assertEqual(
            remaining_days_in_month(period, date(2026, 2, 1)),
            28,
        )
        self.assertEqual(
            remaining_days_in_month(period, date(2026, 2, 10)),
            19,
        )
        self.assertEqual(
            remaining_days_in_month(period, date(2026, 2, 28)),
            1,
        )

    def test_remaining_days_are_zero_for_other_month(self) -> None:
        period = date(2026, 2, 1)

        self.assertEqual(
            remaining_days_in_month(period, date(2026, 3, 1)),
            0,
        )
        self.assertEqual(
            remaining_days_in_month(period, date(2026, 1, 28)),
            0,
        )

    def test_elapsed_month_percent(self) -> None:
        value = elapsed_month_percent(
            date(2026, 2, 1),
            date(2026, 2, 10),
        )

        self.assertEqual(value, Decimal('35.71428571428571428571428571'))

    def test_daily_allowance_rounds_half_up(self) -> None:
        self.assertEqual(
            daily_allowance(Decimal('300.00'), 19),
            Decimal('15.79'),
        )
        self.assertEqual(
            daily_allowance(Decimal('100.00'), 3),
            Decimal('33.33'),
        )

    def test_daily_allowance_returns_none_without_remaining(self) -> None:
        self.assertIsNone(daily_allowance(Decimal('100.00'), 0))
        self.assertIsNone(daily_allowance(Decimal('100.00'), -1))
        self.assertIsNone(daily_allowance(Decimal('0.00'), 10))
        self.assertIsNone(daily_allowance(Decimal('-5.00'), 10))

    def test_burn_rate_exceeded_formula(self) -> None:
        period = date(2026, 9, 1)

        self.assertTrue(
            is_burn_rate_exceeded(
                period,
                date(2026, 9, 6),
                Decimal(55),
                80,
            ),
        )
        self.assertFalse(
            is_burn_rate_exceeded(
                period,
                date(2026, 9, 5),
                Decimal(55),
                80,
            ),
        )
        self.assertFalse(
            is_burn_rate_exceeded(
                period,
                date(2026, 9, 6),
                Decimal('49.99'),
                80,
            ),
        )
        self.assertFalse(
            is_burn_rate_exceeded(
                period,
                date(2026, 9, 6),
                Decimal(80),
                80,
            ),
        )
        self.assertFalse(
            is_burn_rate_exceeded(
                period,
                date(2026, 10, 6),
                Decimal(55),
                80,
            ),
        )

    def test_burn_rate_skips_mandatory_categories(self) -> None:
        self.assertFalse(
            is_burn_rate_exceeded(
                date(2026, 9, 1),
                date(2026, 9, 6),
                Decimal(55),
                80,
                is_mandatory=True,
            ),
        )

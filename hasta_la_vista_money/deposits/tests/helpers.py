"""Test helpers for deposits tests."""

from datetime import date
from unittest.mock import patch

from django.test import SimpleTestCase

# Deposits fixtures use 2026 term dates; freeze just before their
# 2026-12-31 maturity boundary so term state stays ACTIVE year-round.
FROZEN_TODAY = date(2026, 12, 30)


def freeze_today(
    test_case: SimpleTestCase,
    today: date = FROZEN_TODAY,
) -> None:
    patcher = patch(
        'django.utils.timezone.localdate',
        return_value=today,
    )
    patcher.start()
    test_case.addCleanup(patcher.stop)

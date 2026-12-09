"""Two readers may materialise the same schedule at the same moment."""

import threading
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from django.db import connections
from django.test import TransactionTestCase

from hasta_la_vista_money.finance_account.factories import AccountFactory
from hasta_la_vista_money.recurring.models import (
    FrequencyUnit,
    PlannedOperation,
    RollRule,
    StopRule,
)
from hasta_la_vista_money.recurring.repositories import (
    PlannedOperationRepository,
    RecurringOperationRepository,
)
from hasta_la_vista_money.recurring.services import RecurringOperationService
from hasta_la_vista_money.transactions.models import Category, TransactionType
from hasta_la_vista_money.users.factories import UserFactory

from .test_schedule import FixedCalendar

if TYPE_CHECKING:
    from hasta_la_vista_money.recurring.models import RecurringOperation

TODAY = date(2026, 12, 9)
THREADS = 2


class ConcurrentGenerationTests(TransactionTestCase):
    """The unique constraint, not a lock, keeps the schedule honest."""

    def setUp(self) -> None:
        self.user = UserFactory.create()
        self.account = AccountFactory.create(user=self.user)
        service = RecurringOperationService(
            recurring_repository=RecurringOperationRepository(),
            planned_repository=PlannedOperationRepository(),
            calendar=FixedCalendar(),
        )
        self.operation: RecurringOperation = service.create(
            self.user,
            {
                'name': 'Интернет',
                'type': TransactionType.EXPENSE,
                'amount': Decimal('100.00'),
                'account': self.account,
                'category': Category.objects.create(
                    user=self.user,
                    name='Связь',
                    type=TransactionType.EXPENSE,
                ),
                'comment': '',
                'start_date': date(2026, 4, 9),
                'interval': 1,
                'frequency_unit': FrequencyUnit.MONTHS,
                'roll_rule': RollRule.NONE,
                'stop_rule': StopRule.NEVER,
                'stop_date': None,
                'repeat_count': None,
            },
        )

    def test_parallel_generation_creates_no_duplicates(self) -> None:
        barrier = threading.Barrier(THREADS)
        errors: list[BaseException] = []

        def generate() -> None:
            try:
                barrier.wait(timeout=10)
                RecurringOperationService(
                    recurring_repository=RecurringOperationRepository(),
                    planned_repository=PlannedOperationRepository(),
                    calendar=FixedCalendar(),
                ).ensure_planned(self.operation, TODAY)
            except BaseException as error:
                errors.append(error)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=generate) for _ in range(THREADS)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.assertEqual(errors, [])
        self.assertEqual(
            PlannedOperation.objects.filter(
                recurring=self.operation,
            ).count(),
            15,
        )

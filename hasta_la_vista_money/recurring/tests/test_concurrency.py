"""Two readers may materialise the same schedule at the same moment."""

import threading
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from django.db import connections
from django.test import TransactionTestCase
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.finance_account.factories import AccountFactory
from hasta_la_vista_money.recurring.models import (
    FrequencyUnit,
    PlannedOperation,
    PlannedOperationStatus,
    RollRule,
    StopRule,
)
from hasta_la_vista_money.recurring.repositories import (
    PlannedOperationRepository,
    RecurringOperationRepository,
)
from hasta_la_vista_money.recurring.services import RecurringOperationService
from hasta_la_vista_money.recurring.services.planned_operation_actions import (
    PlannedOperationActionService,
)
from hasta_la_vista_money.transactions.commands import (
    UpdateTransactionCommand,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory

from .test_schedule import FixedCalendar

if TYPE_CHECKING:
    from hasta_la_vista_money.recurring.models import RecurringOperation

TODAY = date(2026, 12, 9)
THREADS = 2
PLANNED_DATES_NEEDED = 2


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


class ConcurrentPlannedActionTests(TransactionTestCase):
    """A second click or request must not move money twice."""

    def setUp(self) -> None:
        self.user = UserFactory.create()
        self.account = AccountFactory.create(
            user=self.user,
            balance=Decimal('1000.00'),
        )
        self.category = Category.objects.create(
            user=self.user,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        service = RecurringOperationService(
            recurring_repository=RecurringOperationRepository(),
            planned_repository=PlannedOperationRepository(),
            calendar=FixedCalendar(),
        )
        operation = service.create(
            self.user,
            {
                'name': 'Интернет',
                'type': TransactionType.EXPENSE,
                'amount': Decimal('600.00'),
                'account': self.account,
                'category': self.category,
                'comment': '',
                'start_date': date(2026, 12, 9),
                'interval': 1,
                'frequency_unit': FrequencyUnit.MONTHS,
                'roll_rule': RollRule.NONE,
                'stop_rule': StopRule.NEVER,
                'stop_date': None,
                'repeat_count': None,
            },
        )
        service.ensure_planned(operation, TODAY)
        self.schedule_service = service
        self.operation = operation
        planned = list(
            PlannedOperation.objects.filter(recurring=operation).order_by('pk'),
        )
        if len(planned) < PLANNED_DATES_NEEDED:
            self.fail('плановые операции не сгенерированы')
        self.planned = planned[0]
        self.second = planned[1]

    def _service(self) -> PlannedOperationActionService:
        return PlannedOperationActionService(
            planned_repository=PlannedOperationRepository(),
            transaction_service=(
                ApplicationContainer().transactions.transaction_service()
            ),
        )

    def _values(self) -> dict[str, object]:
        return {
            'amount': Decimal('600.00'),
            'date': TODAY,
            'account': self.account,
            'category': self.category,
            'description': 'Интернет',
        }

    def _run_in_threads(
        self,
        targets: Callable[[], None] | list[Callable[[], None]],
    ) -> list[BaseException]:
        actions = targets if isinstance(targets, list) else [targets] * THREADS
        barrier = threading.Barrier(len(actions))
        errors: list[BaseException] = []

        def wrapped(action: Callable[[], None]) -> None:
            try:
                barrier.wait(timeout=10)
                action()
            except BaseException as error:
                errors.append(error)
            finally:
                connections.close_all()

        threads = [
            threading.Thread(target=wrapped, args=(action,))
            for action in actions
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        return errors

    def test_parallel_confirm_creates_exactly_one_transaction(self) -> None:
        def confirm() -> None:
            self._service().confirm(
                self.user,
                self.planned.pk,
                self._values(),
            )

        errors = self._run_in_threads(confirm)

        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(len(errors), 1)
        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.FULFILLED)

    def test_linking_while_the_amount_is_edited_does_not_deadlock(self) -> None:
        """One request links the movement, the other edits it.

        Locking the movement's account inside the link would leave each
        request holding what the other waits for; the test fails with a
        database deadlock error when that happens.
        """
        transaction = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.category,
            amount=Decimal('600.00'),
            date=timezone.now(),
            type=TransactionType.EXPENSE,
        )

        def link_movement() -> None:
            self._service().link(self.user, self.planned.pk, transaction.pk)

        def edit_amount() -> None:
            movement = Transaction.objects.get(pk=transaction.pk)
            ApplicationContainer().transactions.transaction_service().update_transaction(
                UpdateTransactionCommand(
                    user=self.user,
                    transaction_obj=movement,
                    account=self.account,
                    category=self.category,
                    amount=Decimal('700.00'),
                    transaction_date=TODAY,
                    type_value=TransactionType.EXPENSE,
                ),
            )

        errors = self._run_in_threads([link_movement, edit_amount])

        self.assertEqual(errors, [])
        self.planned.refresh_from_db()
        transaction.refresh_from_db()
        self.assertEqual(self.planned.transaction_id, transaction.pk)
        self.assertEqual(transaction.amount, Decimal('700.00'))

    def test_parallel_link_keeps_the_pair_one_to_one(self) -> None:
        transaction = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.category,
            amount=Decimal('600.00'),
            date=timezone.now(),
            type=TransactionType.EXPENSE,
        )
        pending = [self.planned, self.second]
        claim = threading.Lock()

        def link_pair() -> None:
            with claim:
                planned = pending.pop()
            self._service().link(self.user, planned.pk, transaction.pk)

        errors = self._run_in_threads(link_pair)

        self.assertEqual(
            PlannedOperation.objects.filter(transaction=transaction).count(),
            1,
        )
        self.assertEqual(len(errors), 1)

    def test_confirming_while_the_schedule_is_paused_keeps_the_date(
        self,
    ) -> None:
        """A confirmation and a pause of its schedule do not undo each other.

        The pause locks the schedule and then drops the dates it no longer
        promises; the confirmation locks one of those dates and then the
        balance of its account. Locking the account along with the schedule
        would leave each request holding what the other waits for, and a
        drop that read the dates before the confirmation closed one would
        take a confirmed date — and its movement — out of the history.
        """

        def confirm() -> None:
            self._service().confirm(self.user, self.planned.pk, self._values())

        def pause() -> None:
            self.schedule_service.pause(self.operation, TODAY)

        errors = self._run_in_threads([confirm, pause])

        deadlocks = [
            error for error in errors if 'deadlock' in str(error).lower()
        ]
        self.assertEqual(deadlocks, [])
        self.assertEqual(
            Transaction.objects.count(),
            PlannedOperation.objects.filter(
                transaction__isnull=False,
            ).count(),
        )

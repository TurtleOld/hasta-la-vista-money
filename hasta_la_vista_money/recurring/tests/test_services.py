"""Materialisation and summaries of recurring operations."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any, ClassVar
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.factories import AccountFactory
from hasta_la_vista_money.recurring import schedule
from hasta_la_vista_money.recurring.models import (
    FrequencyUnit,
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
    RecurringOperationStatus,
    RollRule,
    StopRule,
)
from hasta_la_vista_money.recurring.repositories import (
    PlannedOperationRepository,
    RecurringOperationRepository,
)
from hasta_la_vista_money.recurring.services import (
    RecurringOperationService,
    horizon_end,
)
from hasta_la_vista_money.transactions.models import Category, TransactionType
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User

from .test_schedule import FixedCalendar

TODAY = date(2026, 12, 9)


def _atomic_depth() -> int:
    """How many transactions are open here; one is the test's own."""
    return len(connection.atomic_blocks)


class AtomicAwareCalendar:
    """A calendar that records where a year would have to be loaded."""

    def __init__(self, holidays: 'tuple[date, ...]' = ()) -> None:
        self.holidays = frozenset(holidays)
        self.prepared_years: set[int] = set()
        self.loads: list[tuple[int, int]] = []
        self.fetches: list[tuple[int, int]] = []

    def prepare(self, first_day: date, last_day: date) -> None:
        for year in range(first_day.year, last_day.year + 1):
            if year in self.prepared_years:
                continue
            self.loads.append((year, _atomic_depth()))
            self.prepared_years.add(year)

    def is_working_day(self, day: date) -> bool:
        if day.year not in self.prepared_years:
            self.fetches.append((day.year, _atomic_depth()))
            self.prepared_years.add(day.year)
        if day in self.holidays:
            return False
        return day.weekday() not in constants.WEEKEND_DAYS

    def is_complete_on(self, day: date) -> bool:
        del day
        return True


class ArrivingCalendar:
    """A calendar whose official data arrives after the plan was made."""

    def __init__(self) -> None:
        self.knows_holidays = False
        self.published = False
        self.holidays = frozenset({date(2027, 1, 1)})

    def prepare(self, first_day: date, last_day: date) -> None:
        del first_day, last_day

    def is_working_day(self, day: date) -> bool:
        if self.knows_holidays and day in self.holidays:
            return False
        return day.weekday() not in constants.WEEKEND_DAYS

    def is_complete_on(self, day: date) -> bool:
        del day
        return self.published


class RecurringServiceTestCase(TestCase):
    """A service wired to real repositories and a fixed calendar."""

    user: ClassVar[User]
    expense_category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()
        cls.expense_category = Category.objects.create(
            user=cls.user,
            name='Связь',
            type=TransactionType.EXPENSE,
        )

    def setUp(self) -> None:
        self.account = AccountFactory.create(
            user=self.user,
            balance=Decimal('1000.00'),
        )
        self.service = self.make_service()

    def make_service(
        self,
        calendar: (
            FixedCalendar | AtomicAwareCalendar | ArrivingCalendar | None
        ) = None,
    ) -> RecurringOperationService:
        return RecurringOperationService(
            recurring_repository=RecurringOperationRepository(),
            planned_repository=PlannedOperationRepository(),
            calendar=calendar or FixedCalendar(),
        )

    def make_operation(
        self,
        *,
        owner: 'User | None' = None,
        start_date: date = date(2026, 4, 9),
        interval: int = 1,
        frequency_unit: str = FrequencyUnit.MONTHS,
        roll_rule: str = RollRule.NONE,
        stop_rule: str = StopRule.NEVER,
        stop_date: date | None = None,
        repeat_count: int | None = None,
        operation_type: str = TransactionType.EXPENSE,
        amount: str = '100.00',
        account: Any = None,
    ) -> RecurringOperation:
        category = self.expense_category
        if operation_type == TransactionType.INCOME:
            category = Category.objects.create(
                user=owner or self.user,
                name='Зарплата',
                type=TransactionType.INCOME,
            )
        return self.service.create(
            owner or self.user,
            {
                'name': 'Интернет',
                'type': operation_type,
                'amount': Decimal(amount),
                'account': account or self.account,
                'category': category,
                'comment': '',
                'start_date': start_date,
                'interval': interval,
                'frequency_unit': frequency_unit,
                'roll_rule': roll_rule,
                'stop_rule': stop_rule,
                'stop_date': stop_date,
                'repeat_count': repeat_count,
            },
        )

    def board(self, **kwargs: Any) -> Any:
        statuses = kwargs.pop('statuses', (PlannedOperationStatus.EXPECTED,))
        return self.service.build_board(
            users=kwargs.pop('users', [self.user]),
            statuses=statuses,
            rule_status=kwargs.pop('rule_status', None),
            today=kwargs.pop('today', TODAY),
        )

    def edit(
        self,
        operation: RecurringOperation,
        *,
        as_of: date | None = None,
        **overrides: Any,
    ) -> None:
        """Apply edited terms the way the form would, then reload the rule."""
        values: dict[str, Any] = {
            'name': operation.name,
            'amount': operation.amount,
            'account': operation.account,
            'category': operation.category,
            'comment': operation.comment,
            'interval': operation.interval,
            'frequency_unit': operation.frequency_unit,
            'roll_rule': operation.roll_rule,
            'stop_rule': operation.stop_rule,
            'stop_date': operation.stop_date,
            'repeat_count': operation.repeat_count,
        }
        values.update(overrides)
        self.service.update(operation, values, as_of or TODAY)
        operation.refresh_from_db()

    def future(self, operation: RecurringOperation) -> Any:
        return operation.planned_operations.filter(due_date__gte=TODAY)

    def anchors(self, operation: RecurringOperation) -> list[date]:
        return list(
            self.future(operation)
            .order_by('due_date')
            .values_list('anchor_date', flat=True),
        )


class LazyGenerationTests(RecurringServiceTestCase):
    """Dates appear on read, including the ones long past."""

    def test_eight_missed_months_are_restored_as_expected(self) -> None:
        self.make_operation(start_date=date(2026, 4, 9))

        self.board()

        planned = PlannedOperation.objects.filter(
            recurring__user=self.user,
        )
        self.assertEqual(planned.count(), 15)
        self.assertEqual(
            set(planned.values_list('status', flat=True)),
            {PlannedOperationStatus.EXPECTED},
        )
        first = planned.order_by('anchor_date').first()
        last = planned.order_by('anchor_date').last()
        if first is None or last is None:
            self.fail('ни одна плановая дата не создана')
        self.assertEqual(first.anchor_date, date(2026, 4, 9))
        self.assertEqual(last.anchor_date, date(2027, 6, 9))

    def test_repeated_generation_creates_no_duplicates(self) -> None:
        self.make_operation()

        self.board()
        first = PlannedOperation.objects.count()
        self.board()

        self.assertEqual(PlannedOperation.objects.count(), first)

    def test_generation_starts_after_the_stored_date(self) -> None:
        operation = self.make_operation()
        self.service.ensure_planned(operation, TODAY)
        self.assertEqual(PlannedOperation.objects.count(), 15)

        self.service.ensure_planned(operation, date(2027, 6, 9))

        self.assertEqual(PlannedOperation.objects.count(), 21)

    def test_after_count_limits_every_generated_date(self) -> None:
        self.make_operation(
            stop_rule=StopRule.AFTER_COUNT,
            repeat_count=3,
        )

        self.board()

        self.assertEqual(PlannedOperation.objects.count(), 3)

    def test_until_date_limits_every_generated_date(self) -> None:
        self.make_operation(
            stop_rule=StopRule.UNTIL_DATE,
            stop_date=date(2026, 6, 30),
        )

        self.board()

        self.assertEqual(PlannedOperation.objects.count(), 3)

    def test_dates_roll_by_the_production_calendar(self) -> None:
        calendar = FixedCalendar(holidays=[date(2026, 12, 18)])
        service = self.make_service(calendar)
        operation = service.create(
            self.user,
            {
                'name': 'Зарплата',
                'type': TransactionType.INCOME,
                'amount': Decimal('100.00'),
                'account': self.account,
                'category': Category.objects.create(
                    user=self.user,
                    name='Зарплата',
                    type=TransactionType.INCOME,
                ),
                'comment': '',
                'start_date': date(2026, 12, 20),
                'interval': 1,
                'frequency_unit': FrequencyUnit.MONTHS,
                'roll_rule': RollRule.PRECEDING,
                'stop_rule': StopRule.NEVER,
                'stop_date': None,
                'repeat_count': None,
            },
        )

        service.ensure_planned(operation, TODAY)

        first = operation.planned_operations.order_by('anchor_date').first()
        if first is None:
            self.fail('ни одна плановая дата не создана')
        self.assertEqual(first.anchor_date, date(2026, 12, 20))
        self.assertEqual(first.due_date, date(2026, 12, 17))
        self.assertFalse(first.is_tentative)

    def test_incomplete_calendar_marks_the_date_tentative(self) -> None:
        service = self.make_service(FixedCalendar(complete=False))
        operation = service.create(
            self.user,
            {
                'name': 'Зарплата',
                'type': TransactionType.INCOME,
                'amount': Decimal('100.00'),
                'account': self.account,
                'category': Category.objects.create(
                    user=self.user,
                    name='Зарплата',
                    type=TransactionType.INCOME,
                ),
                'comment': '',
                'start_date': date(2026, 12, 20),
                'interval': 1,
                'frequency_unit': FrequencyUnit.MONTHS,
                'roll_rule': RollRule.FOLLOWING,
                'stop_rule': StopRule.NEVER,
                'stop_date': None,
                'repeat_count': None,
            },
        )

        service.ensure_planned(operation, TODAY)

        first = operation.planned_operations.order_by('anchor_date').first()
        if first is None:
            self.fail('ни одна плановая дата не создана')
        self.assertTrue(first.is_tentative)

    def test_creating_a_schedule_leaves_the_balance_alone(self) -> None:
        self.make_operation()

        self.board()

        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.00'))


class BoardSummaryTests(RecurringServiceTestCase):
    """The screen shows overdue dates first and never mixes currencies."""

    def test_overdue_group_comes_first(self) -> None:
        self.make_operation(start_date=date(2026, 4, 9))

        board = self.board()

        self.assertTrue(board.groups)
        self.assertTrue(board.groups[0].is_overdue)
        self.assertEqual(len(board.groups[0].rows), 8)

    def test_overdue_totals_are_summed_per_currency(self) -> None:
        usd_account = AccountFactory.create(
            user=self.user,
            currency='USD',
            balance=Decimal('100.00'),
        )
        self.make_operation(start_date=date(2026, 4, 9))
        self.make_operation(
            start_date=date(2026, 4, 9),
            amount='50.00',
            account=usd_account,
        )

        board = self.board()

        totals = {total.currency: total.amount for total in board.overdue}
        self.assertEqual(
            totals,
            {'RUB': Decimal('800.00'), 'USD': Decimal('400.00')},
        )

    def test_upcoming_month_splits_expenses_and_incomes(self) -> None:
        self.make_operation(start_date=date(2026, 12, 1))
        self.make_operation(
            start_date=date(2026, 12, 15),
            operation_type=TransactionType.INCOME,
            amount='900.00',
        )

        board = self.board()

        self.assertEqual(
            [(item.currency, item.amount) for item in board.upcoming_expenses],
            [('RUB', Decimal('100.00'))],
        )
        self.assertEqual(
            [(item.currency, item.amount) for item in board.upcoming_incomes],
            [('RUB', Decimal('900.00'))],
        )

    def test_rule_filter_hides_paused_schedules(self) -> None:
        operation = self.make_operation()
        operation.status = RecurringOperationStatus.PAUSED
        operation.save(update_fields=['status'])

        board = self.board(rule_status='active')

        self.assertEqual(board.visible_rules, [])
        self.assertEqual(board.active_rules, 0)

    def test_the_waiting_screen_reads_the_planned_rows_once(self) -> None:
        self.make_operation(start_date=date(2026, 4, 9))
        self.board()

        with CaptureQueriesContext(connection) as queries:
            self.board()

        row_selects = [
            query['sql']
            for query in queries.captured_queries
            if query['sql'].startswith(
                'SELECT "recurring_plannedoperation"."id"',
            )
        ]
        self.assertEqual(len(row_selects), 1, '\n\n'.join(row_selects))


class PreviewTests(RecurringServiceTestCase):
    """The form preview computes the same schedule the screen would."""

    def test_preview_returns_five_next_dates(self) -> None:
        occurrences = self.service.preview(
            {
                'start_date': date(2026, 12, 9),
                'interval': 1,
                'frequency_unit': FrequencyUnit.MONTHS,
                'roll_rule': RollRule.NONE,
                'stop_rule': StopRule.NEVER,
                'stop_date': None,
                'repeat_count': None,
            },
            TODAY,
        )

        self.assertEqual(len(occurrences), 5)
        self.assertEqual(
            [occurrence.due_date for occurrence in occurrences],
            [
                date(2026, 12, 9),
                date(2027, 1, 9),
                date(2027, 2, 9),
                date(2027, 3, 9),
                date(2027, 4, 9),
            ],
        )

    def test_preview_skips_dates_before_today(self) -> None:
        occurrences = self.service.preview(
            {
                'start_date': date(2026, 10, 9),
                'interval': 1,
                'frequency_unit': FrequencyUnit.MONTHS,
                'roll_rule': RollRule.NONE,
                'stop_rule': StopRule.NEVER,
                'stop_date': None,
                'repeat_count': None,
            },
            TODAY,
        )

        self.assertEqual(occurrences[0].due_date, date(2026, 12, 9))

    def test_preview_honours_the_roll_rule(self) -> None:
        occurrences = self.make_service(
            FixedCalendar(),
        ).preview(
            {
                'start_date': date(2026, 12, 20),
                'interval': 1,
                'frequency_unit': FrequencyUnit.MONTHS,
                'roll_rule': RollRule.PRECEDING,
                'stop_rule': StopRule.NEVER,
                'stop_date': None,
                'repeat_count': None,
            },
            TODAY,
        )

        self.assertEqual(occurrences[0].due_date, date(2026, 12, 18))


class FrequencyLabelTests(RecurringServiceTestCase):
    """The screen names the repetition in plain words."""

    def test_single_period_uses_the_singular_phrase(self) -> None:
        operation = self.make_operation()

        self.assertEqual(operation.frequency_label, 'Каждый месяц')

    def test_multiple_periods_name_the_step(self) -> None:
        operation = self.make_operation(interval=3)

        self.assertEqual(operation.frequency_label, 'Каждые 3 месяцев')

    def test_stop_label_names_the_date(self) -> None:
        operation = self.make_operation(
            stop_rule=StopRule.UNTIL_DATE,
            stop_date=date(2026, 12, 31),
        )

        self.assertEqual(operation.stop_label, 'До 31.12.2026')

    def test_stop_label_names_the_count(self) -> None:
        operation = self.make_operation(
            stop_rule=StopRule.AFTER_COUNT,
            repeat_count=4,
        )

        self.assertEqual(operation.stop_label, '4 повторений')

    def test_stop_label_of_a_never_ending_schedule(self) -> None:
        operation = self.make_operation()

        self.assertEqual(operation.stop_label, 'Бессрочно')


class ScheduleHelpersTests(TestCase):
    """A couple of arithmetic helpers used by both branches."""

    def test_horizon_is_six_months_ahead(self) -> None:
        self.assertEqual(horizon_end(date(2026, 12, 9)), date(2027, 6, 9))

    def test_add_months_clamps_at_the_end_of_a_short_month(self) -> None:
        self.assertEqual(
            schedule.add_months(date(2026, 1, 31), 1),
            date(2026, 2, 28),
        )


class LifecycleTests(RecurringServiceTestCase):
    """Editing, pausing, resuming and completing rewrite only the future."""

    def test_edit_keeps_the_past_and_rebuilds_the_future(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))
        self.service.ensure_planned(operation, TODAY)
        past = operation.planned_operations.filter(
            due_date__lt=TODAY,
        ).order_by('due_date')
        fulfilled = past.last()
        if fulfilled is None:
            self.fail('прошлых плановых операций нет')
        fulfilled.status = PlannedOperationStatus.FULFILLED
        fulfilled.save(update_fields=['status'])

        self.edit(operation, amount=Decimal('250.00'))

        fulfilled.refresh_from_db()
        self.assertEqual(fulfilled.amount, Decimal('100.00'))
        self.assertEqual(fulfilled.status, PlannedOperationStatus.FULFILLED)
        self.assertEqual(
            set(self.future(operation).values_list('amount', flat=True)),
            {Decimal('250.00')},
        )
        self.assertEqual(operation.amount, Decimal('250.00'))

    def test_edit_stores_new_terms_on_the_rule(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))
        self.service.ensure_planned(operation, TODAY)

        self.edit(
            operation,
            name='Связь',
            amount=Decimal('300.00'),
            interval=3,
            comment='Раз в квартал',
        )

        operation.refresh_from_db()
        self.assertEqual(operation.name, 'Связь')
        self.assertEqual(operation.amount, Decimal('300.00'))
        self.assertEqual(operation.interval, 3)
        self.assertEqual(operation.comment, 'Раз в квартал')

    def test_edit_uses_the_new_interval_for_future_dates(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))
        self.service.ensure_planned(operation, TODAY)

        self.edit(operation, interval=2)

        self.assertEqual(
            self.anchors(operation),
            [
                date(2026, 12, 9),
                date(2027, 2, 9),
                date(2027, 4, 9),
                date(2027, 6, 9),
            ],
        )

    def test_edit_does_not_extend_the_repetition_limit(self) -> None:
        operation = self.make_operation(
            start_date=date(2026, 4, 9),
            stop_rule=StopRule.AFTER_COUNT,
            repeat_count=6,
        )
        self.service.ensure_planned(operation, TODAY)
        self.assertEqual(operation.planned_operations.count(), 6)

        self.edit(operation, amount=Decimal('150.00'))

        self.assertEqual(operation.planned_operations.count(), 6)

    def test_pause_drops_future_dates_and_keeps_overdue_ones(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))
        self.service.ensure_planned(operation, TODAY)

        self.service.pause(operation, TODAY)

        operation.refresh_from_db()
        self.assertEqual(operation.status, RecurringOperationStatus.PAUSED)
        self.assertFalse(self.future(operation).exists())
        self.assertTrue(
            operation.planned_operations.filter(due_date__lt=TODAY).exists(),
        )

    def test_pause_of_a_paused_schedule_is_refused(self) -> None:
        operation = self.make_operation()
        self.service.pause(operation, TODAY)

        with self.assertRaises(ValidationError):
            self.service.pause(operation, TODAY)

    def test_pause_writes_no_new_dates_on_the_next_visit(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))
        self.service.ensure_planned(operation, TODAY)
        self.service.pause(operation, TODAY)
        stored = operation.planned_operations.count()

        self.board()

        self.assertEqual(operation.planned_operations.count(), stored)

    def test_edit_of_a_paused_schedule_plans_nothing(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))
        self.service.ensure_planned(operation, TODAY)
        self.service.pause(operation, TODAY)

        self.edit(operation, amount=Decimal('200.00'))

        self.assertFalse(self.future(operation).exists())

    def test_resume_plans_the_remaining_repetitions_from_a_new_date(
        self,
    ) -> None:
        operation = self.make_operation(
            start_date=date(2026, 4, 9),
            stop_rule=StopRule.AFTER_COUNT,
            repeat_count=10,
        )
        self.service.ensure_planned(operation, TODAY)
        self.service.pause(operation, TODAY)
        stored = operation.planned_operations.count()

        self.service.resume(operation, date(2027, 1, 15), TODAY)

        operation.refresh_from_db()
        self.assertEqual(operation.status, RecurringOperationStatus.ACTIVE)
        self.assertEqual(operation.start_date, date(2027, 1, 15))
        self.assertEqual(operation.planned_operations.count(), 10)
        self.assertEqual(stored + 2, 10)
        self.assertEqual(
            self.anchors(operation),
            [date(2027, 1, 15), date(2027, 2, 15)],
        )

    def test_resume_keeps_the_repetition_limit_on_later_visits(self) -> None:
        operation = self.make_operation(
            start_date=date(2026, 4, 9),
            stop_rule=StopRule.AFTER_COUNT,
            repeat_count=10,
        )
        self.service.ensure_planned(operation, TODAY)
        self.service.pause(operation, TODAY)
        self.service.resume(operation, date(2027, 1, 15), TODAY)

        self.service.ensure_planned(operation, date(2027, 6, 1))

        self.assertEqual(operation.planned_operations.count(), 10)

    def test_resume_of_an_active_schedule_is_refused(self) -> None:
        operation = self.make_operation()

        with self.assertRaises(ValidationError):
            self.service.resume(operation, date(2027, 1, 15), TODAY)

    def test_complete_keeps_history_and_status(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))
        self.service.ensure_planned(operation, TODAY)
        past = operation.planned_operations.filter(due_date__lt=TODAY).count()

        self.service.complete(operation, TODAY)

        operation.refresh_from_db()
        self.assertEqual(operation.status, RecurringOperationStatus.COMPLETED)
        self.assertFalse(self.future(operation).exists())
        self.assertEqual(operation.planned_operations.count(), past)

    def test_complete_writes_no_new_dates_on_the_next_visit(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))
        self.service.ensure_planned(operation, TODAY)
        self.service.complete(operation, TODAY)
        stored = operation.planned_operations.count()

        self.board()

        self.assertEqual(operation.planned_operations.count(), stored)

    def test_completing_a_completed_schedule_is_refused(self) -> None:
        operation = self.make_operation()
        self.service.complete(operation, TODAY)

        with self.assertRaises(ValidationError):
            self.service.complete(operation, TODAY)

    def test_edit_of_a_completed_schedule_is_refused(self) -> None:
        operation = self.make_operation()
        self.service.complete(operation, TODAY)

        with self.assertRaises(ValidationError):
            self.edit(operation, amount=Decimal('200.00'))

    def test_owned_schedules_leave_other_owners_out(self) -> None:
        self.make_operation()
        other = UserFactory.create()
        other_account = AccountFactory.create(user=other)
        self.service.create(
            other,
            {
                'name': 'Чужой интернет',
                'type': TransactionType.EXPENSE,
                'amount': Decimal('100.00'),
                'account': other_account,
                'category': Category.objects.create(
                    user=other,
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

        owned = self.service.get_owned(self.user)

        self.assertEqual([item.user_id for item in owned], [self.user.pk])


class TentativeCalendarTests(RecurringServiceTestCase):
    """Official calendar data updates only the future dates."""

    def make_rolled_operation(
        self,
        service: RecurringOperationService,
    ) -> RecurringOperation:
        return service.create(
            self.user,
            {
                'name': 'Зарплата',
                'type': TransactionType.INCOME,
                'amount': Decimal('100.00'),
                'account': self.account,
                'category': Category.objects.create(
                    user=self.user,
                    name='Зарплата',
                    type=TransactionType.INCOME,
                ),
                'comment': '',
                'start_date': date(2026, 12, 20),
                'interval': 1,
                'frequency_unit': FrequencyUnit.MONTHS,
                'roll_rule': RollRule.PRECEDING,
                'stop_rule': StopRule.NEVER,
                'stop_date': None,
                'repeat_count': None,
            },
        )

    def first_future(self, operation: RecurringOperation) -> PlannedOperation:
        row = (
            operation.planned_operations.filter(due_date__gte=TODAY)
            .order_by('due_date')
            .first()
        )
        if row is None:
            self.fail('будущих плановых операций нет')
        return row

    def test_a_certified_calendar_moves_the_tentative_date(self) -> None:
        service = self.make_service(FixedCalendar(complete=False))
        operation = self.make_rolled_operation(service)
        service.ensure_planned(operation, TODAY)
        row = self.first_future(operation)
        self.assertTrue(row.is_tentative)
        self.assertEqual(row.due_date, date(2026, 12, 18))

        certified = self.make_service(
            FixedCalendar(holidays=[date(2026, 12, 18)]),
        )
        certified.ensure_planned(operation, TODAY)

        row.refresh_from_db()
        self.assertFalse(row.is_tentative)
        self.assertEqual(row.due_date, date(2026, 12, 17))
        self.assertEqual(row.anchor_date, date(2026, 12, 20))

    def test_a_certified_calendar_leaves_the_past_alone(self) -> None:
        service = self.make_service(FixedCalendar(complete=False))
        operation = service.create(
            self.user,
            {
                'name': 'Интернет',
                'type': TransactionType.EXPENSE,
                'amount': Decimal('100.00'),
                'account': self.account,
                'category': self.expense_category,
                'comment': '',
                'start_date': date(2026, 1, 20),
                'interval': 1,
                'frequency_unit': FrequencyUnit.MONTHS,
                'roll_rule': RollRule.PRECEDING,
                'stop_rule': StopRule.NEVER,
                'stop_date': None,
                'repeat_count': None,
            },
        )
        service.ensure_planned(operation, TODAY)
        past = operation.planned_operations.filter(
            due_date__lt=TODAY,
        ).order_by('due_date')
        row = past.last()
        if row is None:
            self.fail('прошлых плановых операций нет')
        due_before = row.due_date
        self.assertTrue(row.is_tentative)

        certified = self.make_service(
            FixedCalendar(holidays=[row.anchor_date]),
        )
        certified.ensure_planned(operation, TODAY)

        row.refresh_from_db()
        self.assertTrue(row.is_tentative)
        self.assertEqual(row.due_date, due_before)


class HistoryFixingTests(RecurringServiceTestCase):
    """Lifecycle steps fix the past under the old terms, then plan ahead."""

    def past_anchors(self, operation: RecurringOperation) -> set[date]:
        return set(
            operation.planned_operations.filter(
                due_date__lt=TODAY,
            ).values_list('anchor_date', flat=True),
        )

    def test_edit_restores_the_past_with_the_old_terms(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))

        self.service.update(
            operation,
            {
                'name': operation.name,
                'amount': Decimal('250.00'),
                'account': operation.account,
                'category': operation.category,
                'comment': operation.comment,
                'interval': operation.interval,
                'frequency_unit': operation.frequency_unit,
                'roll_rule': operation.roll_rule,
                'stop_rule': operation.stop_rule,
                'stop_date': operation.stop_date,
                'repeat_count': operation.repeat_count,
            },
            TODAY,
        )
        operation.refresh_from_db()

        past = operation.planned_operations.filter(due_date__lt=TODAY)
        self.assertTrue(past.exists())
        self.assertEqual(
            set(past.values_list('amount', flat=True)),
            {Decimal('100.00')},
        )
        self.assertEqual(
            set(
                operation.planned_operations.filter(
                    due_date__gte=TODAY,
                ).values_list('amount', flat=True),
            ),
            {Decimal('250.00')},
        )

    def test_edit_to_a_shorter_interval_plans_no_past_dates(self) -> None:
        operation = self.make_operation(
            start_date=date(2026, 10, 9),
            interval=2,
            frequency_unit=FrequencyUnit.WEEKS,
        )
        self.service.ensure_planned(operation, TODAY)
        stored_past = self.past_anchors(operation)
        self.assertTrue(stored_past)

        self.edit(operation, interval=1, frequency_unit=FrequencyUnit.WEEKS)
        self.assertEqual(self.past_anchors(operation), stored_past)

        self.service.ensure_planned(operation, TODAY)

        self.assertEqual(self.past_anchors(operation), stored_past)

    def test_a_future_skipped_date_does_not_hide_earlier_ones(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))
        self.service.ensure_planned(operation, TODAY)
        future = list(
            operation.planned_operations.filter(
                due_date__gte=TODAY,
            ).order_by('due_date'),
        )
        self.assertGreaterEqual(len(future), 4)
        future[0].delete()
        future[1].delete()
        future[2].status = PlannedOperationStatus.SKIPPED
        future[2].save(update_fields=['status'])

        self.service.ensure_planned(operation, TODAY)

        self.assertEqual(
            operation.planned_operations.filter(
                due_date__gte=TODAY,
            ).count(),
            len(future),
        )

    def test_pause_restores_the_past_before_stopping(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))

        self.service.pause(operation, TODAY)

        self.assertTrue(
            operation.planned_operations.filter(due_date__lt=TODAY).exists(),
        )

    def test_complete_restores_the_past_before_finishing(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))

        self.service.complete(operation, TODAY)

        self.assertTrue(
            operation.planned_operations.filter(due_date__lt=TODAY).exists(),
        )


class ResumeStopRuleTests(RecurringServiceTestCase):
    """A schedule its own terms ended cannot be resumed."""

    def test_resume_is_refused_after_the_stop_date(self) -> None:
        operation = self.make_operation(
            start_date=date(2026, 4, 9),
            stop_rule=StopRule.UNTIL_DATE,
            stop_date=date(2026, 12, 31),
        )
        self.service.pause(operation, TODAY)

        with self.assertRaises(ValidationError):
            self.service.resume(operation, date(2027, 1, 15), TODAY)

        operation.refresh_from_db()
        self.assertEqual(operation.status, RecurringOperationStatus.PAUSED)

    def test_resume_is_refused_when_the_limit_is_spent(self) -> None:
        operation = self.make_operation(
            start_date=date(2026, 6, 9),
            stop_rule=StopRule.AFTER_COUNT,
            repeat_count=6,
        )
        self.service.ensure_planned(operation, TODAY)
        self.service.pause(operation, TODAY)

        with self.assertRaises(ValidationError):
            self.service.resume(operation, date(2027, 1, 15), TODAY)

        operation.refresh_from_db()
        self.assertEqual(operation.status, RecurringOperationStatus.PAUSED)

    def test_resume_is_allowed_before_the_stop_date(self) -> None:
        operation = self.make_operation(
            start_date=date(2026, 4, 9),
            stop_rule=StopRule.UNTIL_DATE,
            stop_date=date(2027, 6, 30),
        )
        self.service.pause(operation, TODAY)

        self.service.resume(operation, date(2027, 1, 15), TODAY)

        operation.refresh_from_db()
        self.assertEqual(operation.status, RecurringOperationStatus.ACTIVE)


class PlannedCurrencyTests(RecurringServiceTestCase):
    """A planned date keeps the account and currency it was planned in."""

    def test_changing_the_account_keeps_the_past_currency(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))
        self.service.ensure_planned(operation, TODAY)
        usd_account = AccountFactory.create(
            user=self.user,
            currency='USD',
            balance=Decimal('100.00'),
        )

        self.edit(operation, account=usd_account)

        past = operation.planned_operations.filter(due_date__lt=TODAY)
        self.assertEqual(
            set(past.values_list('currency', flat=True)),
            {'RUB'},
        )
        self.assertEqual(
            set(past.values_list('account_id', flat=True)),
            {self.account.pk},
        )
        self.assertEqual(
            set(
                operation.planned_operations.filter(
                    due_date__gte=TODAY,
                ).values_list('currency', flat=True),
            ),
            {'USD'},
        )

    def test_overdue_totals_keep_the_planned_currency(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))
        self.service.ensure_planned(operation, TODAY)
        usd_account = AccountFactory.create(
            user=self.user,
            currency='USD',
            balance=Decimal('100.00'),
        )

        self.edit(operation, account=usd_account)
        board = self.board()

        self.assertEqual(
            [(item.currency, item.amount) for item in board.overdue],
            [('RUB', Decimal('800.00'))],
        )


class PausedScheduleTests(RecurringServiceTestCase):
    """A paused schedule gains nothing for the days it was paused."""

    def make_daily(self) -> RecurringOperation:
        operation = self.make_operation(
            start_date=date(2026, 12, 6),
            interval=1,
            frequency_unit=FrequencyUnit.DAYS,
            stop_rule=StopRule.AFTER_COUNT,
            repeat_count=10,
        )
        self.service.ensure_planned(operation, TODAY)
        self.service.pause(operation, TODAY)
        return operation

    def test_pause_keeps_only_the_days_that_already_arrived(self) -> None:
        operation = self.make_daily()

        self.assertEqual(operation.planned_operations.count(), 3)

    def test_edit_of_a_paused_schedule_plans_nothing_for_the_pause(
        self,
    ) -> None:
        operation = self.make_daily()

        self.edit(
            operation,
            as_of=TODAY + timedelta(days=3),
            amount=Decimal('150.00'),
        )

        self.assertEqual(operation.planned_operations.count(), 3)

    def test_complete_of_a_paused_schedule_plans_nothing(self) -> None:
        operation = self.make_daily()

        self.service.complete(operation, TODAY + timedelta(days=3))

        operation.refresh_from_db()
        self.assertEqual(
            operation.status,
            RecurringOperationStatus.COMPLETED,
        )
        self.assertEqual(operation.planned_operations.count(), 3)


class RolledBackDateTests(RecurringServiceTestCase):
    """A date the roll rule moved into the past is history too."""

    def test_pause_keeps_a_date_rolled_back_before_today(self) -> None:
        operation = self.make_operation(
            start_date=date(2026, 12, 13),
            roll_rule=RollRule.PRECEDING,
        )

        self.service.pause(operation, date(2026, 12, 12))

        row = operation.planned_operations.get()
        self.assertEqual(row.anchor_date, date(2026, 12, 13))
        self.assertEqual(row.due_date, date(2026, 12, 11))
        self.assertEqual(row.status, PlannedOperationStatus.EXPECTED)


class CategorySnapshotTests(RecurringServiceTestCase):
    """A planned date keeps the category it was planned with."""

    def test_changing_the_category_keeps_the_past_snapshot(self) -> None:
        operation = self.make_operation(start_date=date(2026, 4, 9))
        self.service.ensure_planned(operation, TODAY)
        new_category = Category.objects.create(
            user=self.user,
            name='Домашний интернет',
            type=TransactionType.EXPENSE,
        )

        self.edit(operation, category=new_category)

        past = operation.planned_operations.filter(due_date__lt=TODAY)
        self.assertEqual(
            set(past.values_list('category_id', flat=True)),
            {self.expense_category.pk},
        )
        self.assertEqual(
            set(
                operation.planned_operations.filter(
                    due_date__gte=TODAY,
                ).values_list('category_id', flat=True),
            ),
            {new_category.pk},
        )


class CalendarWarmUpTests(RecurringServiceTestCase):
    """The calendar is warmed before the lock, with the roll margin."""

    def test_preparation_reaches_back_by_the_roll_margin(self) -> None:
        calendar = FixedCalendar()
        service = self.make_service(calendar)
        operation = service.create(
            self.user,
            {
                'name': 'Аренда',
                'type': TransactionType.EXPENSE,
                'amount': Decimal('100.00'),
                'account': self.account,
                'category': self.expense_category,
                'comment': '',
                'start_date': date(2027, 1, 1),
                'interval': 1,
                'frequency_unit': FrequencyUnit.MONTHS,
                'roll_rule': RollRule.PRECEDING,
                'stop_rule': StopRule.NEVER,
                'stop_date': None,
                'repeat_count': None,
            },
        )

        service.ensure_planned(operation, TODAY)

        self.assertTrue(calendar.prepared)
        self.assertEqual(
            calendar.prepared[0],
            TODAY
            - timedelta(
                days=constants.PRODUCTION_CALENDAR_ROLL_SEARCH_MARGIN_DAYS,
            ),
        )


class RestoreBoundTests(RecurringServiceTestCase):
    """A second lifecycle step does not plan the new terms into the past."""

    def test_pause_right_after_an_edit_adds_no_overdue_dates(self) -> None:
        operation = self.make_operation(
            start_date=date(2026, 10, 9),
            interval=2,
            frequency_unit=FrequencyUnit.WEEKS,
        )
        self.service.ensure_planned(operation, TODAY)
        stored_past = set(
            operation.planned_operations.filter(
                due_date__lt=TODAY,
            ).values_list('anchor_date', flat=True),
        )
        self.assertTrue(stored_past)
        self.edit(operation, interval=1, frequency_unit=FrequencyUnit.WEEKS)

        self.service.pause(operation, TODAY)

        self.assertEqual(
            set(
                operation.planned_operations.filter(
                    due_date__lt=TODAY,
                ).values_list('anchor_date', flat=True),
            ),
            stored_past,
        )
        self.assertFalse(
            operation.planned_operations.filter(due_date__gte=TODAY).exists(),
        )


class ResumeDayTests(RecurringServiceTestCase):
    """Resuming plans nothing for the days before the resume day."""

    def test_resume_on_a_saturday_plans_from_that_day(self) -> None:
        operation = self.make_operation(
            start_date=date(2026, 12, 1),
            roll_rule=RollRule.PRECEDING,
            stop_rule=StopRule.AFTER_COUNT,
            repeat_count=3,
        )
        resume_day = date(2026, 12, 12)
        self.service.pause(operation, TODAY)

        self.service.resume(operation, resume_day, resume_day)

        anchors = set(
            operation.planned_operations.values_list(
                'anchor_date',
                flat=True,
            ),
        )
        self.assertEqual(
            anchors,
            {date(2026, 12, 1), date(2027, 1, 12), date(2027, 2, 12)},
        )
        self.assertEqual(operation.planned_operations.count(), 3)


class ScheduleChangedTests(RecurringServiceTestCase):
    """A rule that keeps changing is refused, not planned blindly."""

    def test_pause_is_refused_when_the_calendar_never_covers_the_rule(
        self,
    ) -> None:
        operation = self.make_operation(roll_rule=RollRule.PRECEDING)

        with (
            patch.object(
                self.service,
                '_prepare_calendar',
                return_value=None,
            ),
            self.assertRaises(ValidationError),
        ):
            self.service.pause(operation, TODAY)

        operation.refresh_from_db()
        self.assertEqual(operation.status, RecurringOperationStatus.ACTIVE)
        self.assertFalse(operation.planned_operations.exists())


class FarHorizonTests(RecurringServiceTestCase):
    """A schedule past the representable range does not break the screen."""

    def test_a_schedule_starting_at_the_end_of_time_plans_nothing(self) -> None:
        operation = self.make_operation(
            start_date=date.max,
            roll_rule=RollRule.FOLLOWING,
        )

        self.service.ensure_planned(operation, TODAY)

        self.assertFalse(operation.planned_operations.exists())


class PreparedCalendarTests(RecurringServiceTestCase):
    """A locked step never loads a calendar year from the network."""

    def test_a_long_holiday_block_is_loaded_outside_the_transaction(
        self,
    ) -> None:
        holidays = tuple(date(2026, 12, day) for day in range(14, 32)) + tuple(
            date(2027, 1, day) for day in range(1, 20)
        )
        calendar = AtomicAwareCalendar(holidays=holidays)
        service = self.make_service(calendar)
        operation = service.create(
            self.user,
            {
                'name': 'Аренда',
                'type': TransactionType.EXPENSE,
                'amount': Decimal('100.00'),
                'account': self.account,
                'category': self.expense_category,
                'comment': '',
                'start_date': date(2027, 1, 15),
                'interval': 1,
                'frequency_unit': FrequencyUnit.MONTHS,
                'roll_rule': RollRule.PRECEDING,
                'stop_rule': StopRule.NEVER,
                'stop_date': None,
                'repeat_count': None,
            },
        )

        service.ensure_planned(operation, date(2027, 1, 20))

        self.assertEqual(calendar.fetches, [])
        row = operation.planned_operations.get(anchor_date=date(2027, 1, 15))
        self.assertEqual(row.due_date, date(2026, 12, 11))


class ExactAnchorSearchTests(RecurringServiceTestCase):
    """The past search ends where a past date stops being possible."""

    def test_pause_keeps_a_date_rolled_back_across_the_long_holidays(
        self,
    ) -> None:
        self.service = self.make_service(
            FixedCalendar(
                holidays=[date(2027, 1, day) for day in range(1, 13)],
            ),
        )
        operation = self.make_operation(
            start_date=date(2027, 1, 12),
            roll_rule=RollRule.PRECEDING,
        )

        self.service.pause(operation, date(2027, 1, 1))

        row = operation.planned_operations.get()
        self.assertEqual(row.anchor_date, date(2027, 1, 12))
        self.assertEqual(row.due_date, date(2026, 12, 31))
        self.assertEqual(row.status, PlannedOperationStatus.EXPECTED)
        self.assertFalse(
            operation.planned_operations.filter(
                due_date__gte=date(2027, 1, 1),
            ).exists(),
        )


def _days_between(first: date, last: date) -> list[date]:
    """Every day from ``first`` to ``last``, inclusive."""
    count = (last - first).days + 1
    return [first + timedelta(days=offset) for offset in range(count)]


class ExtraYearBudgetTests(RecurringServiceTestCase):
    """A year the rule needs is loaded without spending a conflict attempt."""

    def test_an_edit_needing_two_more_years_still_succeeds(self) -> None:
        calendar = AtomicAwareCalendar(
            holidays=(
                *_days_between(date(2025, 12, 15), date(2026, 2, 19)),
                *_days_between(date(2027, 5, 1), date(2028, 1, 10)),
            ),
        )
        self.service = self.make_service(calendar)
        operation = self.make_operation(
            start_date=date(2026, 2, 10),
            roll_rule=RollRule.PRECEDING,
        )
        outer_depth = _atomic_depth()

        self.edit(operation, roll_rule=RollRule.FOLLOWING)

        self.assertEqual(operation.roll_rule, RollRule.FOLLOWING)
        row = operation.planned_operations.get(anchor_date=date(2027, 5, 10))
        self.assertEqual(row.due_date, date(2028, 1, 11))
        loaded_years = {year for year, _ in calendar.loads}
        self.assertTrue({2025, 2028} <= loaded_years)
        self.assertEqual(
            [year for year, depth in calendar.loads if depth > outer_depth],
            [],
        )
        self.assertEqual(calendar.fetches, [])


class TentativeEffectiveFromTests(RecurringServiceTestCase):
    """A tentative date before the new phase waits for the official data."""

    def make_operation_with_one_repetition(self) -> RecurringOperation:
        operation = self.make_operation(
            start_date=date(2027, 1, 1),
            roll_rule=RollRule.PRECEDING,
            stop_rule=StopRule.AFTER_COUNT,
            repeat_count=1,
        )
        self.service.pause(operation, TODAY)
        self.service.resume(operation, date(2027, 1, 1), date(2027, 1, 1))
        return operation

    def test_a_still_tentative_date_keeps_its_repetition(self) -> None:
        calendar = ArrivingCalendar()
        self.service = self.make_service(calendar)
        operation = self.make_operation_with_one_repetition()
        calendar.knows_holidays = True

        self.service.ensure_planned(operation, date(2027, 1, 1))

        row = operation.planned_operations.get()
        self.assertEqual(row.due_date, date(2027, 1, 1))
        self.assertTrue(row.is_tentative)
        self.assertEqual(operation.planned_operations.count(), 1)

    def test_a_confirmed_date_before_the_resume_day_is_replaced_by_the_next(
        self,
    ) -> None:
        calendar = ArrivingCalendar()
        self.service = self.make_service(calendar)
        operation = self.make_operation_with_one_repetition()
        calendar.knows_holidays = True
        calendar.published = True

        self.service.ensure_planned(operation, date(2027, 1, 1))

        row = operation.planned_operations.get()
        self.assertEqual(row.anchor_date, date(2027, 2, 1))
        self.assertEqual(row.due_date, date(2027, 2, 1))
        self.assertFalse(row.is_tentative)
        self.assertEqual(operation.planned_operations.count(), 1)

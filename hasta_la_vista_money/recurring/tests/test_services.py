"""Materialisation and summaries of recurring operations."""

from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from django.test import TestCase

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

from .test_schedule import FixedCalendar

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User

TODAY = date(2026, 12, 9)


class RecurringServiceTestCase(TestCase):
    """A service wired to real repositories and a fixed calendar."""

    def setUp(self) -> None:
        self.user = UserFactory.create()
        self.account = AccountFactory.create(
            user=self.user,
            balance=Decimal('1000.00'),
        )
        self.expense_category = Category.objects.create(
            user=self.user,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        self.service = self.make_service()

    def make_service(
        self,
        calendar: FixedCalendar | None = None,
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

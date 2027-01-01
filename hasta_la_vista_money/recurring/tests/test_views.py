"""The recurring screen as the browser sees it."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any, ClassVar

from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from hasta_la_vista_money.core.models import ProductionCalendarYear
from hasta_la_vista_money.finance_account.factories import AccountFactory
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
    RecurringOperationStatus,
)
from hasta_la_vista_money.system.models import AuditLog, AuditOperationKind
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import (
    FamilyGroupMembership,
    User,
)


def form_opening_tag(content: str) -> str:
    """The attributes of the first form on the page, as one string."""
    start = content.index('<form')
    return content[start : content.index('>', start)]


def next_sunday(start: date) -> date:
    """First Sunday on or after the given date."""
    return start + timedelta(days=(6 - start.weekday()) % 7 or 7)


def cache_weekend_calendar(*years: int) -> None:
    """Store an empty production calendar so no year needs the network."""
    for year in years:
        ProductionCalendarYear.objects.update_or_create(
            year=year,
            defaults={'non_working_days': [], 'working_weekends': []},
        )


class RecurringViewTestCase(TestCase):
    """A logged-in owner with one account and a category per type."""

    user: ClassVar[User]
    expense_category: ClassVar[Category]
    income_category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()
        cls.expense_category = Category.objects.create(
            user=cls.user,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        cls.income_category = Category.objects.create(
            user=cls.user,
            name='Зарплата',
            type=TransactionType.INCOME,
        )

    def setUp(self) -> None:
        today = timezone.localdate()
        cache_weekend_calendar(today.year, today.year + 1, today.year + 2)
        self.account = AccountFactory.create(
            user=self.user,
            balance=Decimal('1000.00'),
        )
        self.client.force_login(self.user)

    def payload(self, **overrides: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            'name': 'Интернет',
            'type': TransactionType.EXPENSE,
            'amount': '600',
            'account': str(self.account.pk),
            'expense_category': str(self.expense_category.pk),
            'income_category': '',
            'comment': '',
            'start_date': '2026-04-09',
            'interval': '1',
            'frequency_unit': 'months',
            'roll_rule': 'none',
            'stop_rule': 'never',
            'stop_date': '',
            'repeat_count': '',
        }
        data.update(overrides)
        return data


class ListViewTests(RecurringViewTestCase):
    """The screen shows overdue dates, upcoming totals and the rules."""

    def test_login_is_required(self) -> None:
        self.client.logout()

        response = self.client.get(reverse('recurring:list'))

        self.assertEqual(response.status_code, 302)

    def test_empty_screen_explains_itself(self) -> None:
        response = self.client.get(reverse('recurring:list'))

        self.assertContains(response, 'Регулярные операции')
        self.assertContains(response, 'Плановых операций пока нет')

    def test_created_schedule_appears_with_its_dates(self) -> None:
        self.client.post(reverse('recurring:create'), self.payload())

        response = self.client.get(reverse('recurring:list'))

        self.assertContains(response, 'Интернет')
        self.assertContains(response, 'Просроченные')
        self.assertContains(response, 'Ближайшие 30 дней · Расходы')
        self.assertContains(response, 'Ближайшие 30 дней · Доходы')
        self.assertContains(response, 'Расписание')
        self.assertContains(response, 'Каждый месяц')
        self.assertContains(response, 'Бессрочно')

    def test_planned_dates_are_generated_on_the_first_visit(self) -> None:
        self.client.post(reverse('recurring:create'), self.payload())

        self.client.get(reverse('recurring:list'))

        self.assertTrue(
            PlannedOperation.objects.filter(
                recurring__user=self.user,
            ).exists(),
        )

    def test_overdue_dates_are_shown_before_the_months(self) -> None:
        self.client.post(reverse('recurring:create'), self.payload())

        response = self.client.get(reverse('recurring:list'))
        content = response.content.decode()

        self.assertIn('recurring-group-overdue', content)
        self.assertLess(
            content.index('Просроченные'),
            content.index('recurring-group-overdue'),
        )

    def test_finances_page_links_to_the_screen(self) -> None:
        response = self.client.get(reverse('finances'))

        self.assertContains(response, reverse('recurring:list'))
        self.assertContains(response, 'Регулярные операции')


class CreateViewTests(RecurringViewTestCase):
    """The form stores a schedule and nothing else."""

    def test_form_renders_all_rule_fields(self) -> None:
        response = self.client.get(reverse('recurring:create'))

        self.assertContains(response, 'Шаг повторения')
        self.assertContains(response, 'Условие остановки')
        self.assertContains(response, 'data-flatpickr')
        self.assertContains(response, 'Ближайшие плановые даты')

    def test_the_create_form_does_not_trigger_the_preview(self) -> None:
        content = self.client.get(reverse('recurring:create')).content.decode()
        form_tag = form_opening_tag(content)

        self.assertNotIn('hx-get', form_tag)
        self.assertNotIn('hx-trigger', form_tag)

    def test_the_preview_trigger_carries_only_the_schedule(self) -> None:
        content = self.client.get(reverse('recurring:create')).content.decode()
        start = content.index('class="recurring-schedule-fields"')
        container = content[start : content.index('>', start)]

        self.assertIn('hx-get', container)
        self.assertIn('hx-trigger="change"', container)
        self.assertIn('hx-include=".recurring-schedule-fields"', container)
        self.assertIn('hx-validate="false"', container)
        self.assertIn('hx-history="false"', container)

    def test_create_form_shows_the_local_date_and_mobile_attributes(
        self,
    ) -> None:
        response = self.client.get(reverse('recurring:create'))

        self.assertContains(response, timezone.localdate().isoformat())
        self.assertContains(response, 'data-flatpickr-disable-mobile')
        self.assertContains(response, 'Примерная сумма')

    def test_create_stores_the_schedule(self) -> None:
        response = self.client.post(
            reverse('recurring:create'),
            self.payload(),
        )

        self.assertEqual(response.status_code, 302)
        operation = RecurringOperation.objects.get(user=self.user)
        self.assertEqual(operation.name, 'Интернет')
        self.assertEqual(operation.amount, Decimal('600.00'))
        self.assertEqual(operation.category, self.expense_category)

    def test_create_leaves_the_balance_alone(self) -> None:
        self.client.post(reverse('recurring:create'), self.payload())
        self.client.get(reverse('recurring:list'))

        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.00'))

    def test_create_rejects_a_category_of_the_other_type(self) -> None:
        response = self.client.post(
            reverse('recurring:create'),
            self.payload(
                type=TransactionType.EXPENSE,
                expense_category=str(self.income_category.pk),
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Выберите категорию операции')
        self.assertFalse(RecurringOperation.objects.exists())

    def test_create_accepts_a_category_of_the_same_type(self) -> None:
        response = self.client.post(
            reverse('recurring:create'),
            self.payload(
                type=TransactionType.INCOME,
                expense_category='',
                income_category=str(self.income_category.pk),
            ),
        )

        self.assertEqual(response.status_code, 302)
        operation = RecurringOperation.objects.get(user=self.user)
        self.assertEqual(operation.type, TransactionType.INCOME)
        self.assertEqual(operation.category, self.income_category)

    def test_create_requires_a_category(self) -> None:
        response = self.client.post(
            reverse('recurring:create'),
            self.payload(expense_category=''),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Выберите категорию операции')
        self.assertFalse(RecurringOperation.objects.exists())

    def test_create_ignores_the_fields_of_an_inactive_stop_rule(self) -> None:
        response = self.client.post(
            reverse('recurring:create'),
            self.payload(
                stop_rule='never',
                repeat_count='0',
                stop_date='31.31.2026',
            ),
        )

        self.assertEqual(response.status_code, 302)
        operation = RecurringOperation.objects.get(user=self.user)
        self.assertIsNone(operation.repeat_count)
        self.assertIsNone(operation.stop_date)

    def test_create_requires_a_stop_date_for_the_date_rule(self) -> None:
        response = self.client.post(
            reverse('recurring:create'),
            self.payload(stop_rule='until_date', stop_date=''),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Укажите дату остановки')
        self.assertFalse(RecurringOperation.objects.exists())

    def test_create_requires_a_count_for_the_repeat_rule(self) -> None:
        response = self.client.post(
            reverse('recurring:create'),
            self.payload(stop_rule='after_count', repeat_count=''),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Укажите число повторений')
        self.assertFalse(RecurringOperation.objects.exists())

    def test_create_rejects_a_negative_amount(self) -> None:
        response = self.client.post(
            reverse('recurring:create'),
            self.payload(amount='-10'),
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(RecurringOperation.objects.exists())

    def test_create_rejects_a_foreign_account(self) -> None:
        other_account = AccountFactory.create(user=UserFactory.create())

        response = self.client.post(
            reverse('recurring:create'),
            self.payload(account=str(other_account.pk)),
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(RecurringOperation.objects.exists())


class AuditTests(RecurringViewTestCase):
    """Creation is an operation of the user; generation is not."""

    def test_creation_is_one_meaningful_audit_operation(self) -> None:
        self.client.post(reverse('recurring:create'), self.payload())

        entries = AuditLog.objects.filter(
            kind=AuditOperationKind.RECURRING_OPERATION,
        )
        self.assertEqual(entries.count(), 1)
        entry = entries.first()
        if entry is None:
            self.fail('запись аудита не создана')
        self.assertEqual(entry.model_name, 'recurring.RecurringOperation')
        self.assertEqual(entry.object_name, 'Интернет')

    def test_audit_history_names_the_operation(self) -> None:
        self.client.post(reverse('recurring:create'), self.payload())

        response = self.client.get(reverse('system:auditlog'))

        self.assertContains(response, 'Регулярная операция')
        self.assertContains(response, 'Интернет')

    def test_generation_of_planned_dates_writes_no_audit_entries(self) -> None:
        self.client.post(reverse('recurring:create'), self.payload())
        created = AuditLog.objects.count()

        self.client.get(reverse('recurring:list'))

        self.assertTrue(PlannedOperation.objects.exists())
        self.assertEqual(AuditLog.objects.count(), created)
        self.assertFalse(
            AuditLog.objects.filter(
                model_name='recurring.PlannedOperation',
            ).exists(),
        )


class FamilyScopeTests(RecurringViewTestCase):
    """Reading follows the family scope, writing stays with the owner."""

    def setUp(self) -> None:
        super().setUp()
        self.member = UserFactory.create()
        group = Group.objects.create(name='Семья')
        FamilyGroupMembership.objects.create(group=group, user=self.user)
        FamilyGroupMembership.objects.create(group=group, user=self.member)
        self.group = group
        self.client.post(reverse('recurring:create'), self.payload())
        self.client.force_login(self.member)

    def test_member_reads_the_group_scope(self) -> None:
        response = self.client.get(
            reverse('recurring:list'),
            {'group_id': str(self.group.pk)},
        )

        self.assertContains(response, 'Интернет')

    def test_member_does_not_read_another_owner_by_default(self) -> None:
        response = self.client.get(reverse('recurring:list'))

        self.assertNotContains(response, 'Интернет')

    def test_member_creates_only_own_schedules(self) -> None:
        own_account = AccountFactory.create(user=self.member)
        own_category = Category.objects.create(
            user=self.member,
            name='Связь',
            type=TransactionType.EXPENSE,
        )

        response = self.client.post(
            reverse('recurring:create'),
            self.payload(
                name='Свой интернет',
                account=str(own_account.pk),
                expense_category=str(own_category.pk),
            ),
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            RecurringOperation.objects.filter(
                user=self.member,
                name='Свой интернет',
            ).exists(),
        )
        self.assertEqual(
            RecurringOperation.objects.filter(user=self.user).count(),
            1,
        )


class PreviewTests(RecurringViewTestCase):
    """The preview runs through the shared production calendar."""

    def test_preview_rolls_off_a_weekend_and_a_holiday(self) -> None:
        today = timezone.localdate()
        anchor = next_sunday(today + timedelta(days=7))
        holiday = anchor - timedelta(days=2)
        cache_weekend_calendar(today.year, today.year + 1, today.year + 2)
        ProductionCalendarYear.objects.filter(year=holiday.year).update(
            non_working_days=[holiday.isoformat()],
        )

        response = self.client.get(
            reverse('recurring:preview'),
            {
                'start_date': anchor.isoformat(),
                'interval': '1',
                'frequency_unit': 'months',
                'roll_rule': 'preceding',
                'stop_rule': 'never',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            (anchor - timedelta(days=3)).strftime('%d.%m.%Y'),
        )
        self.assertContains(response, 'перенос с')

    def test_preview_without_a_date_asks_for_one(self) -> None:
        response = self.client.get(reverse('recurring:preview'), {})

        self.assertContains(response, 'Укажите дату и шаг повторения')

    def test_preview_refuses_a_date_rule_without_a_date(self) -> None:
        response = self.client.get(
            reverse('recurring:preview'),
            {
                'start_date': timezone.localdate().isoformat(),
                'interval': '1',
                'frequency_unit': 'months',
                'roll_rule': 'none',
                'stop_rule': 'until_date',
                'stop_date': '',
            },
        )

        self.assertContains(response, 'Укажите дату остановки')
        self.assertNotContains(response, 'плановые даты')

    def test_preview_refuses_a_count_rule_without_a_count(self) -> None:
        response = self.client.get(
            reverse('recurring:preview'),
            {
                'start_date': timezone.localdate().isoformat(),
                'interval': '1',
                'frequency_unit': 'months',
                'roll_rule': 'none',
                'stop_rule': 'after_count',
                'repeat_count': '',
            },
        )

        self.assertContains(response, 'Укажите число повторений')

    def test_preview_names_a_certified_calendar(self) -> None:
        today = timezone.localdate()

        response = self.client.get(
            reverse('recurring:preview'),
            {
                'start_date': (today + timedelta(days=7)).isoformat(),
                'interval': '1',
                'frequency_unit': 'months',
                'roll_rule': 'preceding',
                'stop_rule': 'never',
            },
        )

        self.assertContains(response, 'выходные и праздники учтены')
        self.assertNotContains(response, 'Даты примерные')

    def test_preview_without_a_roll_rule_shows_no_calendar_hint(self) -> None:
        today = timezone.localdate()

        response = self.client.get(
            reverse('recurring:preview'),
            {
                'start_date': (today + timedelta(days=7)).isoformat(),
                'interval': '1',
                'frequency_unit': 'months',
                'roll_rule': 'none',
                'stop_rule': 'never',
            },
        )

        self.assertNotContains(response, 'выходные и праздники учтены')
        self.assertNotContains(response, 'Даты примерные')
        self.assertContains(response, 'recurring-preview-date')

    def test_preview_warns_about_an_uncertified_calendar(self) -> None:
        today = timezone.localdate()
        far_year = today.year + 5

        response = self.client.get(
            reverse('recurring:preview'),
            {
                'start_date': date(far_year, 6, 15).isoformat(),
                'interval': '1',
                'frequency_unit': 'years',
                'roll_rule': 'preceding',
                'stop_rule': 'never',
            },
        )

        self.assertContains(response, 'Даты примерные')
        self.assertContains(response, 'примерная дата')

    def test_preview_requires_login(self) -> None:
        self.client.logout()

        response = self.client.get(reverse('recurring:preview'), {})

        self.assertEqual(response.status_code, 302)


class LifecycleViewTestCase(RecurringViewTestCase):
    """One saved schedule whose dates are already materialised."""

    def setUp(self) -> None:
        super().setUp()
        self.client.post(reverse('recurring:create'), self.payload())
        self.operation = RecurringOperation.objects.get(user=self.user)
        self.client.get(reverse('recurring:list'))

    def today(self) -> date:
        return timezone.localdate()

    def future(self) -> Any:
        return PlannedOperation.objects.filter(
            recurring=self.operation,
            due_date__gte=self.today(),
        )

    def edit_payload(self, **overrides: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            'name': self.operation.name,
            'amount': '750',
            'account': str(self.operation.account.pk),
            'expense_category': str(self.operation.category.pk),
            'income_category': '',
            'comment': '',
            'interval': '1',
            'frequency_unit': 'months',
            'roll_rule': 'none',
            'stop_rule': 'never',
            'stop_date': '',
            'repeat_count': '',
        }
        data.update(overrides)
        return data


class EditViewTests(LifecycleViewTestCase):
    """The edit form changes the rule and rebuilds future dates."""

    def test_form_shows_the_saved_terms(self) -> None:
        response = self.client.get(
            reverse('recurring:edit', args=[self.operation.pk]),
        )

        self.assertContains(response, 'Редактировать')
        self.assertContains(response, self.operation.name)
        self.assertContains(response, 'Дата не меняется при редактировании')
        self.assertContains(response, 'Будущие плановые операции')

    def test_form_does_not_edit_the_anchoring_terms(self) -> None:
        response = self.client.get(
            reverse('recurring:edit', args=[self.operation.pk]),
        )

        self.assertNotContains(response, 'name="start_date"')
        self.assertNotContains(response, 'name="type"')

    def test_edit_rebuilds_only_future_dates(self) -> None:
        past = (
            PlannedOperation.objects.filter(
                recurring=self.operation,
                due_date__lt=self.today(),
            )
            .order_by('due_date')
            .last()
        )
        if past is None:
            self.fail('прошлых плановых операций нет')
        past.status = PlannedOperationStatus.FULFILLED
        past.save(update_fields=['status'])

        response = self.client.post(
            reverse('recurring:edit', args=[self.operation.pk]),
            self.edit_payload(),
        )

        self.assertEqual(response.status_code, 302)
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.amount, Decimal('750.00'))
        past.refresh_from_db()
        self.assertEqual(past.status, PlannedOperationStatus.FULFILLED)
        self.assertEqual(past.amount, Decimal('600.00'))
        self.assertEqual(
            set(self.future().values_list('amount', flat=True)),
            {Decimal('750.00')},
        )

    def test_edit_is_refused_to_a_member_of_the_group(self) -> None:
        member = UserFactory.create()
        group = Group.objects.create(name='Семья')
        FamilyGroupMembership.objects.create(group=group, user=self.user)
        FamilyGroupMembership.objects.create(group=group, user=member)
        self.client.force_login(member)

        response = self.client.post(
            reverse('recurring:edit', args=[self.operation.pk]),
            self.edit_payload(),
        )

        self.assertEqual(response.status_code, 404)
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.amount, Decimal('600.00'))

    def test_archived_account_is_flagged_on_the_operation(self) -> None:
        Account.objects.filter(pk=self.account.pk).update(
            archived_at=timezone.now(),
        )

        response = self.client.get(reverse('recurring:list'))

        self.assertContains(response, 'Счёт в архиве — выберите другой счёт')

    def test_edit_refuses_to_keep_an_archived_account(self) -> None:
        Account.objects.filter(pk=self.account.pk).update(
            archived_at=timezone.now(),
        )

        response = self.client.post(
            reverse('recurring:edit', args=[self.operation.pk]),
            self.edit_payload(),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Счёт в архиве — выберите другой счёт')
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.amount, Decimal('600.00'))

    def test_archiving_the_account_is_not_blocked(self) -> None:
        Account.objects.filter(pk=self.account.pk).update(
            balance=Decimal('0.00'),
        )

        response = self.client.post(
            reverse('finance_account:archive', args=[self.account.pk]),
        )

        self.assertEqual(response.status_code, 302)
        self.account.refresh_from_db()
        self.assertIsNotNone(self.account.archived_at)
        self.assertTrue(
            RecurringOperation.objects.filter(pk=self.operation.pk).exists(),
        )


class PauseResumeViewTests(LifecycleViewTestCase):
    """Pause, resume and complete are owner-only write actions."""

    def test_list_offers_the_lifecycle_actions(self) -> None:
        response = self.client.get(reverse('recurring:list'))

        self.assertContains(
            response,
            reverse('recurring:edit', args=[self.operation.pk]),
        )
        self.assertContains(
            response,
            reverse('recurring:pause', args=[self.operation.pk]),
        )
        self.assertContains(
            response,
            reverse('recurring:complete', args=[self.operation.pk]),
        )
        self.assertContains(response, 'Пауза')
        self.assertContains(response, 'Завершить')

    def test_pause_drops_future_dates_and_keeps_overdue(self) -> None:
        response = self.client.post(
            reverse('recurring:pause', args=[self.operation.pk]),
        )

        self.assertEqual(response.status_code, 302)
        self.operation.refresh_from_db()
        self.assertEqual(
            self.operation.status,
            RecurringOperationStatus.PAUSED,
        )
        self.assertFalse(self.future().exists())
        self.assertTrue(
            PlannedOperation.objects.filter(
                recurring=self.operation,
                due_date__lt=self.today(),
            ).exists(),
        )

    def test_pause_requires_post(self) -> None:
        response = self.client.get(
            reverse('recurring:pause', args=[self.operation.pk]),
        )

        self.assertEqual(response.status_code, 405)

    def test_pause_of_a_foreign_operation_is_not_found(self) -> None:
        outsider = UserFactory.create()
        self.client.force_login(outsider)

        response = self.client.post(
            reverse('recurring:pause', args=[self.operation.pk]),
        )

        self.assertEqual(response.status_code, 404)
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, RecurringOperationStatus.ACTIVE)

    def test_resume_page_asks_for_the_next_date(self) -> None:
        self.client.post(reverse('recurring:pause', args=[self.operation.pk]))

        response = self.client.get(
            reverse('recurring:resume', args=[self.operation.pk]),
        )

        self.assertContains(response, 'Дата следующего исполнения')
        self.assertContains(response, self.today().isoformat())

    def test_resume_plans_dates_from_the_new_date(self) -> None:
        self.client.post(reverse('recurring:pause', args=[self.operation.pk]))
        next_date = self.today() + timedelta(days=10)

        response = self.client.post(
            reverse('recurring:resume', args=[self.operation.pk]),
            {'next_date': next_date.isoformat()},
        )

        self.assertEqual(response.status_code, 302)
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, RecurringOperationStatus.ACTIVE)
        self.assertEqual(self.operation.start_date, next_date)
        anchors = list(
            self.future()
            .order_by('anchor_date')
            .values_list('anchor_date', flat=True),
        )
        self.assertEqual(anchors[0], next_date)

    def test_resume_refuses_a_past_date(self) -> None:
        self.client.post(reverse('recurring:pause', args=[self.operation.pk]))

        response = self.client.post(
            reverse('recurring:resume', args=[self.operation.pk]),
            {'next_date': (self.today() - timedelta(days=1)).isoformat()},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'не может быть в прошлом')
        self.operation.refresh_from_db()
        self.assertEqual(
            self.operation.status,
            RecurringOperationStatus.PAUSED,
        )

    def test_resume_of_an_active_operation_is_not_found(self) -> None:
        response = self.client.get(
            reverse('recurring:resume', args=[self.operation.pk]),
        )

        self.assertEqual(response.status_code, 404)

    def test_complete_keeps_history(self) -> None:
        response = self.client.post(
            reverse('recurring:complete', args=[self.operation.pk]),
        )

        self.assertEqual(response.status_code, 302)
        self.operation.refresh_from_db()
        self.assertEqual(
            self.operation.status,
            RecurringOperationStatus.COMPLETED,
        )
        self.assertFalse(self.future().exists())
        self.assertTrue(
            PlannedOperation.objects.filter(
                recurring=self.operation,
                due_date__lt=self.today(),
            ).exists(),
        )

    def test_complete_of_a_foreign_operation_is_not_found(self) -> None:
        outsider = UserFactory.create()
        self.client.force_login(outsider)

        response = self.client.post(
            reverse('recurring:complete', args=[self.operation.pk]),
        )

        self.assertEqual(response.status_code, 404)
        self.operation.refresh_from_db()
        self.assertEqual(self.operation.status, RecurringOperationStatus.ACTIVE)

    def test_pause_is_an_audited_user_operation(self) -> None:
        self.client.post(reverse('recurring:pause', args=[self.operation.pk]))

        entry = (
            AuditLog.objects.filter(
                kind=AuditOperationKind.RECURRING_OPERATION,
                model_name='recurring.RecurringOperation',
                action=AuditLog.Action.UPDATE,
            )
            .order_by('pk')
            .last()
        )
        if entry is None:
            self.fail('правка не попала в историю изменений')
        self.assertEqual(entry.object_name, 'Интернет')
        self.assertEqual(
            entry.diff['changed']['status'],
            {'old': 'active', 'new': 'paused'},
        )


class LifecycleRefusalTests(LifecycleViewTestCase):
    """Refused actions report themselves instead of raising."""

    def test_edit_of_a_completed_operation_reports_the_refusal(self) -> None:
        self.client.post(
            reverse('recurring:complete', args=[self.operation.pk]),
        )

        response = self.client.post(
            reverse('recurring:edit', args=[self.operation.pk]),
            self.edit_payload(),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'нельзя изменить')

    def test_pause_of_a_completed_operation_reports_the_refusal(self) -> None:
        self.client.post(
            reverse('recurring:complete', args=[self.operation.pk]),
        )

        response = self.client.post(
            reverse('recurring:pause', args=[self.operation.pk]),
            follow=True,
        )

        self.assertContains(response, 'только активную регулярную операцию')
        self.operation.refresh_from_db()
        self.assertEqual(
            self.operation.status,
            RecurringOperationStatus.COMPLETED,
        )

    def test_member_sees_no_lifecycle_actions(self) -> None:
        member = UserFactory.create()
        group = Group.objects.create(name='Семья')
        FamilyGroupMembership.objects.create(group=group, user=self.user)
        FamilyGroupMembership.objects.create(group=group, user=member)
        self.client.force_login(member)

        response = self.client.get(
            reverse('recurring:list'),
            {'group_id': str(group.pk)},
        )

        self.assertContains(response, 'Интернет')
        self.assertNotContains(
            response,
            reverse('recurring:edit', args=[self.operation.pk]),
        )


class EditCategoryAndCurrencyTests(LifecycleViewTestCase):
    """The edit screen shows what the rule already uses."""

    def test_form_preselects_the_saved_category(self) -> None:
        response = self.client.get(
            reverse('recurring:edit', args=[self.operation.pk]),
        )

        self.assertContains(
            response,
            f'<option value="{self.expense_category.pk}" selected',
        )

    def test_completed_rule_offers_no_edit_link(self) -> None:
        self.client.post(
            reverse('recurring:complete', args=[self.operation.pk]),
        )

        response = self.client.get(reverse('recurring:list'))

        self.assertNotContains(
            response,
            reverse('recurring:edit', args=[self.operation.pk]),
        )

    def test_account_change_keeps_the_past_currency_in_the_list(self) -> None:
        usd_account = AccountFactory.create(
            user=self.user,
            currency='USD',
            balance=Decimal('100.00'),
        )

        response = self.client.post(
            reverse('recurring:edit', args=[self.operation.pk]),
            self.edit_payload(account=str(usd_account.pk)),
            follow=True,
        )

        self.assertContains(response, '600.00 RUB')
        self.assertContains(response, '750.00 USD')


class ListQueryCountTests(LifecycleViewTestCase):
    """How many rows the screen prints does not set how many it reads."""

    def render(self) -> tuple[int, str]:
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse('recurring:list'))
        return len(queries), response.content.decode()

    def add_row(self, days: int) -> date:
        """One waiting date beyond the planning period, on its own terms."""
        anchor = self.today() + timedelta(days=days)
        PlannedOperation.objects.create(
            recurring=self.operation,
            anchor_date=anchor,
            due_date=anchor,
            amount=Decimal('600.00'),
            account=self.account,
            category=self.expense_category,
            currency='RUB',
        )
        return anchor

    def test_a_category_is_not_read_once_per_row(self) -> None:
        before, _ = self.render()

        added = [self.add_row(days) for days in (400, 430, 460)]
        after, content = self.render()

        for anchor in added:
            self.assertIn(anchor.strftime('%d.%m.%Y'), content)
        self.assertEqual(after, before)


class BrokenInputTests(LifecycleViewTestCase):
    """A typed value that is not a number is never a server error."""

    def planned(self) -> PlannedOperation:
        row = PlannedOperation.objects.filter(recurring=self.operation).first()
        if row is None:
            self.fail('плановых операций нет')
        return row

    def test_a_non_ascii_page_asks_for_the_first_page(self) -> None:
        response = self.client.get(
            reverse(
                'recurring:planned_link_candidates',
                args=[self.planned().pk],
            ),
            {'page': '\u00b2'},
        )

        self.assertEqual(response.status_code, 200)

    def test_a_page_far_beyond_the_database_limit_asks_for_the_first(
        self,
    ) -> None:
        response = self.client.get(
            reverse(
                'recurring:planned_link_candidates',
                args=[self.planned().pk],
            ),
            {'page': '100000000000000000000'},
        )

        self.assertEqual(response.status_code, 200)

    def test_a_non_ascii_date_keeps_the_text_terms_of_the_search(self) -> None:
        response = self.client.get(
            reverse(
                'recurring:planned_link_candidates',
                args=[self.planned().pk],
            ),
            {'q': '\u00b2.\u00b2.\u00b2'},
        )

        self.assertEqual(response.status_code, 200)

    def test_a_non_ascii_movement_choice_links_nothing(self) -> None:
        planned = self.planned()

        response = self.client.post(
            reverse('recurring:planned_link', args=[planned.pk]),
            {'transaction': '\u00b2'},
        )

        self.assertEqual(response.status_code, 302)
        planned.refresh_from_db()
        self.assertEqual(planned.status, PlannedOperationStatus.EXPECTED)


class ArchivedRowWarningTests(LifecycleViewTestCase):
    """The archive warns about a waiting date, never about history."""

    def setUp(self) -> None:
        super().setUp()
        live_account = AccountFactory.create(
            user=self.user,
            balance=Decimal('100.00'),
        )
        RecurringOperation.objects.filter(pk=self.operation.pk).update(
            account=live_account,
        )
        Account.objects.filter(pk=self.account.pk).update(
            archived_at=timezone.now(),
        )

    def a_row(self, status: str) -> PlannedOperation:
        row = PlannedOperation.objects.filter(recurring=self.operation).first()
        if row is None:
            self.fail('плановых операций нет')
        PlannedOperation.objects.filter(pk=row.pk).update(status=status)
        row.refresh_from_db()
        return row

    def test_a_fulfilled_row_of_an_archived_account_warns_nothing(self) -> None:
        self.a_row(PlannedOperationStatus.FULFILLED)

        response = self.client.get(
            reverse('recurring:list'),
            {'status': 'fulfilled'},
        )

        self.assertContains(response, self.operation.name)
        self.assertNotContains(
            response,
            'при подтверждении подставится действующий счёт',
        )

    def test_a_skipped_row_of_an_archived_account_warns_nothing(self) -> None:
        self.a_row(PlannedOperationStatus.SKIPPED)

        response = self.client.get(
            reverse('recurring:list'),
            {'status': 'skipped'},
        )

        self.assertContains(response, self.operation.name)
        self.assertNotContains(
            response,
            'при подтверждении подставится действующий счёт',
        )

    def test_a_waiting_row_still_warns_about_the_archive(self) -> None:
        response = self.client.get(reverse('recurring:list'))

        self.assertContains(
            response,
            'Счёт в архиве — при подтверждении подставится действующий счёт.',
        )


class ListToolbarFilterTests(RecurringViewTestCase):
    def setUp(self) -> None:
        super().setUp()
        today = timezone.localdate()
        self.internet = RecurringOperation.objects.create(
            user=self.user,
            name='Интернет Ростелеком',
            type=TransactionType.EXPENSE,
            amount=Decimal('650.00'),
            account=self.account,
            category=self.expense_category,
            start_date=today,
            interval=1,
            frequency_unit='months',
            roll_rule='none',
            stop_rule='never',
            status=RecurringOperationStatus.ACTIVE,
        )
        self.salary = RecurringOperation.objects.create(
            user=self.user,
            name='Зарплата аванс',
            type=TransactionType.INCOME,
            amount=Decimal('60000.00'),
            account=self.account,
            category=self.income_category,
            start_date=today + timedelta(days=5),
            interval=1,
            frequency_unit='months',
            roll_rule='none',
            stop_rule='never',
            status=RecurringOperationStatus.ACTIVE,
        )

    def test_search_filters_planned_and_rules(self) -> None:
        response = self.client.get(
            reverse('recurring:list'),
            {'q': 'ростелеком'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Интернет Ростелеком')
        self.assertNotContains(response, 'Зарплата аванс')

    def test_type_filter_narrows_to_incomes(self) -> None:
        response = self.client.get(
            reverse('recurring:list'),
            {'type': TransactionType.INCOME},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Зарплата аванс')
        self.assertNotContains(response, 'Интернет Ростелеком')

    def test_window_filter_limits_future_dates(self) -> None:
        response = self.client.get(
            reverse('recurring:list'),
            {'window': '30'},
        )

        self.assertEqual(response.status_code, 200)
        cutoff = timezone.localdate() + timedelta(days=30)
        for group in response.context['board'].groups:
            for row in group.rows:
                self.assertLessEqual(row.due_date, cutoff)

    def test_list_loads_cache_busted_recurring_css(self) -> None:
        response = self.client.get(reverse('recurring:list'))

        self.assertContains(response, 'recurring/css/recurring.css?v=')

    def test_amounts_format_thousands_and_month_head_has_no_count(
        self,
    ) -> None:
        response = self.client.get(reverse('recurring:list'))

        self.assertContains(response, '60 000.00 RUB')
        self.assertNotContains(response, 'recurring-group-count')

    def test_finances_row_links_to_matched_recurring_schedule(self) -> None:
        today = timezone.localdate()
        linked_tx = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.income_category,
            type=TransactionType.INCOME,
            amount=Decimal('60000.00'),
            date=timezone.now(),
        )
        PlannedOperation.objects.create(
            recurring=self.salary,
            anchor_date=today,
            due_date=today,
            amount=Decimal('60000.00'),
            account=self.account,
            currency=self.account.currency,
            category=self.income_category,
            status=PlannedOperationStatus.FULFILLED,
            transaction=linked_tx,
        )

        response = self.client.get(reverse('finances'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'finances-recurring-link')
        self.assertContains(response, 'Зарплата аванс')

    def test_create_page_explains_picking_planned_operation(self) -> None:
        response = self.client.get(reverse('finances_create'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Чтобы связать финансовую операцию с регулярной — выберите её',
        )

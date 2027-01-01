from datetime import UTC, date, datetime
from decimal import Decimal
from typing import ClassVar, cast
from unittest import mock

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.budget.services.budget import MonthBudgetDict
from hasta_la_vista_money.core.timezones import user_month_bounds
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User

TODAY = date(2026, 2, 10)
CURRENT_MONTH = date(2026, 2, 1)


class BudgetPaceServiceTest(TestCase):
    user: ClassVar[User]
    account: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='budget-pace-service-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )

    def setUp(self) -> None:
        self.service = ApplicationContainer().budget.budget_service()
        self.category = Category.objects.create(
            user=self.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        patcher = mock.patch(
            'hasta_la_vista_money.budget.services.budget.local_date',
            return_value=TODAY,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _moment(self, month: date, day: int = 10) -> datetime:
        return datetime(
            month.year,
            month.month,
            day,
            12,
            0,
            tzinfo=timezone.get_current_timezone(),
        )

    def _expense(
        self,
        category: Category,
        amount: str,
        month: date,
    ) -> Transaction:
        return Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal(amount),
            date=self._moment(month),
        )

    def test_flexible_category_gets_daily_allowance_and_fast_pace(self) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.category,
            period=CURRENT_MONTH,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        self._expense(self.category, '700.00', CURRENT_MONTH)

        data = self.service.get_month_budget(
            user=self.user,
            month=CURRENT_MONTH,
            currency='RUB',
        )

        self.assertEqual(data['remaining_days'], 19)
        self.assertEqual(
            data['header_daily_allowance'],
            Decimal('15.79'),
        )
        node = data['flexible_categories'][0]
        self.assertEqual(node['daily_allowance'], Decimal('15.79'))
        self.assertTrue(node['is_fast_pace'])

    def test_mandatory_category_has_no_pace(self) -> None:
        self.category.is_mandatory = True
        self.category.save(update_fields=['is_mandatory'])
        Budget.objects.create(
            user=self.user,
            category=self.category,
            period=CURRENT_MONTH,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        self._expense(self.category, '700.00', CURRENT_MONTH)

        data = self.service.get_month_budget(
            user=self.user,
            month=CURRENT_MONTH,
            currency='RUB',
        )

        node = data['mandatory_categories'][0]
        self.assertIsNone(node['daily_allowance'])
        self.assertFalse(node['is_fast_pace'])
        self.assertIsNone(data['header_daily_allowance'])

    def test_income_category_has_no_pace(self) -> None:
        income = Category.objects.create(
            user=self.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        Budget.objects.create(
            user=self.user,
            category=income,
            period=CURRENT_MONTH,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=income,
            type=TransactionType.INCOME,
            amount=Decimal('700.00'),
            date=self._moment(CURRENT_MONTH),
        )

        data = self.service.get_month_budget(
            user=self.user,
            month=CURRENT_MONTH,
            currency='RUB',
        )

        node = data['income_categories'][0]
        self.assertIsNone(node['daily_allowance'])
        self.assertFalse(node['is_fast_pace'])
        self.assertIsNone(data['header_daily_allowance'])

    def test_other_months_have_no_pace(self) -> None:
        for month in (date(2026, 1, 1), date(2026, 3, 1)):
            with self.subTest(month=month):
                Budget.objects.update_or_create(
                    user=self.user,
                    category=self.category,
                    period=month,
                    currency='RUB',
                    defaults={'amount_limit': Decimal('1000.00')},
                )
                self._expense(self.category, '700.00', month)

                data = self.service.get_month_budget(
                    user=self.user,
                    month=month,
                    currency='RUB',
                )

                self.assertEqual(data['remaining_days'], 0)
                self.assertIsNone(data['header_daily_allowance'])
                node = data['flexible_categories'][0]
                self.assertIsNone(node['daily_allowance'])
                self.assertFalse(node['is_fast_pace'])

    def test_header_falls_back_to_overall_limit_without_flexible_plans(
        self,
    ) -> None:
        Budget.objects.create(
            user=self.user,
            period=CURRENT_MONTH,
            currency='RUB',
            amount_limit=Decimal('3000.00'),
        )
        self._expense(self.category, '700.00', CURRENT_MONTH)

        data = self.service.get_month_budget(
            user=self.user,
            month=CURRENT_MONTH,
            currency='RUB',
        )

        self.assertEqual(
            data['header_daily_allowance'],
            Decimal('121.05'),
        )


class BudgetPaceViewTest(TestCase):
    user: ClassVar[User]
    account: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='budget-pace-view-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.category = Category.objects.create(
            user=self.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        patcher = mock.patch(
            'hasta_la_vista_money.budget.services.budget.local_date',
            return_value=TODAY,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _moment(self, month: date, day: int = 10) -> datetime:
        return datetime(
            month.year,
            month.month,
            day,
            12,
            0,
            tzinfo=timezone.get_current_timezone(),
        )

    def _expense(
        self,
        category: Category,
        amount: str,
        month: date,
    ) -> Transaction:
        return Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal(amount),
            date=self._moment(month),
        )

    def _metrics_html(self, content: str, category_id: int) -> str:
        start = content.index(f'id="budget-row-metrics-{category_id}"')
        end = content.index(
            f'id="budget-row-form-{category_id}"',
            start,
        )
        return content[start:end]

    def test_current_month_shows_daily_allowance_and_fast_pace(self) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.category,
            period=CURRENT_MONTH,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        self._expense(self.category, '700.00', CURRENT_MONTH)

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '~15.79 RUB/день · 19 дн.')
        metrics = self._metrics_html(
            response.content.decode(),
            self.category.pk,
        )
        self.assertIn('~15.79 RUB/день', metrics)
        self.assertIn('Быстрее темпа', metrics)

    def test_mandatory_category_row_hides_pace(self) -> None:
        self.category.is_mandatory = True
        self.category.save(update_fields=['is_mandatory'])
        Budget.objects.create(
            user=self.user,
            category=self.category,
            period=CURRENT_MONTH,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        self._expense(self.category, '700.00', CURRENT_MONTH)

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, 200)
        metrics = self._metrics_html(
            response.content.decode(),
            self.category.pk,
        )
        self.assertNotIn('/день', metrics)
        self.assertNotIn('Быстрее темпа', metrics)
        self.assertNotContains(response, '· 19 дн.')

    def test_other_months_hide_pace(self) -> None:
        for month in (date(2026, 1, 1), date(2026, 3, 1)):
            with self.subTest(month=month):
                Budget.objects.update_or_create(
                    user=self.user,
                    category=self.category,
                    period=month,
                    currency='RUB',
                    defaults={'amount_limit': Decimal('1000.00')},
                )
                self._expense(self.category, '700.00', month)
                query = f'{month.year:04d}-{month.month:02d}'

                response = self.client.get(
                    reverse('budget:list'),
                    {'month': query},
                )

                self.assertEqual(response.status_code, 200)
                metrics = self._metrics_html(
                    response.content.decode(),
                    self.category.pk,
                )
                self.assertNotIn('/день', metrics)
                self.assertNotIn('Быстрее темпа', metrics)
                self.assertNotContains(response, '· 19 дн.')

    def test_htmx_save_updates_daily_allowance_badge_and_header(self) -> None:
        root = self.category
        child = Category.objects.create(
            user=self.user,
            name='Cafe',
            type=TransactionType.EXPENSE,
            parent_category=root,
        )
        Budget.objects.create(
            user=self.user,
            category=child,
            period=CURRENT_MONTH,
            currency='RUB',
            amount_limit=Decimal('5000.00'),
        )
        self._expense(child, '700.00', CURRENT_MONTH)

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': '2026-02',
                'category_id': str(child.pk),
                'amount_limit': '1000',
                'alert_threshold': '80',
                'currency': 'RUB',
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        child_metrics = self._metrics_html(content, child.pk)
        self.assertIn('~15.79 RUB/день', child_metrics)
        self.assertIn('Быстрее темпа', child_metrics)
        parent_metrics = self._metrics_html(content, root.pk)
        self.assertIn('~15.79 RUB/день', parent_metrics)
        self.assertIn('Быстрее темпа', parent_metrics)
        self.assertRegex(
            content,
            r'<section[^>]*id="budget-summary"[^>]*hx-swap-oob="true"',
        )
        self.assertIn('~15.79 RUB/день · 19 дн.', content)


class BudgetPaceFamilyTimezoneTest(TestCase):
    def setUp(self) -> None:
        self.moscow = User.objects.create_user(
            username='pace-tz-moscow',
            password='pass',  # nosec B106: test-only password
            timezone_name='Europe/Moscow',
        )
        self.la = User.objects.create_user(
            username='pace-tz-la',
            password='pass',  # nosec B106: test-only password
            timezone_name='America/Los_Angeles',
        )
        self.group = Group.objects.create(name='Pace timezone family')
        FamilyGroupMembership.objects.create(
            group=self.group,
            user=self.moscow,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=self.group, user=self.la)
        self.account = Account.objects.create(
            user=self.moscow,
            name_account='Moscow card',
            currency='RUB',
        )
        self.category = Category.objects.create(
            user=self.moscow,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        self.service = ApplicationContainer().budget.budget_service()
        self.rule = ApplicationContainer().notifications.budget_limit_rule()

    def _month_budget(self, user: User) -> MonthBudgetDict:
        return cast(
            'MonthBudgetDict',
            self.service.get_month_budget(
                user=user,
                month=date(2026, 10, 1),
                currency='RUB',
                users=[self.moscow, self.la],
                group=self.group,
                family_scope=True,
            ),
        )

    def test_family_burn_rate_uses_category_owner_timezone(self) -> None:
        Budget.objects.create(
            user=self.moscow,
            category=self.category,
            period=date(2026, 10, 1),
            currency='RUB',
            amount_limit=Decimal('1000.00'),
            alert_threshold=80,
        )
        Transaction.objects.create(
            user=self.moscow,
            account=self.account,
            category=self.category,
            type=TransactionType.EXPENSE,
            amount=Decimal('550.00'),
            date=datetime(2026, 10, 5, 12, 0, tzinfo=UTC),
        )
        now = datetime(2026, 10, 5, 23, 0, tzinfo=UTC)

        with mock.patch(
            'hasta_la_vista_money.core.timezones.timezone.now',
            return_value=now,
        ):
            data = self._month_budget(self.la)

        node = data['flexible_categories'][0]
        self.assertEqual(node['category_id'], self.category.pk)
        self.assertTrue(node['is_fast_pace'])
        self.assertEqual(node['daily_allowance'], Decimal('17.31'))

        results = self.rule.evaluate(
            [self.la, self.moscow],
            mock.MagicMock(),
            date(2026, 10, 5),
            now=now,
            is_family=True,
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].payload['state'], 'burn_rate')

    def test_family_category_fact_uses_owner_local_month_bounds(self) -> None:
        Budget.objects.create(
            user=self.moscow,
            category=self.category,
            period=date(2026, 10, 1),
            currency='RUB',
            amount_limit=Decimal('1000.00'),
            alert_threshold=80,
        )
        Transaction.objects.create(
            user=self.moscow,
            account=self.account,
            category=self.category,
            type=TransactionType.EXPENSE,
            amount=Decimal('550.00'),
            date=datetime(2026, 10, 1, 2, 0, tzinfo=UTC),
        )
        Transaction.objects.create(
            user=self.moscow,
            account=self.account,
            category=self.category,
            type=TransactionType.EXPENSE,
            amount=Decimal('850.00'),
            date=datetime(2026, 10, 15, 12, 0, tzinfo=UTC),
        )
        self.moscow.timezone_name = 'America/Los_Angeles'
        self.moscow.save(update_fields=['timezone_name'])
        now = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)

        with mock.patch(
            'hasta_la_vista_money.core.timezones.timezone.now',
            return_value=now,
        ):
            data = self._month_budget(self.la)

        self.assertEqual(data['expense_fact'], Decimal('850.00'))
        results = self.rule.evaluate(
            [self.la, self.moscow],
            mock.MagicMock(),
            date(2026, 10, 15),
            now=now,
            is_family=True,
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].payload['fact'], '850.00')

    def test_user_month_bounds_clamps_lower_boundary_in_moscow(self) -> None:
        start, end = user_month_bounds(self.moscow, date(1, 1, 1))

        self.assertEqual(start, datetime.min.replace(tzinfo=UTC))
        self.assertEqual((end.year, end.month, end.day), (1, 1, 31))
        self.assertGreater(end, start)

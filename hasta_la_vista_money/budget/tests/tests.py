import json
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.apps import BudgetConfig
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.budget.presentation import build_budget_matrix_context
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    SystemCategoryKind,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership

User = get_user_model()


class BudgetConfigTest(TestCase):
    def test_app_config(self) -> None:
        self.assertEqual(BudgetConfig.name, 'hasta_la_vista_money.budget')


class BudgetModelTest(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            username='testuser',
            password='pass',  # nosec B106: test-only password
        )
        self.date = date(2024, 1, 1)
        self.category = Category.objects.create(
            user=self.user,
            name='Test Category',
            type=TransactionType.EXPENSE,
        )
        self.budget = Budget.objects.create(
            user=self.user,
            period=self.date,
            category=self.category,
            amount_limit=500,
            alert_threshold=75,
        )

    def test_budget_str(self) -> None:
        self.assertIn(str(self.user), str(self.budget))
        self.assertIn(str(self.date), str(self.budget))


class BudgetUrlsTest(TestCase):
    def test_urls_resolve(self) -> None:
        self.assertEqual(resolve('/budget/').view_name, 'budget:list')
        self.assertEqual(
            resolve('/budget/save-planning/').view_name,
            'budget:save_planning',
        )
        self.assertEqual(
            resolve('/budget/save-limit/').view_name,
            'budget:save_limit',
        )


class BudgetPresentationTest(TestCase):
    def test_budget_matrix_defaults_to_current_month_window(self) -> None:
        months = [
            date(2025, 11, 1),
            date(2025, 12, 1),
            date(2026, 1, 1),
            date(2026, 2, 1),
            date(2026, 3, 1),
            date(2026, 4, 1),
            date(2026, 5, 1),
            date(2026, 6, 1),
            date(2026, 7, 1),
            date(2026, 8, 1),
            date(2026, 9, 1),
            date(2026, 10, 1),
        ]

        context = build_budget_matrix_context(
            table_type=TransactionType.EXPENSE,
            months=months,
            rows=[],
            total_fact=[0] * len(months),
            total_plan=[0] * len(months),
            current_date=date(2026, 5, 26),
        )

        self.assertEqual(context['budget_visible_start'], constants.SIX)
        self.assertEqual(context['budget_visible_default'], constants.SIX)
        self.assertEqual(context['budget_visible_range'], '6')
        self.assertEqual(context['budget_months'][0], date(2025, 11, 1))
        self.assertFalse(
            context['budget_month_columns'][5]['is_visible_default'],
        )
        self.assertTrue(
            context['budget_month_columns'][6]['is_visible_default'],
        )

    def test_budget_matrix_all_range_shows_history(self) -> None:
        months = [
            date(2026, 1, 1),
            date(2026, 2, 1),
            date(2026, 3, 1),
        ]

        context = build_budget_matrix_context(
            table_type=TransactionType.EXPENSE,
            months=months,
            rows=[],
            total_fact=[0] * len(months),
            total_plan=[0] * len(months),
            current_date=date(2026, 3, 26),
            selected_range='all',
        )

        self.assertEqual(context['budget_visible_start'], constants.ZERO)
        self.assertEqual(context['budget_visible_default'], len(months))
        self.assertEqual(context['budget_visible_range'], 'all')
        self.assertTrue(
            all(
                column['is_visible_default']
                for column in context['budget_month_columns']
            ),
        )


class BudgetViewsTest(TestCase):
    def setUp(self) -> None:
        self.client = Client()
        self.user = User.objects.create_user(
            username='testuser',
            password='pass',  # nosec B106: test-only password
        )
        self.client.force_login(self.user)
        self.date = date(2024, 1, 1)

    def test_budget_view_ignores_future_transaction_month(self) -> None:
        current_month = timezone.localdate().replace(day=1)
        future_month = (current_month + timedelta(days=32)).replace(day=1)
        category = Category.objects.create(
            user=self.user,
            name='Future Food',
            type=TransactionType.EXPENSE,
        )
        account = Account.objects.create(
            user=self.user,
            name_account='Future account',
            currency='RUB',
        )
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=datetime(
                future_month.year,
                future_month.month,
                10,
                tzinfo=timezone.get_current_timezone(),
            ),
        )

        response = self.client.get(reverse('budget:list'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        months = response.context['months']
        self.assertEqual(months[-1], current_month)
        self.assertNotIn(future_month, months)
        self.assertEqual(
            response.context['budget_limit_overview']['current_month'],
            current_month,
        )

    def test_budget_view_get(self) -> None:
        response = self.client.get(reverse('budget:list'))
        self.assertIn(response.status_code, [200, 302])
        if (
            response.status_code == constants.SUCCESS_CODE
            and response.context is not None
        ):
            self.assertIn('chart_data', response.context)
            chart_data = response.context['chart_data']
            self.assertIn('chart_plan_execution_income', chart_data)
            self.assertIn('chart_plan_execution_expense', chart_data)

    def test_budget_view_renders_family_scope_choice(self) -> None:
        group = Group.objects.create(name='Семья')
        self.user.groups.add(group)
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )

        response = self.client.get(reverse('budget:list'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Семья')
        self.assertContains(response, '?scope=family')

    def test_budget_view_without_group_has_no_family_scope(self) -> None:
        response = self.client.get(reverse('budget:list'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotContains(response, '?scope=family')
        self.assertFalse(Group.objects.exists())

    def test_first_budget_form_creates_current_month_budget(self) -> None:
        current_month = timezone.localdate().replace(day=1)

        page = self.client.get(reverse('budget:list'))

        self.assertEqual(page.status_code, constants.SUCCESS_CODE)
        self.assertContains(
            page,
            f'name="month" value="{current_month.isoformat()}"',
        )
        self.assertContains(page, 'name="amount_limit"')
        self.assertFalse(Budget.objects.exists())

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'category_id': '',
                'month': current_month.isoformat(),
                'amount_limit': '1500',
                'alert_threshold': '80',
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        saved = Budget.objects.get(
            user=self.user,
            category__isnull=True,
            period=current_month,
            currency='RUB',
        )
        self.assertEqual(saved.amount_limit, Decimal('1500.00'))

    def test_budget_view_group_id_narrows_scope_to_group(self) -> None:
        member_a = User.objects.create_user(
            username='budget-group-a',
            password='pass',  # nosec B106: test-only password
        )
        member_b = User.objects.create_user(
            username='budget-group-b',
            password='pass',  # nosec B106: test-only password
        )
        group_a = Group.objects.create(name='Group A')
        group_b = Group.objects.create(name='Group B')
        for group, member in ((group_a, member_a), (group_b, member_b)):
            FamilyGroupMembership.objects.create(group=group, user=self.user)
            FamilyGroupMembership.objects.create(
                group=group,
                user=member,
            )
        Budget.objects.create(
            user=self.user,
            category=None,
            period=self.date,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )
        Budget.objects.create(
            user=member_b,
            category=None,
            period=self.date,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
        )

        response = self.client.get(
            reverse('budget:list'),
            {'group_id': str(group_a.pk)},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        monthly_limits = response.context['budget_limit_overview'][
            'monthly_limits'
        ]
        self.assertEqual(
            monthly_limits[0]['limit'],
            Decimal(0),
        )
        self.assertContains(
            response,
            f'group_id={group_a.pk}',
        )
        self.assertContains(
            response,
            f'name="group_id" value="{group_a.pk}"',
        )

    def test_budget_view_group_limit_uses_group_budget(self) -> None:
        group = Group.objects.create(name='Group with ceiling')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        Budget.objects.create(
            user=self.user,
            category=None,
            period=self.date,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )
        Budget.objects.create(
            group=group,
            category=None,
            period=self.date,
            currency='RUB',
            amount_limit=Decimal('25000.00'),
        )

        response = self.client.get(
            reverse('budget:list'),
            {'group_id': str(group.pk)},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        monthly_limits = response.context['budget_limit_overview'][
            'monthly_limits'
        ]
        self.assertEqual(
            monthly_limits[0]['limit'],
            Decimal('25000.00'),
        )

    def test_budget_view_family_scope_ambiguous_group_hides_family_limit(
        self,
    ) -> None:
        for index in range(2):
            group = Group.objects.create(name=f'Read ambiguous {index}')
            FamilyGroupMembership.objects.create(
                group=group,
                user=self.user,
                role=FamilyGroupMembership.Role.OWNER,
            )
        Budget.objects.create(
            user=self.user,
            category=None,
            period=self.date,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )

        response = self.client.get(
            reverse('budget:list'),
            {'scope': 'family'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['budget_scope'], 'family')
        monthly_limits = response.context['budget_limit_overview'][
            'monthly_limits'
        ]
        item = next(
            limit for limit in monthly_limits if limit['period'] == self.date
        )
        self.assertEqual(item['limit'], Decimal(0))
        self.assertEqual(item['status'], 'empty')

    def test_save_limit_family_scope_without_accessible_group_rejected(
        self,
    ) -> None:
        other_user = User.objects.create_user(
            username='family-owner-other',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Lost access family')
        membership = FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=group,
            user=other_user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        membership.delete()

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': self.date.isoformat(),
                'amount_limit': '30000.00',
                'alert_threshold': '80',
                'category_id': '',
                'scope': 'family',
                'currency': 'RUB',
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Budget.objects.exists())

    def test_save_limit_family_requires_single_group_when_unselected(
        self,
    ) -> None:
        for index in range(2):
            group = Group.objects.create(name=f'Ambiguous family {index}')
            FamilyGroupMembership.objects.create(
                group=group,
                user=self.user,
                role=FamilyGroupMembership.Role.OWNER,
            )

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': self.date.isoformat(),
                'amount_limit': '30000.00',
                'alert_threshold': '80',
                'category_id': '',
                'scope': 'family',
                'currency': 'RUB',
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Budget.objects.exists())

    def test_save_limit_family_rejects_invalid_or_foreign_group_id(
        self,
    ) -> None:
        own_group = Group.objects.create(name='Own family')
        FamilyGroupMembership.objects.create(
            group=own_group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        other_user = User.objects.create_user(
            username='foreign-limit-user',
            password='pass',  # nosec B106: test-only password
        )
        foreign_group = Group.objects.create(name='Foreign limit family')
        FamilyGroupMembership.objects.create(
            group=foreign_group,
            user=other_user,
            role=FamilyGroupMembership.Role.OWNER,
        )

        for raw_group_id in ('abc', '0', str(foreign_group.pk)):
            with self.subTest(raw_group_id=raw_group_id):
                response = self.client.post(
                    reverse('budget:save_limit'),
                    {
                        'month': self.date.isoformat(),
                        'amount_limit': '30000.00',
                        'alert_threshold': '80',
                        'category_id': '',
                        'scope': 'family',
                        'group_id': raw_group_id,
                        'currency': 'RUB',
                    },
                    content_type='application/json',
                )
                self.assertEqual(response.status_code, 400)
                self.assertFalse(Budget.objects.exists())

    def test_save_limit_family_single_group_saves_group_budget(
        self,
    ) -> None:
        group = Group.objects.create(name='Only family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': self.date.isoformat(),
                'amount_limit': '30000.00',
                'alert_threshold': '80',
                'category_id': '',
                'scope': 'family',
                'currency': 'RUB',
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        saved = Budget.objects.get(category__isnull=True)
        self.assertEqual(saved.group, group)
        self.assertIsNone(saved.user_id)
        self.assertEqual(saved.amount_limit, Decimal('30000.00'))

    def test_save_limit_htmx_keeps_selected_group_scope(self) -> None:
        member_a = User.objects.create_user(
            username='limit-group-a',
            password='pass',  # nosec B106: test-only password
        )
        member_b = User.objects.create_user(
            username='limit-group-b',
            password='pass',  # nosec B106: test-only password
        )
        group_a = Group.objects.create(name='Limit Group A')
        group_b = Group.objects.create(name='Limit Group B')
        for group, member in ((group_a, member_a), (group_b, member_b)):
            FamilyGroupMembership.objects.create(group=group, user=self.user)
            FamilyGroupMembership.objects.create(
                group=group,
                user=member,
            )
        Budget.objects.create(
            user=member_b,
            category=None,
            period=self.date,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
        )

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': self.date.isoformat(),
                'amount_limit': '30000.00',
                'alert_threshold': '80',
                'category_id': '',
                'scope': 'family',
                'group_id': str(group_a.pk),
                'currency': 'RUB',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        saved_limit = Budget.objects.get(
            group=group_a,
            user__isnull=True,
            category=None,
            period=self.date,
            currency='RUB',
        )
        self.assertEqual(saved_limit.amount_limit, Decimal('30000.00'))
        self.assertFalse(
            Budget.objects.filter(
                user=self.user,
                category=None,
                period=self.date,
                currency='RUB',
            ).exists(),
        )
        self.assertContains(
            response,
            f'name="group_id" value="{group_a.pk}"',
        )
        self.assertContains(response, '30000')
        self.assertNotContains(response, '50000')

    def test_budget_view_ignores_invalid_or_foreign_group_id(self) -> None:
        other_user = User.objects.create_user(
            username='budget-other',
            password='pass',  # nosec B106: test-only password
        )
        foreign_group = Group.objects.create(name='Foreign Group')
        FamilyGroupMembership.objects.create(
            group=foreign_group,
            user=other_user,
        )

        for raw_group_id in ('abc', '²', str(foreign_group.pk), '0'):
            with self.subTest(raw_group_id=raw_group_id):
                response = self.client.get(
                    reverse('budget:list'),
                    {'group_id': raw_group_id, 'scope': 'my'},
                )
                self.assertEqual(response.status_code, constants.SUCCESS_CODE)
                self.assertEqual(response.context['budget_scope'], 'my')

    def test_expense_table_range_buttons_render(self) -> None:
        Category.objects.create(
            user=self.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )

        response = self.client.get(reverse('budget:expense_table'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(
            response,
            'hx-get="/budget/expenses/?scope=my&range=6"',
        )
        self.assertContains(
            response,
            'hx-get="/budget/expenses/?scope=my&range=all"',
        )

    def test_expense_table_hx_range_all_marks_all_active(self) -> None:
        Category.objects.create(
            user=self.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )

        response = self.client.get(
            f'{reverse("budget:expense_table")}?range=all',
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'data-budget-range="all"', count=0)
        self.assertContains(response, 'range=all')

    def test_save_planning_rejects_invalid_category_id(self) -> None:
        for raw_category_id in (0, '0', 'abc'):
            with self.subTest(raw_category_id=raw_category_id):
                response = self.client.post(
                    reverse('budget:save_planning'),
                    {
                        'category_id': raw_category_id,
                        'month': self.date.isoformat(),
                        'type': 'expense',
                        'amount': '100',
                    },
                    content_type='application/json',
                )

                self.assertEqual(response.status_code, 400)
                self.assertFalse(Budget.objects.exists())

    def test_save_limit_rejects_invalid_category_id(self) -> None:
        existing = Budget.objects.create(
            user=self.user,
            category=None,
            period=self.date,
            currency='RUB',
            amount_limit=Decimal('5000.00'),
        )
        for raw_category_id in (0, '0', 'abc'):
            with self.subTest(raw_category_id=raw_category_id):
                response = self.client.post(
                    reverse('budget:save_limit'),
                    {
                        'category_id': raw_category_id,
                        'month': self.date.isoformat(),
                        'amount_limit': '100',
                        'alert_threshold': '80',
                    },
                    content_type='application/json',
                )

                self.assertEqual(response.status_code, 400)
                existing.refresh_from_db()
                self.assertEqual(
                    existing.amount_limit,
                    Decimal('5000.00'),
                )
                self.assertEqual(Budget.objects.count(), 1)

    def test_save_planning_rejects_system_category(self) -> None:
        system_category = Category.objects.get(
            user=self.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
        )

        response = self.client.post(
            reverse('budget:save_planning'),
            {
                'category_id': system_category.pk,
                'month': self.date.isoformat(),
                'type': 'expense',
                'amount': '100',
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Budget.objects.exists())

    def test_save_limit_rejects_system_category(self) -> None:
        system_category = Category.objects.get(
            user=self.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
        )

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'category_id': system_category.pk,
                'month': self.date.isoformat(),
                'amount_limit': '100',
                'alert_threshold': '80',
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Budget.objects.exists())

    def test_save_planning_post(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Test Category',
            type=TransactionType.EXPENSE,
        )
        response = self.client.post(
            reverse('budget:save_planning'),
            {
                'category_id': category.id,
                'month': self.date.isoformat(),
                'type': 'expense',
                'amount': 123,
            },
            content_type='application/json',
        )
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertIn('success', response.json())
        self.assertIn('amount', response.json())
        saved = Budget.objects.get(category=category)
        self.assertEqual(saved.amount_limit, Decimal('123.00'))
        self.assertEqual(saved.period, self.date)
        self.assertEqual(saved.user, self.user)
        self.assertEqual(saved.currency, 'RUB')

    def test_budget_amount_forms_accept_localized_values(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        for language in ('ru-RU', 'en'):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            for value, expected in (
                ('80343.58', Decimal('80343.58')),
                ('80343,59', Decimal('80343.59')),
                ('80\u202f343,60', Decimal('80343.60')),
            ):
                with self.subTest(language=language, value=value):
                    for endpoint, field in (
                        ('save_planning', 'amount'),
                        ('save_limit', 'amount_limit'),
                    ):
                        response = self.client.post(
                            reverse(f'budget:{endpoint}'),
                            {
                                'category_id': category.pk,
                                'month': self.date.isoformat(),
                                'type': 'expense',
                                field: value,
                            },
                            HTTP_HX_REQUEST='true',
                        )
                        self.assertEqual(response.status_code, 200)
                        self.assertContains(response, 'inputmode="decimal"')
                        self.assertContains(
                            response,
                            'data-budget-amount-error',
                        )
                    self.assertEqual(
                        Budget.objects.get(category=category).amount_limit,
                        expected,
                    )

    def test_invalid_budget_amount_displays_field_error_without_saving(
        self,
    ) -> None:
        plan_category = Category.objects.create(
            user=self.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        limit_category = Category.objects.create(
            user=self.user,
            name='Transport',
            type=TransactionType.EXPENSE,
        )
        plan = Budget.objects.create(
            user=self.user,
            category=plan_category,
            period=self.date,
            amount_limit=Decimal('15.10'),
        )
        limit = Budget.objects.create(
            user=self.user,
            category=limit_category,
            period=self.date,
            amount_limit=Decimal('20.20'),
        )
        for field, endpoint, category in (
            ('amount', 'save_planning', plan_category),
            ('amount_limit', 'save_limit', limit_category),
        ):
            for language, invalid_message in (
                ('ru-RU', 'Введите число.'),
                ('en', 'Enter a number.'),
            ):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                for value in ('abc', '1,234', '10000000000', '-1,00'):
                    with self.subTest(field=field, value=value):
                        response = self.client.post(
                            reverse(f'budget:{endpoint}'),
                            {
                                'category_id': category.pk,
                                'month': self.date.isoformat(),
                                'type': 'expense',
                                field: value,
                            },
                            HTTP_HX_REQUEST='true',
                        )
                        self.assertEqual(response.status_code, 400)
                        message = response.json()[field][0]
                        self.assertTrue(message)
                        if value == 'abc':
                            self.assertEqual(message, invalid_message)
                        self.assertEqual(
                            json.loads(response['HX-Trigger'])[
                                'budget:amount-error'
                            ],
                            {'field': field, 'message': message},
                        )
                        plan.refresh_from_db()
                        limit.refresh_from_db()
                        self.assertEqual(plan.amount_limit, Decimal('15.10'))
                        self.assertEqual(limit.amount_limit, Decimal('20.20'))

    def test_save_planning_family_scope_uses_category_owner(self) -> None:
        member = User.objects.create_user(
            username='family-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Budget family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        category = Category.objects.create(
            user=member,
            name='Shared food',
            type=TransactionType.EXPENSE,
        )

        response = self.client.post(
            reverse('budget:save_planning'),
            {
                'category_id': category.id,
                'month': self.date.isoformat(),
                'type': TransactionType.EXPENSE,
                'amount': 321,
                'scope': 'family',
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        saved = Budget.objects.get(category=category)
        self.assertEqual(saved.user, member)
        self.assertEqual(saved.amount_limit, Decimal('321.00'))
        self.assertEqual(saved.period, self.date)

    def test_save_budget_limit_post(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'category_id': category.id,
                'month': self.date.isoformat(),
                'amount_limit': 1000,
                'alert_threshold': 85,
            },
            content_type='application/json',
        )
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertIn('success', response.json())
        self.assertEqual(
            Budget.objects.get(category=category).alert_threshold,
            85,
        )

    def test_save_overall_budget_limit_htmx_uses_month_start(self) -> None:
        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'category_id': '',
                'month': '2024-05-24',
                'amount_limit': 2000,
                'alert_threshold': 80,
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertTrue(
            Budget.objects.filter(
                user=self.user,
                category__isnull=True,
                period=date(2024, 5, 1),
                amount_limit=2000,
            ).exists(),
        )
        self.assertContains(response, 'value="2000,00"')

    def test_budget_view_no_dates(self) -> None:
        self.client.logout()
        user2 = User.objects.create_user(
            username='user2',
            password='pass',  # nosec B106: test-only password
        )
        self.client.force_login(user2)
        response = self.client.get(reverse('budget:list'))
        self.assertIn(response.status_code, [200, 302])
        if (
            response.status_code == constants.SUCCESS_CODE
            and response.context is not None
        ):
            self.assertIn('chart_data', response.context)
            chart_data = response.context['chart_data']
            self.assertIn('chart_plan_execution_income', chart_data)

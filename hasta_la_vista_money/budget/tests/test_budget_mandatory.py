"""Tests for mandatory budget sections and category toggle."""

import re
from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar, cast

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.budget.services.budget import MonthBudgetDict
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    SystemCategoryKind,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User


class BudgetMandatoryServiceTest(TestCase):
    user: ClassVar[User]
    account: ClassVar[Account]
    month: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='mandatory-service-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )
        cls.month = date(2026, 2, 1)

    def setUp(self) -> None:
        self.service = ApplicationContainer().budget.budget_service()
        self.root = Category.objects.create(
            user=self.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        self.child = Category.objects.create(
            user=self.user,
            name='Cafe',
            type=TransactionType.EXPENSE,
            parent_category=self.root,
        )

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
        month: date | None = None,
    ) -> Transaction:
        return Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal(amount),
            date=self._moment(month or self.month),
        )

    def _month_budget(self) -> MonthBudgetDict:
        return cast(
            'MonthBudgetDict',
            self.service.get_month_budget(
                user=self.user,
                month=self.month,
                currency='RUB',
            ),
        )

    def test_default_categories_land_in_flexible_section(self) -> None:
        data = self._month_budget()

        self.assertEqual(data['mandatory_categories'], [])
        self.assertEqual(
            [node['name'] for node in data['flexible_categories']],
            ['Food'],
        )
        self.assertEqual(data['mandatory_fact'], Decimal('0.00'))
        self.assertEqual(data['mandatory_plan'], Decimal('0.00'))
        self.assertEqual(data['flexible_fact'], data['expense_fact'])
        self.assertEqual(data['flexible_plan'], data['expense_plan'])

    def test_homogeneous_mandatory_branch_stays_whole_tree(self) -> None:
        self.root.is_mandatory = True
        self.root.save(update_fields=['is_mandatory'])
        self.child.is_mandatory = True
        self.child.save(update_fields=['is_mandatory'])
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('300.00'),
        )
        self._expense(self.root, '50.00')
        self._expense(self.child, '150.00')

        data = self._month_budget()

        self.assertEqual(len(data['mandatory_categories']), 1)
        node = data['mandatory_categories'][0]
        self.assertEqual(node['category_id'], self.root.pk)
        self.assertTrue(node['is_mandatory'])
        self.assertEqual(node['fact'], Decimal('200.00'))
        self.assertEqual(node['limit'], Decimal('300.00'))
        self.assertEqual(
            {
                child['category_id']
                for child in node['children']
                if child['category_id'] is not None
            },
            {self.child.pk},
        )
        self.assertTrue(any(child['is_other'] for child in node['children']))
        self.assertEqual(data['flexible_categories'], [])
        self.assertEqual(data['mandatory_fact'], Decimal('200.00'))
        self.assertEqual(data['mandatory_plan'], Decimal('300.00'))
        self.assertEqual(
            data['mandatory_fact'] + data['flexible_fact'],
            data['expense_fact'],
        )
        self.assertEqual(
            data['mandatory_plan'] + data['flexible_plan'],
            data['expense_plan'],
        )

    def test_root_direct_budget_keeps_mixed_branch_by_root_flag(self) -> None:
        self.root.is_mandatory = True
        self.root.save(update_fields=['is_mandatory'])
        self.child.is_mandatory = False
        self.child.save(update_fields=['is_mandatory'])
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        self._expense(self.root, '50.00')
        self._expense(self.child, '150.00')

        data = self._month_budget()

        self.assertEqual(len(data['mandatory_categories']), 1)
        node = data['mandatory_categories'][0]
        self.assertEqual(node['category_id'], self.root.pk)
        self.assertEqual(node['fact'], Decimal('200.00'))
        self.assertEqual(node['limit'], Decimal('1000.00'))
        self.assertEqual(data['flexible_categories'], [])
        self.assertEqual(data['mandatory_fact'], Decimal('200.00'))
        self.assertEqual(data['mandatory_plan'], Decimal('1000.00'))
        self.assertEqual(
            data['mandatory_fact'] + data['flexible_fact'],
            data['expense_fact'],
        )
        self.assertEqual(
            data['mandatory_plan'] + data['flexible_plan'],
            data['expense_plan'],
        )

    def test_mixed_branch_splits_children_without_double_count(self) -> None:
        groceries = Category.objects.create(
            user=self.user,
            name='Groceries',
            type=TransactionType.EXPENSE,
            parent_category=self.root,
            is_mandatory=True,
        )
        self.child.is_mandatory = False
        self.child.save(update_fields=['is_mandatory'])
        Budget.objects.create(
            user=self.user,
            category=groceries,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('500.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('300.00'),
        )
        self._expense(self.root, '50.00')
        self._expense(groceries, '100.00')
        self._expense(self.child, '70.00')

        data = self._month_budget()

        self.assertEqual(len(data['mandatory_categories']), 1)
        mandatory = data['mandatory_categories'][0]
        self.assertEqual(mandatory['category_id'], groceries.pk)
        self.assertEqual(mandatory['name'], 'Food · Groceries')
        self.assertEqual(mandatory['fact'], Decimal('100.00'))
        self.assertEqual(mandatory['limit'], Decimal('500.00'))
        self.assertTrue(mandatory['is_mandatory'])

        flexible_by_name = {
            node['name']: node for node in data['flexible_categories']
        }
        self.assertEqual(
            set(flexible_by_name),
            {'Food', 'Food · Cafe'},
        )
        parent = flexible_by_name['Food']
        self.assertEqual(parent['category_id'], self.root.pk)
        self.assertFalse(parent['is_other'])
        self.assertTrue(parent['can_toggle_mandatory'])
        self.assertEqual(parent['fact'], Decimal('50.00'))
        self.assertEqual(parent['limit'], Decimal('0.00'))
        self.assertEqual(parent['children'], [])
        cafe = flexible_by_name['Food · Cafe']
        self.assertEqual(cafe['category_id'], self.child.pk)
        self.assertEqual(cafe['fact'], Decimal('70.00'))
        self.assertEqual(cafe['limit'], Decimal('300.00'))

        self.assertEqual(data['mandatory_fact'], Decimal('100.00'))
        self.assertEqual(data['mandatory_plan'], Decimal('500.00'))
        self.assertEqual(data['flexible_fact'], Decimal('120.00'))
        self.assertEqual(data['flexible_plan'], Decimal('300.00'))
        self.assertEqual(data['expense_fact'], Decimal('220.00'))
        self.assertEqual(data['expense_plan'], Decimal('800.00'))
        self.assertEqual(
            data['mandatory_fact'] + data['flexible_fact'],
            data['expense_fact'],
        )
        self.assertEqual(
            data['mandatory_plan'] + data['flexible_plan'],
            data['expense_plan'],
        )

    def test_mixed_branch_root_direct_fact_uses_root_flag(self) -> None:
        self.root.is_mandatory = True
        self.root.save(update_fields=['is_mandatory'])
        self.child.is_mandatory = False
        self.child.save(update_fields=['is_mandatory'])
        self._expense(self.root, '50.00')
        self._expense(self.child, '70.00')

        data = self._month_budget()

        self.assertEqual(len(data['mandatory_categories']), 1)
        parent = data['mandatory_categories'][0]
        self.assertEqual(parent['category_id'], self.root.pk)
        self.assertFalse(parent['is_other'])
        self.assertTrue(parent['can_toggle_mandatory'])
        self.assertEqual(parent['name'], 'Food')
        self.assertEqual(parent['fact'], Decimal('50.00'))
        self.assertEqual(parent['limit'], Decimal('0.00'))
        self.assertEqual(
            [node['name'] for node in data['flexible_categories']],
            ['Food · Cafe'],
        )
        self.assertEqual(data['flexible_fact'], Decimal('70.00'))
        self.assertEqual(data['mandatory_fact'], Decimal('50.00'))
        self.assertEqual(
            data['mandatory_fact'] + data['flexible_fact'],
            data['expense_fact'],
        )
        self.assertEqual(
            data['mandatory_plan'] + data['flexible_plan'],
            data['expense_plan'],
        )

    def test_deep_mixed_branch_preserves_totals(self) -> None:
        stores = Category.objects.create(
            user=self.user,
            name='Stores',
            type=TransactionType.EXPENSE,
            parent_category=self.root,
            is_mandatory=False,
        )
        groceries = Category.objects.create(
            user=self.user,
            name='Groceries',
            type=TransactionType.EXPENSE,
            parent_category=stores,
            is_mandatory=True,
        )
        Budget.objects.create(
            user=self.user,
            category=groceries,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('250.00'),
        )
        self._expense(stores, '30.00')
        self._expense(groceries, '40.00')
        self._expense(self.child, '20.00')

        data = self._month_budget()

        self.assertEqual(
            [node['name'] for node in data['mandatory_categories']],
            ['Food · Stores · Groceries'],
        )
        self.assertIn(
            'Food · Cafe',
            [node['name'] for node in data['flexible_categories']],
        )
        self.assertEqual(
            data['mandatory_fact'] + data['flexible_fact'],
            data['expense_fact'],
        )
        self.assertEqual(
            data['mandatory_plan'] + data['flexible_plan'],
            data['expense_plan'],
        )

    def test_mixed_branch_parent_row_shows_direct_avg_3m(self) -> None:
        self.child.is_mandatory = True
        self.child.save(update_fields=['is_mandatory'])
        for month in (
            date(2025, 11, 1),
            date(2025, 12, 1),
            date(2026, 1, 1),
        ):
            self._expense(self.root, '200.00', month)
            self._expense(self.child, '100.00', month)

        data = self._month_budget()

        parent = next(
            node
            for node in data['flexible_categories']
            if node['category_id'] == self.root.pk
        )
        child_node = next(
            node
            for node in data['mandatory_categories']
            if node['category_id'] == self.child.pk
        )
        self.assertEqual(parent['avg_3m'], Decimal('200.00'))
        self.assertEqual(child_node['avg_3m'], Decimal('100.00'))

    def test_can_toggle_flag_only_for_own_categories(self) -> None:
        member = User.objects.create_user(
            username='mandatory-foreign',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Mandatory service family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        member_category = Category.objects.create(
            user=member,
            name='Member rent',
            type=TransactionType.EXPENSE,
        )

        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
            users=[self.user, member],
            group=group,
            family_scope=True,
        )
        nodes = {
            node['category_id']: node
            for node in data['flexible_categories']
            + data['mandatory_categories']
        }

        self.assertTrue(nodes[self.root.pk]['can_toggle_mandatory'])
        self.assertFalse(nodes[member_category.pk]['can_toggle_mandatory'])


class BudgetMandatoryWorkspaceTest(TestCase):
    user: ClassVar[User]
    account: ClassVar[Account]
    month: ClassVar[date]
    root: ClassVar[Category]
    cafe: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='mandatory-workspace-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )
        cls.month = date(2026, 2, 1)
        cls.root = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        cls.cafe = Category.objects.create(
            user=cls.user,
            name='Cafe',
            type=TransactionType.EXPENSE,
            parent_category=cls.root,
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.groceries = Category.objects.create(
            user=self.user,
            name='Groceries',
            type=TransactionType.EXPENSE,
            parent_category=self.root,
            is_mandatory=True,
        )
        Budget.objects.create(
            user=self.user,
            category=self.groceries,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('500.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.cafe,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('300.00'),
        )
        self._expense(self.groceries, '100.00')
        self._expense(self.cafe, '70.00')
        self._expense(self.root, '50.00')

    def _moment(self, month: date, day: int = 10) -> datetime:
        return datetime(
            month.year,
            month.month,
            day,
            12,
            0,
            tzinfo=timezone.get_current_timezone(),
        )

    def _expense(self, category: Category, amount: str) -> Transaction:
        return Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal(amount),
            date=self._moment(self.month),
        )

    def test_budget_page_renders_mandatory_and_flexible_sections(
        self,
    ) -> None:
        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Обязательные')
        self.assertContains(response, 'Гибкие')
        self.assertContains(response, 'Food · Groceries')
        self.assertContains(response, 'Food · Cafe')
        self.assertContains(response, f'id="budget-row-{self.root.pk}"')
        self.assertContains(
            response,
            f'id="budget-row-form-{self.root.pk}"',
        )
        self.assertContains(response, 'id="budget-section-mandatory"')
        self.assertContains(response, 'id="budget-section-flexible"')
        self.assertContains(response, 'id="budget-section-totals-mandatory"')
        self.assertContains(response, 'id="budget-section-totals-flexible"')
        self.assertContains(response, '100.00 / 500.00 RUB')
        self.assertContains(response, '120.00 / 300.00 RUB')
        self.assertContains(
            response,
            'Обязательные: 100.00 · Гибкие: 120.00 RUB',
        )
        self.assertContains(response, reverse('budget:toggle_mandatory'))
        self.assertContains(response, 'hx-target="#budget-month-workspace"')

    def test_family_scope_hides_toggle_for_foreign_category(self) -> None:
        member = User.objects.create_user(
            username='mandatory-family-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Mandatory family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        foreign = Category.objects.create(
            user=member,
            name='Member rent',
            type=TransactionType.EXPENSE,
        )
        response = self.client.get(
            reverse('budget:list'),
            {'scope': 'family', 'month': '2026-02'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        own_row = re.search(
            rf'<article[^>]*id="budget-row-{self.groceries.pk}".*?</article>',
            content,
            re.DOTALL,
        )
        foreign_row = re.search(
            rf'<article[^>]*id="budget-row-{foreign.pk}".*?</article>',
            content,
            re.DOTALL,
        )
        if own_row is None or foreign_row is None:
            self.fail('category rows were not rendered')
        self.assertIn(reverse('budget:toggle_mandatory'), own_row.group(0))
        self.assertNotIn(
            reverse('budget:toggle_mandatory'),
            foreign_row.group(0),
        )
        self.assertIn('budget-mandatory-badge', foreign_row.group(0))

    def test_htmx_toggle_moves_category_between_sections(self) -> None:
        response = self.client.post(
            reverse('budget:toggle_mandatory'),
            {
                'month': '2026-02',
                'category_id': str(self.groceries.pk),
                'scope': 'my',
                'currency': 'RUB',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="budget-month-workspace"')
        self.groceries.refresh_from_db()
        self.assertFalse(self.groceries.is_mandatory)
        month_budget = response.context['month_budget']
        self.assertEqual(month_budget['mandatory_categories'], [])
        self.assertEqual(
            [node['name'] for node in month_budget['flexible_categories']],
            ['Food'],
        )
        content = response.content.decode()
        flexible_position = content.index('id="budget-section-flexible"')
        self.assertGreater(
            content.index(f'id="budget-row-{self.groceries.pk}"'),
            flexible_position,
        )

    def test_zero_parent_plan_refreshes_expense_list_sections(self) -> None:
        Budget.objects.filter(
            user=self.user,
            category__in=[self.groceries, self.cafe],
        ).delete()
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': '2026-02',
                'category_id': str(self.root.pk),
                'amount_limit': '0',
                'alert_threshold': '80',
                'currency': 'RUB',
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertContains(
            response,
            '<div id="budget-expense-list" class="budget-tree-list" '
            'hx-swap-oob="true">',
        )
        list_start = content.index('<div id="budget-expense-list"')
        list_html = content[list_start:]
        mandatory_position = list_html.index(
            'id="budget-section-mandatory"',
        )
        flexible_position = list_html.index(
            'id="budget-section-flexible"',
        )
        self.assertGreater(
            list_html.index(f'id="budget-row-{self.groceries.pk}"'),
            mandatory_position,
        )
        self.assertLess(
            list_html.index(f'id="budget-row-{self.groceries.pk}"'),
            flexible_position,
        )
        self.assertGreater(
            list_html.index(f'id="budget-row-{self.root.pk}"'),
            flexible_position,
        )

    def test_save_child_htmx_uses_direct_parent_row_values(self) -> None:
        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': '2026-02',
                'category_id': str(self.groceries.pk),
                'amount_limit': '350',
                'alert_threshold': '80',
                'currency': 'RUB',
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotContains(
            response,
            '<div id="budget-expense-list" class="budget-tree-list" '
            'hx-swap-oob="true">',
        )
        metrics_start = content.index(
            f'id="budget-row-metrics-{self.root.pk}"',
        )
        form_start = content.index(
            f'id="budget-row-form-{self.root.pk}"',
            metrics_start,
        )
        parent_metrics = content[metrics_start:form_start]
        self.assertIn('50.00 RUB', parent_metrics)
        self.assertNotIn('220.00 RUB', parent_metrics)
        self.assertIn('Не задан', parent_metrics)

    def test_save_limit_htmx_updates_section_totals_and_summary(self) -> None:
        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': '2026-02',
                'category_id': str(self.groceries.pk),
                'amount_limit': '350',
                'alert_threshold': '80',
                'currency': 'RUB',
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertRegex(
            content,
            r'<span[^>]*id="budget-section-totals-mandatory"[^>]*'
            r'hx-swap-oob="true"[^>]*>',
        )
        self.assertContains(response, '100.00 / 350.00 RUB')
        self.assertContains(
            response,
            'Обязательные: 100.00 · Гибкие: 120.00 RUB',
        )


class ToggleMandatoryAPITest(TestCase):
    user: ClassVar[User]
    other_user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='mandatory-toggle-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.other_user = User.objects.create_user(
            username='mandatory-toggle-other',
            password='pass',  # nosec B106: test-only password
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.expense = Category.objects.create(
            user=self.user,
            name='Rent',
            type=TransactionType.EXPENSE,
        )
        self.income = Category.objects.create(
            user=self.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        self.system = Category.objects.get(
            user=self.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
        )
        self.foreign = Category.objects.create(
            user=self.other_user,
            name='Foreign rent',
            type=TransactionType.EXPENSE,
        )

    def test_toggle_url_resolves(self) -> None:
        self.assertEqual(
            resolve('/budget/toggle-mandatory/').view_name,
            'budget:toggle_mandatory',
        )
        self.assertEqual(
            reverse('budget:toggle_mandatory'),
            '/budget/toggle-mandatory/',
        )

    def test_post_toggles_own_expense_category(self) -> None:
        first = self.client.post(
            reverse('budget:toggle_mandatory'),
            {'category_id': self.expense.pk},
            content_type='application/json',
        )
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()['is_mandatory'])
        self.expense.refresh_from_db()
        self.assertTrue(self.expense.is_mandatory)

        second = self.client.post(
            reverse('budget:toggle_mandatory'),
            {'category_id': self.expense.pk},
            content_type='application/json',
        )
        self.assertEqual(second.status_code, 200)
        self.assertFalse(second.json()['is_mandatory'])
        self.expense.refresh_from_db()
        self.assertFalse(self.expense.is_mandatory)

    def test_foreign_category_cannot_be_toggled_even_in_family(self) -> None:
        group = Group.objects.create(name='Mandatory toggle family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.other_user,
        )

        response = self.client.post(
            reverse('budget:toggle_mandatory'),
            {'category_id': self.foreign.pk, 'scope': 'family'},
            content_type='application/json',
        )

        self.assertIn(response.status_code, (403, 404))
        self.foreign.refresh_from_db()
        self.assertFalse(self.foreign.is_mandatory)

    def test_income_category_cannot_be_toggled(self) -> None:
        response = self.client.post(
            reverse('budget:toggle_mandatory'),
            {'category_id': self.income.pk},
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 400)
        self.income.refresh_from_db()
        self.assertFalse(self.income.is_mandatory)

    def test_system_category_cannot_be_toggled(self) -> None:
        response = self.client.post(
            reverse('budget:toggle_mandatory'),
            {'category_id': self.system.pk},
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 400)
        self.system.refresh_from_db()
        self.assertFalse(self.system.is_mandatory)

    def test_anonymous_post_rejected(self) -> None:
        self.client.logout()

        response = self.client.post(
            reverse('budget:toggle_mandatory'),
            {'category_id': self.expense.pk},
            content_type='application/json',
        )

        self.assertIn(response.status_code, (401, 403))
        self.expense.refresh_from_db()
        self.assertFalse(self.expense.is_mandatory)

    def test_htmx_invalid_month_does_not_toggle_flag(self) -> None:
        response = self.client.post(
            reverse('budget:toggle_mandatory'),
            {
                'month': 'not-a-month',
                'category_id': self.expense.pk,
                'scope': 'my',
                'currency': 'RUB',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 400)
        self.expense.refresh_from_db()
        self.assertFalse(self.expense.is_mandatory)

    def test_htmx_invalid_currency_does_not_toggle_flag(self) -> None:
        response = self.client.post(
            reverse('budget:toggle_mandatory'),
            {
                'month': '2026-02',
                'category_id': self.expense.pk,
                'scope': 'my',
                'currency': 'UNKNOWN',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 400)
        self.expense.refresh_from_db()
        self.assertFalse(self.expense.is_mandatory)


class BudgetAPIInvalidBodyTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='budget-invalid-body-user',
            password='pass',  # nosec B106: test-only password
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def test_json_array_body_returns_400_for_write_endpoints(self) -> None:
        for url_name in (
            'budget:save_planning',
            'budget:save_limit',
            'budget:toggle_mandatory',
        ):
            with self.subTest(url_name=url_name):
                response = self.client.post(
                    reverse(url_name),
                    data='[]',
                    content_type='application/json',
                )
                self.assertEqual(response.status_code, 400)

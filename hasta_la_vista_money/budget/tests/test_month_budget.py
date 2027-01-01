"""Tests for the month budget tree aggregation and category save rules."""

from calendar import monthrange
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from threading import Barrier, Thread
from typing import ClassVar
from urllib.parse import parse_qs, urlparse

from dateutil.relativedelta import relativedelta
from django.contrib.auth.models import Group
from django.db import close_old_connections, connection
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.budget.services.budget import get_categories
from hasta_la_vista_money.budget.services.category_tree import branch_root_id
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    SystemCategoryKind,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User


class MonthBudgetServiceTestCase(TestCase):
    user: ClassVar[User]
    root: ClassVar[Category]
    income: ClassVar[Category]
    account: ClassVar[Account]
    month: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='month-budget-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.root = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        cls.income = Category.objects.create(
            user=cls.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )
        cls.month = date(2026, 12, 1)

    def setUp(self) -> None:
        self.container = ApplicationContainer()
        self.service = self.container.budget.budget_service()
        self.child = Category.objects.create(
            user=self.user,
            name='Cafe',
            type=TransactionType.EXPENSE,
            parent_category=self.root,
        )

    def _expense(
        self,
        category: Category,
        amount: str,
        moment: datetime,
    ) -> Transaction:
        return Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal(amount),
            date=moment,
        )

    def _june_moment(self, month: date, day: int = 10) -> datetime:
        return datetime(
            month.year,
            month.month,
            day,
            12,
            0,
            tzinfo=timezone.get_current_timezone(),
        )

    def _planned(
        self,
        category: Category,
        amount: str,
        *,
        status: str = PlannedOperationStatus.EXPECTED,
        due_date: date | None = None,
        currency: str = 'RUB',
    ) -> PlannedOperation:
        planned_date = due_date or self.month.replace(day=10)
        operation = RecurringOperation.objects.create(
            user=self.user,
            name=f'Recurring {category.name}',
            type=category.type,
            amount=Decimal(amount),
            account=self.account,
            category=category,
            start_date=self.month,
        )
        return PlannedOperation.objects.create(
            recurring=operation,
            anchor_date=planned_date,
            due_date=planned_date,
            amount=Decimal(amount),
            category=category,
            currency=currency,
            status=status,
        )

    def test_get_categories_excludes_system_category(self) -> None:
        system_category = Category.objects.get(
            user=self.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
        )
        categories = list(get_categories(self.user, 'expense'))
        self.assertNotIn(system_category, categories)
        self.assertEqual(
            [category.pk for category in categories],
            [self.root.pk],
        )

    def test_month_budget_excludes_system_category_from_tree(self) -> None:
        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )
        names = [node['name'] for node in data['expense_categories']]
        self.assertEqual(names, ['Food'])
        self.assertFalse(
            any('Корректировка остатка' in name for name in names),
        )

    def test_root_budget_covers_child_spending_and_other_row(self) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        self._expense(self.root, '100.00', self._june_moment(self.month))
        self._expense(self.child, '200.00', self._june_moment(self.month))

        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )

        root = data['expense_categories'][0]
        self.assertEqual(root['fact'], Decimal('300.00'))
        self.assertEqual(root['direct_fact'], Decimal('100.00'))
        self.assertEqual(root['limit'], Decimal('1000.00'))
        self.assertEqual(root['status'], 'ok')
        self.assertEqual(root['remaining'], Decimal('700.00'))
        self.assertEqual(data['expense_fact'], Decimal('300.00'))
        self.assertEqual(data['expense_plan'], Decimal('1000.00'))
        child = root['children'][0]
        self.assertEqual(child['category_id'], self.child.pk)
        self.assertEqual(child['fact'], Decimal('200.00'))
        self.assertEqual(child['limit'], Decimal('0.00'))
        self.assertEqual(child['status'], 'empty')
        self.assertIsNone(child['remaining'])
        other = root['children'][1]
        self.assertTrue(other['is_other'])
        self.assertEqual(other['name'], 'Прочее в Food')
        self.assertEqual(other['fact'], Decimal('100.00'))
        self.assertEqual(other['limit'], Decimal('0.00'))
        self.assertIsNone(other['remaining'])

    def test_month_node_transactions_urls_for_root_child_and_other(
        self,
    ) -> None:
        self._expense(self.root, '100.00', self._june_moment(self.month))
        self._expense(self.child, '200.00', self._june_moment(self.month))

        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )
        root = data['expense_categories'][0]
        child = root['children'][0]
        other = root['children'][1]

        root_url = root.get('transactions_url')
        if root_url is None:
            self.fail('Expected root transactions_url to be populated')
        root_qs = parse_qs(urlparse(root_url).query)
        expected_start = self.month.replace(day=1).isoformat()
        expected_end = self.month.replace(
            day=monthrange(self.month.year, self.month.month)[1],
        ).isoformat()
        self.assertEqual(root_qs['type'], ['expense'])
        self.assertEqual(root_qs['currency'], ['RUB'])
        self.assertEqual(root_qs['group_id'], ['my'])
        self.assertEqual(root_qs['date_from'], [expected_start])
        self.assertEqual(root_qs['date_to'], [expected_end])
        self.assertEqual(
            set(root_qs['category']),
            {f'expense-{self.root.pk}', f'expense-{self.child.pk}'},
        )

        child_url = child.get('transactions_url')
        if child_url is None:
            self.fail('Expected child transactions_url to be populated')
        child_qs = parse_qs(urlparse(child_url).query)
        self.assertEqual(child_qs['category'], [f'expense-{self.child.pk}'])

        other_url = other.get('transactions_url')
        if other_url is None:
            self.fail('Expected other transactions_url to be populated')
        other_qs = parse_qs(urlparse(other_url).query)
        self.assertEqual(other_qs['category'], [f'expense-{self.root.pk}'])

    def test_month_node_transactions_url_is_none_when_fact_is_zero(
        self,
    ) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('500.00'),
        )
        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )
        root = data['expense_categories'][0]
        self.assertEqual(root['fact'], Decimal('0.00'))
        self.assertIsNone(root.get('transactions_url'))

    def test_child_budgets_sum_without_double_count(self) -> None:
        second_child = Category.objects.create(
            user=self.user,
            name='Shop',
            type=TransactionType.EXPENSE,
            parent_category=self.root,
        )
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('9999.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('300.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=second_child,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('400.00'),
        )
        self._expense(self.root, '50.00', self._june_moment(self.month))
        self._expense(self.child, '150.00', self._june_moment(self.month))

        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )

        root = data['expense_categories'][0]
        self.assertEqual(root['limit'], Decimal('700.00'))
        self.assertEqual(root['fact'], Decimal('200.00'))
        self.assertEqual(data['expense_plan'], Decimal('700.00'))
        self.assertEqual(data['expense_fact'], Decimal('200.00'))
        children = {node['category_id']: node for node in root['children']}
        self.assertEqual(children[self.child.pk]['limit'], Decimal('300.00'))
        self.assertEqual(children[second_child.pk]['limit'], Decimal('400.00'))

    def test_empty_category_has_no_negative_remaining(self) -> None:
        self._expense(self.child, '120.00', self._june_moment(self.month))

        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )

        root = data['expense_categories'][0]
        self.assertEqual(root['limit'], Decimal('0.00'))
        self.assertEqual(root['status'], 'empty')
        self.assertIsNone(root['remaining'])
        self.assertEqual(root['percent'], 0.0)

    def test_multilevel_tree_rolls_facts_and_limits(self) -> None:
        stores = Category.objects.create(
            user=self.user,
            name='Stores',
            type=TransactionType.EXPENSE,
            parent_category=self.root,
        )
        groceries = Category.objects.create(
            user=self.user,
            name='Groceries',
            type=TransactionType.EXPENSE,
            parent_category=stores,
        )
        for category, amount in (
            (self.root, '9999.00'),
            (stores, '555.00'),
            (groceries, '600.00'),
        ):
            Budget.objects.create(
                user=self.user,
                category=category,
                period=self.month,
                currency='RUB',
                amount_limit=Decimal(amount),
            )
        self._expense(self.root, '50.00', self._june_moment(self.month))
        self._expense(stores, '70.00', self._june_moment(self.month))
        self._expense(groceries, '200.00', self._june_moment(self.month))

        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )

        root = data['expense_categories'][0]
        self.assertEqual(root['limit'], Decimal('600.00'))
        self.assertEqual(root['fact'], Decimal('320.00'))
        self.assertEqual(root['direct_fact'], Decimal('50.00'))
        root_children = {child['name']: child for child in root['children']}
        stores_node = root_children['Stores']
        self.assertEqual(stores_node['limit'], Decimal('600.00'))
        self.assertEqual(stores_node['fact'], Decimal('270.00'))
        self.assertEqual(stores_node['direct_fact'], Decimal('70.00'))
        groceries_node = stores_node['children'][0]
        self.assertEqual(groceries_node['name'], 'Groceries')
        self.assertEqual(groceries_node['fact'], Decimal('200.00'))
        self.assertEqual(groceries_node['limit'], Decimal('600.00'))
        self.assertEqual(
            stores_node['children'][1]['name'],
            'Прочее в Stores',
        )
        self.assertIn('Прочее в Food', root_children)

    def test_avg_3m_uses_three_completed_months_before_selected(self) -> None:
        for month_number, amount in (
            (9, '100.00'),
            (10, '200.00'),
            (11, '300.00'),
        ):
            month = date(2026, month_number, 1)
            self._expense(self.child, amount, self._june_moment(month))
        self._expense(self.child, '500.00', self._june_moment(self.month))
        self._expense(self.child, '999.00', self._june_moment(date(2026, 8, 1)))
        self._expense(self.child, '777.00', self._june_moment(date(2027, 1, 1)))

        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )

        root = data['expense_categories'][0]
        self.assertEqual(root['avg_3m'], Decimal('200.00'))
        self.assertEqual(root['children'][0]['avg_3m'], Decimal('200.00'))

    def test_month_budget_query_count_does_not_grow_with_categories(
        self,
    ) -> None:
        self._expense(self.child, '200.00', self._june_moment(self.month))
        with CaptureQueriesContext(connection) as one_root_queries:
            self.service.get_month_budget(
                user=self.user,
                month=self.month,
                currency='RUB',
            )

        for index in range(4):
            root = Category.objects.create(
                user=self.user,
                name=f'Root {index}',
                type=TransactionType.EXPENSE,
            )
            child = Category.objects.create(
                user=self.user,
                name=f'Child {index}',
                type=TransactionType.EXPENSE,
                parent_category=root,
            )
            self._expense(child, '10.00', self._june_moment(self.month))

        with CaptureQueriesContext(connection) as many_roots_queries:
            self.service.get_month_budget(
                user=self.user,
                month=self.month,
                currency='RUB',
            )

        self.assertEqual(
            len(one_root_queries.captured_queries),
            len(many_roots_queries.captured_queries),
        )

    def test_month_budget_aggregates_recurring_amounts_by_branch(self) -> None:
        system_category = Category.objects.get(
            user=self.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
        )
        self._planned(
            self.child,
            '300.00',
            status=PlannedOperationStatus.FULFILLED,
        )
        self._planned(self.child, '100.00')
        self._planned(self.root, '50.00')
        self._planned(
            self.child,
            '999.00',
            status=PlannedOperationStatus.SKIPPED,
        )
        self._planned(self.child, '500.00', currency='USD')
        self._planned(system_category, '700.00')
        self._planned(
            self.child,
            '800.00',
            due_date=date(2027, 1, 10),
        )
        self._planned(self.income, '5000.00')

        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )

        root = data['expense_categories'][0]
        self.assertEqual(root['recurring_amount'], Decimal('450.00'))
        self.assertEqual(
            root['children'][0]['recurring_amount'],
            Decimal('400.00'),
        )
        income = data['income_categories'][0]
        self.assertEqual(income['recurring_amount'], Decimal('5000.00'))

    def test_mixed_branch_splits_direct_recurring_amount(self) -> None:
        self.child.is_mandatory = True
        self.child.save(update_fields=['is_mandatory'])
        self._planned(self.root, '50.00')
        self._planned(self.child, '400.00')

        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )

        flexible_by_name = {
            node['name']: node for node in data['flexible_categories']
        }
        self.assertEqual(
            flexible_by_name['Food']['recurring_amount'],
            Decimal('50.00'),
        )
        self.assertEqual(len(data['mandatory_categories']), 1)
        mandatory = data['mandatory_categories'][0]
        self.assertEqual(mandatory['name'], 'Food · Cafe')
        self.assertEqual(mandatory['recurring_amount'], Decimal('400.00'))

    def test_month_budget_recurring_query_count_does_not_grow(self) -> None:
        self._planned(self.child, '100.00')
        with CaptureQueriesContext(connection) as one_root_queries:
            self.service.get_month_budget(
                user=self.user,
                month=self.month,
                currency='RUB',
            )

        planned_queries = [
            query
            for query in one_root_queries.captured_queries
            if PlannedOperation._meta.db_table in query['sql']
        ]
        self.assertEqual(len(planned_queries), 1)

        for index in range(4):
            root = Category.objects.create(
                user=self.user,
                name=f'Recurring Root {index}',
                type=TransactionType.EXPENSE,
            )
            child = Category.objects.create(
                user=self.user,
                name=f'Recurring Child {index}',
                type=TransactionType.EXPENSE,
                parent_category=root,
            )
            self._planned(child, '10.00')

        with CaptureQueriesContext(connection) as many_roots_queries:
            self.service.get_month_budget(
                user=self.user,
                month=self.month,
                currency='RUB',
            )

        self.assertEqual(
            len(one_root_queries.captured_queries),
            len(many_roots_queries.captured_queries),
        )

    def test_overall_limit_and_free_balance(self) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.income,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('100000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
        )
        Budget.objects.create(
            user=self.user,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.income,
            type=TransactionType.INCOME,
            amount=Decimal('90000.00'),
            date=self._june_moment(self.month),
        )
        self._expense(self.root, '5000.00', self._june_moment(self.month))

        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )

        self.assertEqual(data['income_plan'], Decimal('100000.00'))
        self.assertEqual(data['income_fact'], Decimal('90000.00'))
        self.assertEqual(data['expense_plan'], Decimal('20000.00'))
        self.assertEqual(data['expense_fact'], Decimal('5000.00'))
        self.assertEqual(data['overall_limit'], Decimal('30000.00'))
        self.assertEqual(data['effective_expense_plan'], Decimal('30000.00'))
        self.assertEqual(data['free_balance_plan'], Decimal('70000.00'))
        self.assertEqual(data['free_balance_fact'], Decimal('85000.00'))

    def test_without_overall_limit_free_balance_uses_expense_plan(self) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.income,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('100000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
        )

        data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )

        self.assertIsNone(data['overall_limit'])
        self.assertEqual(data['effective_expense_plan'], Decimal('20000.00'))
        self.assertEqual(data['free_balance_plan'], Decimal('80000.00'))

    def test_family_group_overall_limit_ignores_personal_ceiling(self) -> None:
        member = User.objects.create_user(
            username='month-budget-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Month budget family')
        FamilyGroupMembership.objects.create(group=group, user=self.user)
        FamilyGroupMembership.objects.create(group=group, user=member)
        Budget.objects.create(
            user=self.user,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('11111.00'),
        )
        Budget.objects.create(
            group=group,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('22222.00'),
        )

        group_data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
            users=[self.user, member],
            group=group,
        )
        personal_data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
        )

        self.assertEqual(group_data['overall_limit'], Decimal('22222.00'))
        self.assertEqual(personal_data['overall_limit'], Decimal('11111.00'))

        ambiguous_data = self.service.get_month_budget(
            user=self.user,
            month=self.month,
            currency='RUB',
            users=[self.user, member],
            group=None,
        )
        self.assertIsNone(ambiguous_data['overall_limit'])


class BranchRootIdTestCase(SimpleTestCase):
    def test_child_with_smaller_pk_than_parent_returns_branch_root(
        self,
    ) -> None:
        parent_by_id: dict[int, int | None] = {1: 2, 2: None, 3: 2}

        self.assertEqual(branch_root_id(1, parent_by_id), 2)
        self.assertEqual(branch_root_id(3, parent_by_id), 2)
        self.assertEqual(branch_root_id(2, parent_by_id), 2)

    def test_deep_branch_with_smaller_descendant_pk(self) -> None:
        parent_by_id: dict[int, int | None] = {1: 2, 2: 3, 3: None}

        self.assertEqual(branch_root_id(1, parent_by_id), 3)

    def test_cycle_falls_back_to_min_visited(self) -> None:
        parent_by_id: dict[int, int | None] = {1: 2, 2: 1}
        self.assertEqual(branch_root_id(1, parent_by_id), 1)

        cycle_with_tail: dict[int, int | None] = {1: 2, 2: 3, 3: 2}
        self.assertEqual(branch_root_id(1, cycle_with_tail), 1)


class CategoryTreeSaveRuleTestCase(TestCase):
    user: ClassVar[User]
    root: ClassVar[Category]
    child: ClassVar[Category]
    month: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='tree-save-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.root = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        cls.child = Category.objects.create(
            user=cls.user,
            name='Cafe',
            type=TransactionType.EXPENSE,
            parent_category=cls.root,
        )
        cls.month = date(2026, 12, 1)

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def _save_limit(self, category: Category, amount: str) -> None:
        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'category_id': category.pk,
                'month': self.month.isoformat(),
                'amount_limit': amount,
                'alert_threshold': '80',
                'currency': 'RUB',
            },
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)

    def test_saving_child_budget_zeroes_parent_budget(self) -> None:
        self._save_limit(self.root, '1000.00')
        self._save_limit(self.child, '300.00')

        parent_budget = Budget.objects.get(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
        )
        child_budget = Budget.objects.get(
            user=self.user,
            category=self.child,
            period=self.month,
            currency='RUB',
        )
        self.assertEqual(parent_budget.amount_limit, Decimal('0.00'))
        self.assertEqual(child_budget.amount_limit, Decimal('300.00'))

    def test_saving_parent_budget_zeroes_child_budgets(self) -> None:
        self._save_limit(self.child, '300.00')
        self._save_limit(self.root, '1000.00')

        parent_budget = Budget.objects.get(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
        )
        child_budget = Budget.objects.get(
            user=self.user,
            category=self.child,
            period=self.month,
            currency='RUB',
        )
        self.assertEqual(parent_budget.amount_limit, Decimal('1000.00'))
        self.assertEqual(child_budget.amount_limit, Decimal('0.00'))

    def test_saving_zero_parent_keeps_child_budgets(self) -> None:
        self._save_limit(self.child, '300.00')
        self._save_limit(self.root, '0')

        child_budget = Budget.objects.get(
            user=self.user,
            category=self.child,
            period=self.month,
            currency='RUB',
        )
        self.assertEqual(child_budget.amount_limit, Decimal('300.00'))

    def test_saving_grandchild_zeroes_all_ancestors(self) -> None:
        stores = Category.objects.create(
            user=self.user,
            name='Stores',
            type=TransactionType.EXPENSE,
            parent_category=self.root,
        )
        groceries = Category.objects.create(
            user=self.user,
            name='Groceries',
            type=TransactionType.EXPENSE,
            parent_category=stores,
        )
        self._save_limit(self.root, '1000.00')
        self._save_limit(stores, '500.00')
        self._save_limit(groceries, '200.00')

        amounts = dict(
            Budget.objects.filter(
                user=self.user,
                category__in=[self.root, stores, groceries],
                period=self.month,
                currency='RUB',
            ).values_list('category_id', 'amount_limit'),
        )
        self.assertEqual(amounts[self.root.pk], Decimal('0.00'))
        self.assertEqual(amounts[stores.pk], Decimal('0.00'))
        self.assertEqual(amounts[groceries.pk], Decimal('200.00'))

    def test_saving_root_zeroes_all_descendants(self) -> None:
        stores = Category.objects.create(
            user=self.user,
            name='Stores',
            type=TransactionType.EXPENSE,
            parent_category=self.root,
        )
        groceries = Category.objects.create(
            user=self.user,
            name='Groceries',
            type=TransactionType.EXPENSE,
            parent_category=stores,
        )
        for category in (stores, groceries):
            Budget.objects.create(
                user=self.user,
                category=category,
                period=self.month,
                currency='RUB',
                amount_limit=Decimal('300.00'),
            )

        self._save_limit(self.root, '1000.00')

        amounts = dict(
            Budget.objects.filter(
                user=self.user,
                category__in=[self.root, stores, groceries],
                period=self.month,
                currency='RUB',
            ).values_list('category_id', 'amount_limit'),
        )
        self.assertEqual(amounts[self.root.pk], Decimal('1000.00'))
        self.assertEqual(amounts[stores.pk], Decimal('0.00'))
        self.assertEqual(amounts[groceries.pk], Decimal('0.00'))

    def test_budget_page_hides_remaining_for_unlimited_category(self) -> None:
        account = Account.objects.create(
            user=self.user,
            name_account='Main',
            currency='RUB',
        )
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=self.root,
            type=TransactionType.EXPENSE,
            amount=Decimal('500.00'),
            date=datetime(
                timezone.localdate().year,
                timezone.localdate().month,
                10,
                12,
                0,
                tzinfo=timezone.get_current_timezone(),
            ),
        )

        response = self.client.get(
            reverse('budget:list'),
            {'currency': 'RUB'},
        )

        self.assertEqual(response.status_code, 200)
        month_budget = response.context['month_budget']
        item = next(
            row
            for row in month_budget['expense_categories']
            if row['category_id'] == self.root.pk
        )
        self.assertEqual(item['status'], 'empty')
        self.assertIsNone(item['remaining'])
        self.assertNotContains(response, 'Остаток: -')


class ConcurrentCategoryBudgetSaveTest(TransactionTestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            username='concurrent-budget-user',
            password='pass',  # nosec B106: test-only password
        )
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
        self.month = date(2026, 12, 1)

    def test_parallel_parent_and_child_save_keeps_single_mode(self) -> None:
        if connection.vendor != 'postgresql':
            self.skipTest('PostgreSQL row locks are required')
        barrier = Barrier(2)
        errors: list[BaseException] = []

        def worker(category_pk: int, amount: str) -> None:
            close_old_connections()
            try:
                service = ApplicationContainer().budget.budget_service()
                category = Category.objects.get(pk=category_pk)
                barrier.wait(timeout=10)
                service.upsert_category_budget(
                    user=self.user,
                    category=category,
                    period=self.month,
                    currency='RUB',
                    amount_limit=Decimal(amount),
                )
            except BaseException as error:
                errors.append(error)
            finally:
                connection.close()

        threads = [
            Thread(target=worker, args=(self.root.pk, '1000.00')),
            Thread(target=worker, args=(self.child.pk, '300.00')),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        self.assertEqual(errors, [])
        self.assertFalse(any(thread.is_alive() for thread in threads))
        budgets = Budget.objects.filter(
            user=self.user,
            category__in=[self.root, self.child],
            period=self.month,
            currency='RUB',
        )
        positive = [
            budget.category_id for budget in budgets if budget.amount_limit > 0
        ]
        self.assertEqual(len(positive), 1)


class BudgetTransactionsUrlIntegrationTest(TestCase):
    def setUp(self) -> None:
        self.owner = User.objects.create_user(
            username='owner-drill',
            password='pass',  # nosec B106: test-only password
            timezone_name='Asia/Tokyo',
        )
        self.viewer = User.objects.create_user(
            username='viewer-drill',
            password='pass',  # nosec B106: test-only password
            timezone_name='UTC',
        )
        self.group = Group.objects.create(name='Drill Family')
        FamilyGroupMembership.objects.create(
            group=self.group,
            user=self.owner,
        )
        FamilyGroupMembership.objects.create(
            group=self.group,
            user=self.viewer,
        )
        self.owner_account = Account.objects.create(
            user=self.owner,
            name_account='Owner Card',
            currency='RUB',
            balance=Decimal('10000.00'),
        )
        self.cat_a = Category.objects.create(
            user=self.owner,
            name='A',
            type=TransactionType.EXPENSE,
        )
        self.cat_b = Category.objects.create(
            user=self.owner,
            name='B',
            type=TransactionType.EXPENSE,
            parent_category=self.cat_a,
        )
        self.cat_c = Category.objects.create(
            user=self.owner,
            name='C',
            type=TransactionType.EXPENSE,
            parent_category=self.cat_b,
        )
        self.income_cat = Category.objects.create(
            user=self.owner,
            name='Salary',
            type=TransactionType.INCOME,
        )
        self.month = date(2026, 3, 1)
        self.tx_a = Transaction.objects.create(
            user=self.owner,
            account=self.owner_account,
            category=self.cat_a,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.25'),
            date=datetime(2026, 3, 10, 12, 0, tzinfo=UTC),
        )
        self.tx_b = Transaction.objects.create(
            user=self.owner,
            account=self.owner_account,
            category=self.cat_b,
            type=TransactionType.EXPENSE,
            amount=Decimal('200.50'),
            date=datetime(2026, 3, 11, 12, 0, tzinfo=UTC),
        )
        self.tx_c = Transaction.objects.create(
            user=self.owner,
            account=self.owner_account,
            category=self.cat_c,
            type=TransactionType.EXPENSE,
            amount=Decimal('300.75'),
            date=datetime(2026, 3, 12, 12, 0, tzinfo=UTC),
        )
        # 2026-02-28 20:00 UTC is 2026-03-01 05:00 Asia/Tokyo.
        self.tx_boundary = Transaction.objects.create(
            user=self.owner,
            account=self.owner_account,
            category=self.income_cat,
            type=TransactionType.INCOME,
            amount=Decimal('500.00'),
            date=datetime(2026, 2, 28, 20, 0, tzinfo=UTC),
        )

    def _find_node(
        self,
        nodes: list[dict[str, object]],
        predicate: Callable[[dict[str, object]], bool],
    ) -> dict[str, object] | None:
        for node in nodes:
            if predicate(node):
                return node
            children = node.get('children')
            if isinstance(children, list):
                found = self._find_node(children, predicate)
                if found is not None:
                    return found
        return None

    def test_three_level_branch_urls_match_fact_and_transactions(self) -> None:
        self.client.force_login(self.viewer)
        service = ApplicationContainer().budget.budget_service()
        data = service.get_month_budget(
            user=self.viewer,
            month=self.month,
            currency='RUB',
            users=[self.owner, self.viewer],
            group=self.group,
        )
        categories = data['expense_categories']
        expected = [
            (
                lambda n: n.get('category_id') == self.cat_a.pk,
                Decimal('601.50'),
                {
                    f'expense-{self.tx_a.pk}',
                    f'expense-{self.tx_b.pk}',
                    f'expense-{self.tx_c.pk}',
                },
            ),
            (
                lambda n: n.get('category_id') == self.cat_b.pk,
                Decimal('501.25'),
                {f'expense-{self.tx_b.pk}', f'expense-{self.tx_c.pk}'},
            ),
            (
                lambda n: n.get('category_id') == self.cat_c.pk,
                Decimal('300.75'),
                {f'expense-{self.tx_c.pk}'},
            ),
            (
                lambda n: (
                    n.get('is_other') and n.get('parent_id') == self.cat_a.pk
                ),
                Decimal('100.25'),
                {f'expense-{self.tx_a.pk}'},
            ),
            (
                lambda n: (
                    n.get('is_other') and n.get('parent_id') == self.cat_b.pk
                ),
                Decimal('200.50'),
                {f'expense-{self.tx_b.pk}'},
            ),
        ]
        for predicate, expected_fact, expected_keys in expected:
            node = self._find_node(categories, predicate)
            if node is None:
                self.fail('Expected budget node was not found')
            self.assertEqual(node['fact'], expected_fact)
            url = node['transactions_url']
            if not isinstance(url, str):
                self.fail('Expected transactions_url string')
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            txs = response.context['transactions']
            self.assertEqual({tx.key for tx in txs}, expected_keys)
            self.assertEqual(
                response.context['summary'].expense,
                expected_fact,
            )

    def test_family_income_boundary_url_and_htmx_preservation(self) -> None:
        self.client.force_login(self.viewer)
        service = ApplicationContainer().budget.budget_service()
        data = service.get_month_budget(
            user=self.viewer,
            month=self.month,
            currency='RUB',
            users=[self.owner, self.viewer],
            group=self.group,
        )
        income_node = self._find_node(
            data['income_categories'],
            lambda n: n.get('category_id') == self.income_cat.pk,
        )
        if income_node is None:
            self.fail('Income node was not found')
        self.assertEqual(income_node['fact'], Decimal('500.00'))
        url = income_node['transactions_url']
        if not isinstance(url, str):
            self.fail('Expected income transactions_url string')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        txs = response.context['transactions']
        self.assertEqual(
            [tx.key for tx in txs],
            [f'income-{self.tx_boundary.pk}'],
        )
        self.assertEqual(response.context['summary'].income, Decimal('500.00'))

        self.assertIn('owner_tz=1', url)
        # Clearing currency must keep owner-timezone month boundary.
        no_currency_url = url.replace('&currency=RUB', '')
        no_currency_resp = self.client.get(no_currency_url)
        self.assertEqual(no_currency_resp.status_code, 200)
        self.assertContains(no_currency_resp, 'name="owner_tz" value="1"')
        self.assertEqual(
            [tx.key for tx in no_currency_resp.context['transactions']],
            [f'income-{self.tx_boundary.pk}'],
        )
        self.assertEqual(
            no_currency_resp.context['summary'].income,
            Decimal('500.00'),
        )

        # Updating the plan via HTMX preserves the drilldown link.
        self.client.force_login(self.owner)
        htmx_resp = self.client.post(
            reverse('budget:save_limit'),
            {
                'category_id': self.cat_c.pk,
                'month': self.month.strftime('%Y-%m'),
                'currency': 'RUB',
                'scope': 'family',
                'group_id': self.group.pk,
                'amount_limit': '500.00',
            },
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(htmx_resp.status_code, 200)
        self.assertContains(htmx_resp, f'category=expense-{self.cat_c.pk}')


class ClosedMonthReviewServiceTest(TestCase):
    user: ClassVar[User]
    account: ClassVar[Account]
    root: ClassVar[Category]
    child: ClassVar[Category]
    extra_1: ClassVar[Category]
    extra_2: ClassVar[Category]
    extra_3: ClassVar[Category]
    extra_4: ClassVar[Category]
    past_month: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='closed-review-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )
        cls.root = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        cls.child = Category.objects.create(
            user=cls.user,
            name='Cafe',
            type=TransactionType.EXPENSE,
            parent_category=cls.root,
        )
        cls.extra_1 = Category.objects.create(
            user=cls.user,
            name='Transport',
            type=TransactionType.EXPENSE,
        )
        cls.extra_2 = Category.objects.create(
            user=cls.user,
            name='Books',
            type=TransactionType.EXPENSE,
        )
        cls.extra_3 = Category.objects.create(
            user=cls.user,
            name='Sport',
            type=TransactionType.EXPENSE,
        )
        cls.extra_4 = Category.objects.create(
            user=cls.user,
            name='Travel',
            type=TransactionType.EXPENSE,
        )
        cls.past_month = date(2020, 5, 1)

    def setUp(self) -> None:
        self.container = ApplicationContainer()
        self.service = self.container.budget.budget_service()

    def _plan(self, category: Category, amount: str, month: date) -> None:
        Budget.objects.create(
            user=self.user,
            category=category,
            period=month,
            currency='RUB',
            amount_limit=Decimal(amount),
        )

    def _expense(self, category: Category, amount: str, month: date) -> None:
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal(amount),
            date=datetime(
                month.year,
                month.month,
                15,
                12,
                0,
                tzinfo=timezone.get_current_timezone(),
            ),
        )

    def test_current_and_future_months_return_none(self) -> None:
        current_month = timezone.localdate().replace(day=1)
        next_month = current_month + relativedelta(months=1)
        for month in (current_month, next_month):
            with self.subTest(month=month):
                self._plan(self.extra_1, '1000.00', month)
                result = self.service.get_month_budget(
                    self.user,
                    month,
                    'RUB',
                )
                self.assertIsNone(result['closed_month_review'])

    def test_past_month_without_plans_returns_none(self) -> None:
        self._expense(self.extra_1, '500.00', self.past_month)
        result = self.service.get_month_budget(
            self.user,
            self.past_month,
            'RUB',
        )
        self.assertIsNone(result['closed_month_review'])

    def test_past_month_review_no_double_count_and_top_three(self) -> None:
        # child plan should be counted without counting parent root
        self._plan(self.child, '1000.00', self.past_month)
        self._expense(self.child, '400.00', self.past_month)  # saved 600
        self._plan(self.extra_1, '1000.00', self.past_month)
        self._expense(self.extra_1, '0.00', self.past_month)
        self._plan(self.extra_2, '500.00', self.past_month)
        self._expense(self.extra_2, '100.00', self.past_month)  # saved 400
        self._plan(self.extra_3, '500.00', self.past_month)
        self._expense(self.extra_3, '200.00', self.past_month)  # saved 300
        self._plan(self.extra_4, '500.00', self.past_month)
        self._expense(self.extra_4, '900.00', self.past_month)  # overspent 400

        result = self.service.get_month_budget(
            self.user,
            self.past_month,
            'RUB',
        )
        review = result['closed_month_review']
        if review is None:
            self.fail('Expected closed_month_review to be populated')

        self.assertEqual(review['planned_count'], 5)
        self.assertEqual(review['within_budget_count'], 4)
        self.assertEqual(review['planned_total'], Decimal('3500.00'))
        self.assertEqual(review['actual_total'], Decimal('1600.00'))
        self.assertEqual(review['diff'], Decimal('-1900.00'))
        self.assertEqual(review['abs_diff'], Decimal('1900.00'))

        self.assertEqual(
            [item['name'] for item in review['top_saved']],
            ['Transport', 'Cafe', 'Books'],
        )
        # Transport has fact == 0 -> no drill-down URL
        self.assertIsNone(review['top_saved'][0]['transactions_url'])
        cafe_url = review['top_saved'][1]['transactions_url']
        if cafe_url is None:
            self.fail('Expected transactions_url for Cafe')
        self.assertIn(reverse('finances'), cafe_url)
        self.assertIn('type=expense', cafe_url)
        self.assertIn('date_from=2020-05-01', cafe_url)
        self.assertIn('date_to=2020-05-31', cafe_url)
        self.assertIn('currency=RUB', cafe_url)
        self.assertIn(f'category=expense-{self.child.pk}', cafe_url)

        self.assertEqual(
            [item['name'] for item in review['top_overspent']],
            ['Travel'],
        )
        self.assertEqual(review['top_overspent'][0]['delta'], Decimal('400.00'))

    def test_top_overspent_sorted_and_capped_at_three(self) -> None:
        self._plan(self.child, '100.00', self.past_month)
        self._expense(self.child, '600.00', self.past_month)  # over 500
        self._plan(self.extra_1, '100.00', self.past_month)
        self._expense(self.extra_1, '400.00', self.past_month)  # over 300
        self._plan(self.extra_2, '100.00', self.past_month)
        self._expense(self.extra_2, '800.00', self.past_month)  # over 700
        self._plan(self.extra_3, '100.00', self.past_month)
        self._expense(self.extra_3, '200.00', self.past_month)  # over 100

        result = self.service.get_month_budget(
            self.user,
            self.past_month,
            'RUB',
        )
        review = result['closed_month_review']
        if review is None:
            self.fail('Expected closed_month_review to be populated')

        self.assertEqual(
            [item['name'] for item in review['top_overspent']],
            ['Books', 'Cafe', 'Transport'],
        )
        self.assertEqual(
            [item['delta'] for item in review['top_overspent']],
            [Decimal('700.00'), Decimal('500.00'), Decimal('300.00')],
        )

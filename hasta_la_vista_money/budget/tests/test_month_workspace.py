"""Tests for the selected-month budget workspace."""

import re
from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User


class MonthWorkspaceViewTest(TestCase):
    user: ClassVar[User]
    account: ClassVar[Account]
    root: ClassVar[Category]
    child: ClassVar[Category]
    income: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='month-workspace-user',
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
        cls.income = Category.objects.create(
            user=cls.user,
            name='Salary',
            type=TransactionType.INCOME,
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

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

    def _income(self, amount: str, month: date) -> Transaction:
        return Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.income,
            type=TransactionType.INCOME,
            amount=Decimal(amount),
            date=self._moment(month),
        )

    def _planned(
        self,
        category: Category,
        amount: str,
        month: date,
        *,
        status: str = PlannedOperationStatus.EXPECTED,
    ) -> PlannedOperation:
        operation = RecurringOperation.objects.create(
            user=self.user,
            name=f'Recurring {category.name}',
            type=category.type,
            amount=Decimal(amount),
            account=self.account,
            category=category,
            start_date=month,
        )
        planned_date = month.replace(day=15)
        return PlannedOperation.objects.create(
            recurring=operation,
            anchor_date=planned_date,
            due_date=planned_date,
            amount=Decimal(amount),
            category=category,
            currency='RUB',
            status=status,
        )

    def test_defaults_to_current_calendar_month(self) -> None:
        current_month = timezone.localdate().replace(day=1)

        response = self.client.get(reverse('budget:list'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['month'], current_month)

    def test_month_navigation_opens_requested_month_and_links(self) -> None:
        month = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
        )
        self._expense(self.root, '100.00', month)
        self._expense(self.root, '999.00', date(2026, 3, 1))

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['month'], month)
        self.assertEqual(response.context['prev_month'], date(2026, 1, 1))
        self.assertEqual(response.context['next_month'], date(2026, 3, 1))
        self.assertEqual(
            response.context['month_budget']['expense_fact'],
            Decimal('100.00'),
        )
        self.assertContains(response, 'month=2026-01')
        self.assertContains(response, 'month=2026-03')

    def test_month_tab_handles_max_month(self) -> None:
        response = self.client.get(
            reverse('budget:list'),
            {'month': '9999-12'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['month'], date(9999, 12, 1))
        self.assertEqual(response.context['prev_month'], date(9999, 11, 1))
        self.assertIsNone(response.context['next_month'])

    def test_invalid_month_falls_back_to_current_month(self) -> None:
        current_month = timezone.localdate().replace(day=1)

        for raw_month in ('bad', '2026-13', '2026-00', '²'):
            with self.subTest(raw_month=raw_month):
                response = self.client.get(
                    reverse('budget:list'),
                    {'month': raw_month},
                )

                self.assertEqual(response.status_code, constants.SUCCESS_CODE)
                self.assertEqual(response.context['month'], current_month)

    def test_summary_cards_format_amounts_with_currency(self) -> None:
        month = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.income,
            period=month,
            currency='RUB',
            amount_limit=Decimal('100000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
        )
        Budget.objects.create(
            user=self.user,
            period=month,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )
        self._income('90000.00', month)
        self._expense(self.root, '5000.00', month)

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        for amount in (
            '90 000.00 RUB',
            '100 000.00 RUB',
            '5 000.00 RUB',
            '20 000.00 RUB',
            '30 000.00 RUB',
            '70 000.00 RUB',
            '85 000.00 RUB',
        ):
            self.assertContains(response, amount)
        self.assertContains(response, 'Свободно')
        self.assertContains(response, 'По плану: 70 000.00 RUB')
        self.assertNotContains(response, 'План доходов не задан')
        self.assertRegex(
            response.content.decode(),
            r'(?s)id="budget-summary-free".*?'
            r'budget-positive.*?85 000\.00 RUB',
        )
        self.assertNotContains(response, 'Остаток: -')

    def test_overall_cap_uses_personal_wording_in_my_scope(self) -> None:
        response = self.client.get(reverse('budget:list'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Мой потолок расходов')
        self.assertNotContains(
            response,
            '<p class="budget-label">Мой потолок</p>',
        )
        self.assertNotContains(
            response,
            '<p class="budget-label">Общий потолок</p>',
        )
        self.assertNotContains(response, '<span>Общий потолок расходов</span>')

    def test_overall_cap_uses_family_wording_in_family_scope(self) -> None:
        member = User.objects.create_user(
            username='cap-wording-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Cap wording family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)

        response = self.client.get(
            reverse('budget:list'),
            {'scope': 'family'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Семейный потолок расходов')
        self.assertNotContains(
            response,
            '<p class="budget-label">Семейный потолок</p>',
        )
        self.assertNotContains(
            response,
            '<p class="budget-label">Общий потолок</p>',
        )
        self.assertNotContains(response, '<span>Общий потолок расходов</span>')

    def test_summary_month_total_without_income_plan_shows_neutral_meta(
        self,
    ) -> None:
        month = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
        )
        Budget.objects.create(
            user=self.user,
            period=month,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )
        self._expense(self.root, '5000.00', month)

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Свободно')
        self.assertContains(response, '-5 000.00 RUB')
        self.assertContains(response, 'План доходов не задан')
        self.assertNotContains(response, 'По плану')
        self.assertNotContains(response, '-30 000.00 RUB')
        self.assertRegex(
            response.content.decode(),
            r'(?s)id="budget-summary-free".*?'
            r'budget-negative.*?-5 000\.00 RUB',
        )

    def test_unlimited_category_shows_neutral_state_without_negative(
        self,
    ) -> None:
        month = date(2026, 2, 1)
        transport = Category.objects.create(
            user=self.user,
            name='Transport',
            type=TransactionType.EXPENSE,
        )
        self._expense(transport, '500.00', month)

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, '500.00 RUB')
        self.assertContains(response, 'Не задан')
        self.assertNotContains(response, 'Остаток: -')

    def test_category_cards_have_no_currency_select(self) -> None:
        Account.objects.create(
            user=self.user,
            name_account='USD',
            currency='USD',
        )

        response = self.client.get(
            reverse('budget:list'),
            {'currency': 'USD'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotContains(response, '<select name="currency"')
        self.assertContains(response, 'name="currency" value="USD"')
        self.assertContains(response, 'analytics-currency-switcher')

    def test_family_scope_is_remembered_in_session(self) -> None:
        member = User.objects.create_user(
            username='session-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Session family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)

        family_response = self.client.get(
            reverse('budget:list'),
            {'scope': 'family'},
        )
        remembered_response = self.client.get(reverse('budget:list'))
        own_response = self.client.get(
            reverse('budget:list'),
            {'scope': 'my'},
        )
        after_own_response = self.client.get(reverse('budget:list'))

        self.assertEqual(
            family_response.status_code,
            constants.SUCCESS_CODE,
        )
        self.assertEqual(
            self.client.session[constants.BUDGET_SCOPE_SESSION_KEY],
            'my',
        )
        self.assertEqual(
            remembered_response.context['budget_scope'],
            'family',
        )
        self.assertEqual(
            own_response.context['budget_scope'],
            'my',
        )
        self.assertEqual(
            after_own_response.context['budget_scope'],
            'my',
        )

    def test_family_owner_filter_and_owner_badges(self) -> None:
        member = User.objects.create_user(
            username='owner-filter-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Owner filter family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        member_account = Account.objects.create(
            user=member,
            name_account='Member card',
            currency='RUB',
        )
        member_category = Category.objects.create(
            user=member,
            name='Member rent',
            type=TransactionType.EXPENSE,
        )
        month = date(2026, 2, 1)
        self._expense(self.root, '100.00', month)
        Transaction.objects.create(
            user=member,
            account=member_account,
            category=member_category,
            type=TransactionType.EXPENSE,
            amount=Decimal('250.00'),
            date=self._moment(month),
        )

        all_response = self.client.get(
            reverse('budget:list'),
            {'scope': 'family', 'month': '2026-02'},
        )
        me_response = self.client.get(
            reverse('budget:list'),
            {
                'scope': 'family',
                'month': '2026-02',
                'owner': 'me',
            },
        )
        member_response = self.client.get(
            reverse('budget:list'),
            {
                'scope': 'family',
                'month': '2026-02',
                'owner': str(member.pk),
            },
        )
        username_response = self.client.get(
            reverse('budget:list'),
            {
                'scope': 'family',
                'month': '2026-02',
                'owner': member.username,
            },
        )

        self.assertEqual(all_response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(all_response.context['selected_owner'], 'all')
        self.assertEqual(
            [
                choice['label']
                for choice in all_response.context['owner_choices']
            ],
            ['Все', 'Я', member.username],
        )
        self.assertContains(all_response, 'Member rent')
        self.assertContains(all_response, 'budget-owner-badge')
        self.assertContains(all_response, member.username)
        self.assertEqual(
            me_response.context['month_budget']['expense_fact'],
            Decimal('100.00'),
        )
        self.assertNotContains(me_response, 'Member rent')
        self.assertEqual(
            member_response.context['month_budget']['expense_fact'],
            Decimal('250.00'),
        )
        self.assertEqual(
            username_response.context['month_budget']['expense_fact'],
            Decimal('250.00'),
        )

    def test_empty_expense_categories_collapse_above_six_roots(
        self,
    ) -> None:
        month = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
        )
        empty_roots = [
            Category.objects.create(
                user=self.user,
                name=f'Empty {index}',
                type=TransactionType.EXPENSE,
            )
            for index in range(6)
        ]

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        self.assertContains(
            response,
            '<details class="budget-empty-categories">',
        )
        self.assertContains(response, 'Ещё 6 категорий без бюджета')
        details_position = content.index(
            '<details class="budget-empty-categories">',
        )
        self.assertLess(
            content.index(f'id="budget-row-{self.root.pk}"'),
            details_position,
        )
        for category in empty_roots:
            self.assertGreater(
                content.index(f'id="budget-row-{category.pk}"'),
                details_position,
            )

    def test_empty_expense_categories_stay_visible_with_six_roots(
        self,
    ) -> None:
        month = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
        )
        extra_roots = [
            Category.objects.create(
                user=self.user,
                name=f'Empty {index}',
                type=TransactionType.EXPENSE,
            )
            for index in range(5)
        ]

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotContains(response, 'budget-empty-categories')
        for category in (self.root, *extra_roots):
            self.assertContains(response, f'id="budget-row-{category.pk}"')

    def test_all_empty_expense_categories_stay_visible(self) -> None:
        for index in range(6):
            Category.objects.create(
                user=self.user,
                name=f'Idle {index}',
                type=TransactionType.EXPENSE,
            )

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotContains(response, 'budget-empty-categories')

    def test_save_limit_from_collapsed_category_refreshes_expense_list(
        self,
    ) -> None:
        month = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
        )
        hidden_roots = [
            Category.objects.create(
                user=self.user,
                name=f'Hidden {index}',
                type=TransactionType.EXPENSE,
            )
            for index in range(6)
        ]
        target = hidden_roots[0]

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': '2026-02',
                'category_id': str(target.pk),
                'amount_limit': '5000',
                'alert_threshold': '80',
                'currency': 'RUB',
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        self.assertContains(
            response,
            '<div id="budget-expense-list" class="budget-tree-list" '
            'hx-swap-oob="true">',
        )
        self.assertContains(response, 'Ещё 5 категорий без бюджета')
        self.assertNotContains(response, 'Ещё 6 категорий без бюджета')
        list_start = content.index('<div id="budget-expense-list"')
        details_position = content.index(
            '<details class="budget-empty-categories">',
            list_start,
        )
        self.assertLess(
            content.index(f'id="budget-row-{target.pk}"', list_start),
            details_position,
        )
        self.assertGreater(
            content.index(
                f'id="budget-row-{hidden_roots[1].pk}"',
                list_start,
            ),
            details_position,
        )

    def test_expandable_tree_renders_children_and_other_row(self) -> None:
        month = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        self._expense(self.root, '100.00', month)
        self._expense(self.child, '200.00', month)

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, '<details')
        self.assertContains(response, 'Cafe')
        self.assertContains(response, 'Прочее в Food')
        self.assertContains(response, 'Среднее за 3 мес.')
        self.assertContains(response, '300.00 RUB')
        self.assertContains(response, '1 000.00 RUB')

    def test_month_page_shows_recurring_hints_for_expenses_and_income(
        self,
    ) -> None:
        month = date(2026, 2, 1)
        self._planned(self.child, '1250.00', month)
        self._planned(self.income, '5000.00', month)

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Регулярные: 1 250.00 RUB')
        self.assertContains(response, 'Регулярные: 5 000.00 RUB')

    def test_month_page_hides_recurring_hint_without_operations(
        self,
    ) -> None:
        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotContains(response, 'Регулярные:')

    def test_income_block_is_collapsible_and_editable(self) -> None:
        month = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.income,
            period=month,
            currency='RUB',
            amount_limit=Decimal('50000.00'),
        )
        self._income('40000.00', month)

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'budget-income-details')
        self.assertContains(response, 'Salary')
        self.assertContains(response, '40 000.00 RUB')
        self.assertContains(response, '50 000.00 RUB')
        self.assertContains(response, f'value="{self.income.pk}"')

    def _month_limit_form_tag(
        self,
        content: str,
        category: Category,
    ) -> str:
        match = re.search(
            rf'<form[^>]*id="budget-row-form-{category.pk}"[^>]*>',
            content,
        )
        if match is None:
            self.fail(f'limit form for category {category.pk} not found')
        return match.group(0)

    def test_month_limit_form_confirms_limit_level_switch(self) -> None:
        month = date(2026, 2, 1)
        other = Category.objects.create(
            user=self.user,
            name='Transport',
            type=TransactionType.EXPENSE,
        )

        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=month,
            currency='RUB',
            amount_limit=Decimal('300.00'),
        )
        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        root_form = self._month_limit_form_tag(content, self.root)
        child_form = self._month_limit_form_tag(content, self.child)
        other_form = self._month_limit_form_tag(content, other)
        self.assertIn('hx-confirm="', root_form)
        self.assertIn(
            'Сохранение обнулит планы подкатегорий за этот месяц. Продолжить?',
            root_form,
        )
        self.assertNotIn('hx-confirm', child_form)
        self.assertNotIn('hx-confirm', other_form)

        Budget.objects.filter(period=month).delete()
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('10000.00'),
        )
        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        root_form = self._month_limit_form_tag(content, self.root)
        child_form = self._month_limit_form_tag(content, self.child)
        other_form = self._month_limit_form_tag(content, other)
        self.assertNotIn('hx-confirm', root_form)
        self.assertIn('hx-confirm="', child_form)
        self.assertIn(
            'Сохранение обнулит общий план родительской категории '
            'за этот месяц. Продолжить?',
            child_form,
        )
        self.assertNotIn('hx-confirm', other_form)

        Budget.objects.filter(period=month).delete()
        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        for category in (self.root, self.child, other):
            with self.subTest(category=category.pk):
                self.assertNotIn(
                    'hx-confirm',
                    self._month_limit_form_tag(content, category),
                )

    def test_save_parent_updates_child_confirm_oob(self) -> None:
        month = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        child_article = (
            rf'<article[^>]*id="budget-row-{self.child.pk}"'
            r'[^>]*hx-swap-oob="true"'
        )

        zeroed_response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': month.isoformat(),
                'category_id': str(self.root.pk),
                'amount_limit': '0',
                'alert_threshold': '80',
                'currency': 'RUB',
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(zeroed_response.status_code, constants.SUCCESS_CODE)
        zeroed_content = zeroed_response.content.decode()
        self.assertRegex(zeroed_content, child_article)
        self.assertNotIn(
            'hx-confirm',
            self._month_limit_form_tag(zeroed_content, self.child),
        )

        positive_response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': month.isoformat(),
                'category_id': str(self.root.pk),
                'amount_limit': '1000',
                'alert_threshold': '80',
                'currency': 'RUB',
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(positive_response.status_code, constants.SUCCESS_CODE)
        positive_content = positive_response.content.decode()
        self.assertRegex(positive_content, child_article)
        child_form = self._month_limit_form_tag(positive_content, self.child)
        self.assertIn('hx-confirm="', child_form)
        self.assertIn(
            'Сохранение обнулит общий план родительской категории '
            'за этот месяц. Продолжить?',
            child_form,
        )

    def test_save_child_updates_own_and_sibling_confirm_oob(self) -> None:
        month = date(2026, 2, 1)
        sibling = Category.objects.create(
            user=self.user,
            name='Groceries',
            type=TransactionType.EXPENSE,
            parent_category=self.root,
        )
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': month.isoformat(),
                'category_id': str(self.child.pk),
                'amount_limit': '600',
                'alert_threshold': '80',
                'currency': 'RUB',
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        for category in (self.child, sibling):
            with self.subTest(category=category.name):
                form = self._month_limit_form_tag(content, category)
                self.assertIn('hx-swap-oob="true"', form)
                self.assertNotIn('hx-confirm', form)

    def test_save_child_budget_htmx_updates_parent_and_summary_oob(
        self,
    ) -> None:
        month = date(2026, 2, 1)
        other_category = Category.objects.create(
            user=self.user,
            name='Transport',
            type=TransactionType.EXPENSE,
        )
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=month,
            currency='RUB',
            amount_limit=Decimal('200.00'),
        )
        self._expense(self.root, '50.00', month)
        self._expense(self.child, '150.00', month)

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': month.isoformat(),
                'category_id': str(self.child.pk),
                'amount_limit': '600',
                'alert_threshold': '80',
                'currency': 'RUB',
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'hx-swap-oob="true"')
        self.assertContains(response, 'id="budget-summary"')
        self.assertContains(
            response,
            f'id="budget-row-metrics-{self.child.pk}"',
        )
        self.assertContains(response, f'id="budget-row-metrics-{self.root.pk}"')
        self.assertContains(response, '600.00 RUB')
        self.assertNotContains(response, other_category.name)
        self.assertNotContains(response, '<html')
        child_budget = Budget.objects.get(
            user=self.user,
            category=self.child,
            period=month,
            currency='RUB',
        )
        parent_budget = Budget.objects.get(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
        )
        self.assertEqual(child_budget.amount_limit, Decimal('600.00'))
        self.assertEqual(parent_budget.amount_limit, Decimal('0.00'))

    def test_save_limit_htmx_switches_child_limits_badge_oob(self) -> None:
        month = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        badge_id = f'budget-row-child-badge-{self.root.pk}'
        badge_oob = rf'<span[^>]*id="{badge_id}"[^>]*hx-swap-oob="true"[^>]*>'

        child_response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': month.isoformat(),
                'category_id': str(self.child.pk),
                'amount_limit': '600',
                'alert_threshold': '80',
                'currency': 'RUB',
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(
            child_response.status_code,
            constants.SUCCESS_CODE,
        )
        self.assertRegex(child_response.content.decode(), badge_oob)
        self.assertContains(child_response, 'budget-child-limits-badge')
        self.assertContains(child_response, 'Сумма подкатегорий')

        parent_response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': month.isoformat(),
                'category_id': str(self.root.pk),
                'amount_limit': '900',
                'alert_threshold': '80',
                'currency': 'RUB',
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(
            parent_response.status_code,
            constants.SUCCESS_CODE,
        )
        self.assertRegex(parent_response.content.decode(), badge_oob)
        self.assertNotContains(parent_response, 'budget-child-limits-badge')
        self.assertNotContains(parent_response, 'Сумма подкатегорий')

    def test_save_overall_limit_htmx_updates_group_ceiling_and_summary_oob(
        self,
    ) -> None:
        member = User.objects.create_user(
            username='group-ceiling-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Ceiling family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        month = date(2026, 2, 1)

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': '2026-02',
                'category_id': '',
                'amount_limit': '35000',
                'alert_threshold': '80',
                'currency': 'RUB',
                'scope': 'family',
                'group_id': str(group.pk),
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'hx-swap-oob="true"')
        self.assertContains(response, 'id="budget-summary"')
        self.assertContains(response, '35 000.00 RUB')
        self.assertNotContains(response, '<html')
        saved = Budget.objects.get(
            group=group,
            user__isnull=True,
            category__isnull=True,
            period=month,
            currency='RUB',
        )
        self.assertEqual(saved.amount_limit, Decimal('35000.00'))
        self.assertFalse(
            Budget.objects.filter(
                user=self.user,
                category__isnull=True,
            ).exists(),
        )

    def test_save_income_plan_via_limit_endpoint_accepts_short_month(
        self,
    ) -> None:
        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': '2026-02',
                'category_id': str(self.income.pk),
                'amount_limit': '70000',
                'currency': 'RUB',
                'scope': 'my',
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        saved = Budget.objects.get(
            user=self.user,
            category=self.income,
            period=date(2026, 2, 1),
            currency='RUB',
        )
        self.assertEqual(saved.amount_limit, Decimal('70000.00'))

    def test_save_limit_family_scope_uses_category_owner(self) -> None:
        member = User.objects.create_user(
            username='family-limit-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Limit save family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        member_category = Category.objects.create(
            user=member,
            name='Shared cafe',
            type=TransactionType.EXPENSE,
        )

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': '2026-02',
                'category_id': str(member_category.pk),
                'amount_limit': '300',
                'currency': 'RUB',
                'scope': 'family',
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        saved = Budget.objects.get(category=member_category)
        self.assertEqual(saved.user, member)
        self.assertEqual(saved.amount_limit, Decimal('300.00'))

    def test_budget_page_connects_budget_js_and_has_no_chart_inline_script(
        self,
    ) -> None:
        response = self.client.get(reverse('budget:list'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'js/dist/pages/budget.js?v=')
        self.assertNotContains(response, 'new Chart')
        self.assertContains(response, 'hx-history="false"')

    def test_matrix_tab_connects_budget_js(self) -> None:
        for table_type in ('expense', 'income'):
            with self.subTest(table_type=table_type):
                response = self.client.get(
                    reverse('budget:list'),
                    {'tab': 'matrix', 'type': table_type},
                )

                self.assertEqual(response.status_code, constants.SUCCESS_CODE)
                self.assertContains(response, 'js/dist/pages/budget.js?v=')
                self.assertContains(response, 'js/chart.umd.min.js?v=')
                self.assertNotContains(response, 'new Chart')


class ClosedMonthReviewViewTest(TestCase):
    user: ClassVar[User]
    account: ClassVar[Account]
    category: ClassVar[Category]
    past_month: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='closed-review-view-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )
        cls.category = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        cls.past_month = date(2020, 5, 1)

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def test_current_month_hides_closed_review_card(self) -> None:
        current_month = timezone.localdate().replace(day=1)
        Budget.objects.create(
            user=self.user,
            category=self.category,
            period=current_month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        response = self.client.get(
            reverse('budget:list'),
            {'month': current_month.isoformat()},
        )
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'id="budget-closed-month-review"')
        self.assertNotContains(response, 'budget-closed-review-title')

    def test_past_month_renders_closed_review_and_oob_on_save(self) -> None:
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.category,
            type=TransactionType.EXPENSE,
            amount=Decimal('400.00'),
            date=datetime(
                2020,
                5,
                10,
                12,
                0,
                tzinfo=timezone.get_current_timezone(),
            ),
        )
        empty_response = self.client.get(
            reverse('budget:list'),
            {'month': self.past_month.isoformat()},
        )
        self.assertEqual(empty_response.status_code, constants.SUCCESS_CODE)
        self.assertContains(empty_response, 'id="budget-closed-month-review"')
        self.assertNotContains(empty_response, 'budget-closed-review-title')

        create_response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': self.past_month.isoformat(),
                'currency': 'RUB',
                'category_id': self.category.pk,
                'amount_limit': '1000.00',
                'alert_threshold': 80,
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(create_response.status_code, constants.SUCCESS_CODE)
        self.assertContains(
            create_response,
            '<div id="budget-closed-month-review" hx-swap-oob="true">',
        )
        self.assertContains(create_response, 'budget-closed-review-link')
        self.assertContains(create_response, '600')

        update_response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': self.past_month.isoformat(),
                'currency': 'RUB',
                'category_id': self.category.pk,
                'amount_limit': '300.00',
                'alert_threshold': 80,
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(update_response.status_code, constants.SUCCESS_CODE)
        self.assertContains(
            update_response,
            '<div id="budget-closed-month-review" hx-swap-oob="true">',
        )
        self.assertContains(update_response, '100')

        clear_response = self.client.post(
            reverse('budget:save_limit'),
            {
                'month': self.past_month.isoformat(),
                'currency': 'RUB',
                'category_id': self.category.pk,
                'amount_limit': '0.00',
                'alert_threshold': 80,
                'scope': 'my',
            },
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(clear_response.status_code, constants.SUCCESS_CODE)
        self.assertContains(
            clear_response,
            '<div id="budget-closed-month-review" hx-swap-oob="true">',
        )
        self.assertNotContains(clear_response, 'budget-closed-review-title')

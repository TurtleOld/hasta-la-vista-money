"""Tests for the budget matrix and trends tabs."""

import re
from datetime import date, datetime
from decimal import Decimal
from html import unescape
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership

User = get_user_model()


class BudgetTabsViewTest(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            username='budget-tabs-user',
            password='pass',  # nosec B106: test-only password
        )
        self.client.force_login(self.user)
        self.account = Account.objects.create(
            user=self.user,
            name_account='Main',
            currency='RUB',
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
        self.income = Category.objects.create(
            user=self.user,
            name='Salary',
            type=TransactionType.INCOME,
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

    def test_old_table_routes_redirect_to_matrix_tab(self) -> None:
        query = {
            'scope': 'family',
            'group_id': '7',
            'currency': 'USD',
            'month': '2026-02',
            'range': '12',
            'owner': 'me',
        }
        for route, expected_type in (
            ('/budget/expenses/', 'expense'),
            ('/budget/incomes/', 'income'),
        ):
            with self.subTest(route=route):
                response = self.client.get(route, query)

                self.assertEqual(response.status_code, HTTPStatus.FOUND)
                parts = urlsplit(response['Location'])
                self.assertEqual(parts.path, reverse('budget:list'))
                params = parse_qs(parts.query)
                self.assertEqual(params['tab'], ['matrix'])
                self.assertEqual(params['type'], [expected_type])
                for key, value in query.items():
                    self.assertEqual(params[key], [value])

    def test_matrix_defaults_to_six_calendar_months_ending_selected(
        self,
    ) -> None:
        response = self.client.get(
            reverse('budget:list'),
            {
                'tab': 'matrix',
                'month': '2026-02',
                'type': 'expense',
                'range': '6',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['budget_tab'], 'matrix')
        self.assertEqual(
            response.context['budget_matrix_months'],
            [
                date(2025, 9, 1),
                date(2025, 10, 1),
                date(2025, 11, 1),
                date(2025, 12, 1),
                date(2026, 1, 1),
                date(2026, 2, 1),
            ],
        )
        self.assertNotContains(response, 'Добавить месяцы')

    def test_matrix_twelve_month_window_and_navigation_links(self) -> None:
        response = self.client.get(
            reverse('budget:list'),
            {
                'tab': 'matrix',
                'month': '2026-02',
                'type': 'expense',
                'range': '12',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        months = response.context['budget_matrix_months']
        self.assertEqual(len(months), constants.TWELVE)
        self.assertEqual(months[0], date(2025, 3, 1))
        self.assertEqual(months[-1], date(2026, 2, 1))
        self.assertContains(response, 'month=2025-02')
        self.assertContains(response, 'month=2027-02')

    def test_matrix_renders_tree_commas_and_targeted_htmx_form(self) -> None:
        month = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('10000.00'),
        )
        self._expense(self.child, '2500.00', month)

        response = self.client.get(
            reverse('budget:list'),
            {
                'tab': 'matrix',
                'month': '2026-02',
                'type': 'expense',
                'range': '6',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Food')
        self.assertContains(response, 'Cafe')
        self.assertContains(response, '<details')
        self.assertContains(response, '10 000.00 RUB')
        self.assertContains(response, '2 500.00 RUB')
        self.assertContains(
            response,
            f'hx-target="#budget-matrix-progress-{self.child.pk}-2026-02"',
        )
        self.assertContains(response, 'hx-post="/budget/save-planning/"')
        self.assertContains(response, 'hx-swap="outerHTML"')
        self.assertContains(response, 'hx-history="false"')
        self.assertContains(response, 'name="amount"')
        self.assertNotContains(response, 'DateList')

    def test_matrix_preserves_scope_owner_group_currency_on_toggles(
        self,
    ) -> None:
        member = User.objects.create_user(
            username='matrix-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Matrix family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)

        response = self.client.get(
            reverse('budget:list'),
            {
                'tab': 'matrix',
                'month': '2026-02',
                'range': '12',
                'type': 'expense',
                'scope': 'family',
                'owner': str(member.pk),
                'group_id': str(group.pk),
                'currency': 'USD',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        html = response.content.decode()
        for fragment in (
            'scope=family',
            f'owner={member.pk}',
            f'group_id={group.pk}',
            'currency=USD',
            'range=12',
            'month=2026-02',
            'type=income',
        ):
            self.assertIn(fragment, html)

    def test_matrix_type_switch_changes_rows(self) -> None:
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
            {
                'tab': 'matrix',
                'month': '2026-02',
                'range': '6',
                'type': 'income',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Salary')
        self.assertNotContains(response, 'Cafe')
        self.assertContains(response, '50 000.00 RUB')
        self.assertContains(response, '40 000.00 RUB')

    def test_matrix_save_htmx_updates_progress_and_totals_oob(self) -> None:
        month = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('10000.00'),
        )
        self._expense(self.child, '2500.00', month)

        response = self.client.post(
            reverse('budget:save_planning'),
            {
                'category_id': str(self.child.pk),
                'month': month.isoformat(),
                'type': 'expense',
                'amount': '4000',
                'scope': 'my',
                'currency': 'RUB',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        self.assertIn(
            f'id="budget-matrix-progress-{self.child.pk}-2026-02"',
            content,
        )
        self.assertRegex(
            content,
            rf'<div[^>]*id="budget-matrix-progress-{self.root.pk}-2026-02"[^>]*hx-swap-oob="true"',
        )
        self.assertRegex(
            content,
            r'<div[^>]*id="budget-matrix-total-plan-2026-02"[^>]*hx-swap-oob="true"',
        )
        self.assertRegex(
            content,
            r'<div[^>]*id="budget-matrix-total-progress-2026-02"[^>]*hx-swap-oob="true"',
        )
        self.assertIn('4 000.00 RUB', content)
        self.assertNotIn('budget-matrix"', content)
        saved = Budget.objects.get(category=self.child, period=month)
        self.assertEqual(saved.amount_limit, Decimal('4000.00'))

    def test_matrix_parent_save_oob_syncs_all_descendants(self) -> None:
        month = date(2026, 2, 1)
        grandchild = Category.objects.create(
            user=self.user,
            name='Coffee',
            type=TransactionType.EXPENSE,
            parent_category=self.child,
        )
        sibling = Category.objects.create(
            user=self.user,
            name='Groceries',
            type=TransactionType.EXPENSE,
            parent_category=self.root,
        )
        for category, amount in (
            (self.root, '10000.00'),
            (self.child, '3000.00'),
            (grandchild, '500.00'),
            (sibling, '2000.00'),
        ):
            Budget.objects.create(
                user=self.user,
                category=category,
                period=month,
                currency='RUB',
                amount_limit=Decimal(amount),
            )

        response = self.client.post(
            reverse('budget:save_planning'),
            {
                'category_id': str(self.root.pk),
                'month': month.isoformat(),
                'type': 'expense',
                'amount': '9000',
                'scope': 'my',
                'currency': 'RUB',
                'range': '6',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        self.assertIn(
            f'id="budget-matrix-progress-{self.root.pk}-2026-02"',
            content,
        )
        self.assertNotIn(
            f'id="budget-matrix-plan-{self.root.pk}-2026-02"',
            content,
        )
        for category in (self.child, grandchild, sibling):
            with self.subTest(category=category.name):
                self.assertRegex(
                    content,
                    rf'<form[^>]*id="budget-matrix-plan-{category.pk}-2026-02"[^>]*hx-swap-oob="true"',
                )
                self.assertRegex(
                    content,
                    rf'<div[^>]*id="budget-matrix-progress-{category.pk}-2026-02"[^>]*hx-swap-oob="true"',
                )
        self.assertNotIn('3 000.00', content)
        self.assertNotIn('2 000.00', content)
        self.assertRegex(
            content,
            r'<div[^>]*id="budget-matrix-total-plan-2026-02"'
            r'[^>]*hx-swap-oob="true"[^>]*>9 000.00 RUB',
        )

    def test_matrix_child_save_oob_syncs_parent_without_siblings(self) -> None:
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
            amount_limit=Decimal('10000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=sibling,
            period=month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )

        response = self.client.post(
            reverse('budget:save_planning'),
            {
                'category_id': str(self.child.pk),
                'month': month.isoformat(),
                'type': 'expense',
                'amount': '4000',
                'scope': 'my',
                'currency': 'RUB',
                'range': '6',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        self.assertIn(
            f'id="budget-matrix-progress-{self.child.pk}-2026-02"',
            content,
        )
        self.assertNotIn(
            f'id="budget-matrix-plan-{self.child.pk}-2026-02"',
            content,
        )
        self.assertRegex(
            content,
            rf'<form[^>]*id="budget-matrix-plan-{self.root.pk}-2026-02"[^>]*hx-swap-oob="true"',
        )
        self.assertRegex(
            content,
            rf'<div[^>]*id="budget-matrix-progress-{self.root.pk}-2026-02"[^>]*hx-swap-oob="true"',
        )
        self.assertNotIn(
            f'id="budget-matrix-plan-{sibling.pk}-2026-02"',
            content,
        )
        self.assertNotIn(
            f'id="budget-matrix-progress-{sibling.pk}-2026-02"',
            content,
        )
        self.assertNotIn('10 000.00', content)
        self.assertRegex(
            content,
            r'<div[^>]*id="budget-matrix-total-plan-2026-02"'
            r'[^>]*hx-swap-oob="true"[^>]*>5 000.00 RUB',
        )

    def test_matrix_and_trends_handle_extreme_months(self) -> None:
        for tab in ('matrix', 'trends'):
            for range_value in ('6', '12'):
                for raw_month, expected_end in (
                    ('0001-01', date(1, int(range_value), 1)),
                    ('9999-12', date(9999, 12, 1)),
                ):
                    with self.subTest(
                        tab=tab,
                        range=range_value,
                        month=raw_month,
                    ):
                        response = self.client.get(
                            reverse('budget:list'),
                            {
                                'tab': tab,
                                'month': raw_month,
                                'range': range_value,
                            },
                        )

                        self.assertEqual(
                            response.status_code,
                            constants.SUCCESS_CODE,
                        )
                        months = response.context['budget_matrix_months']
                        self.assertEqual(len(months), int(range_value))
                        self.assertEqual(months[-1], expected_end)
                        self.assertTrue(
                            all(
                                date.min.year <= month.year <= date.max.year
                                for month in months
                            ),
                        )
                        self.assertNotContains(response, 'month=0000')
                        self.assertNotContains(response, 'month=10000')

    def test_matrix_navigation_links_keep_four_digit_year_at_lower_bound(
        self,
    ) -> None:
        response = self.client.get(
            reverse('budget:list'),
            {
                'tab': 'matrix',
                'month': '0001-01',
                'range': '6',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['next_month_param'], '0001-07')
        self.assertEqual(response.context['window_next_month_param'], '0001-12')
        content = response.content.decode()
        self.assertIn('month=0001-07', content)
        self.assertIn('month=0001-12', content)
        self.assertNotRegex(content, r'month=1-\d{2}')
        match = re.search(r'href="([^"]*month=0001-07[^"]*)"', content)
        if match is None:
            self.fail('next month navigation link not found')
        href = unescape(match.group(1))
        next_url = (
            href if href.startswith('/') else f'{reverse("budget:list")}{href}'
        )
        next_response = self.client.get(next_url)
        self.assertEqual(next_response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(next_response.context['selected_month'], date(1, 7, 1))
        self.assertEqual(
            next_response.context['budget_matrix_months'][-1],
            date(1, 7, 1),
        )

    def _matrix_form_tag(self, content: str, category: Category) -> str:
        match = re.search(
            rf'<form[^>]*id="budget-matrix-plan-{category.pk}-2026-02"[^>]*>',
            content,
        )
        if match is None:
            self.fail(f'form for category {category.pk} not found')
        return match.group(0)

    def test_matrix_plan_form_confirms_plan_level_switch(self) -> None:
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
            amount_limit=Decimal('3000.00'),
        )
        response = self.client.get(
            reverse('budget:list'),
            {
                'tab': 'matrix',
                'month': '2026-02',
                'type': 'expense',
                'range': '6',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        root_form = self._matrix_form_tag(content, self.root)
        child_form = self._matrix_form_tag(content, self.child)
        other_form = self._matrix_form_tag(content, other)
        self.assertIn('hx-confirm="', root_form)
        self.assertIn(
            'Сохранение обнулит планы подкатегорий за этот месяц. Продолжить?',
            root_form,
        )
        self.assertNotIn('hx-confirm', child_form)
        self.assertNotIn('hx-confirm', other_form)

        Budget.objects.filter(category=self.child, period=month).delete()
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=month,
            currency='RUB',
            amount_limit=Decimal('10000.00'),
        )
        response = self.client.get(
            reverse('budget:list'),
            {
                'tab': 'matrix',
                'month': '2026-02',
                'type': 'expense',
                'range': '6',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        root_form = self._matrix_form_tag(content, self.root)
        child_form = self._matrix_form_tag(content, self.child)
        other_form = self._matrix_form_tag(content, other)
        self.assertNotIn('hx-confirm', root_form)
        self.assertIn('hx-confirm="', child_form)
        self.assertIn(
            'Сохранение обнулит общий план родительской категории '
            'за этот месяц. Продолжить?',
            child_form,
        )
        self.assertNotIn('hx-confirm', other_form)

    def test_trends_tab_computes_plan_execution_and_nulls_zero_plans(
        self,
    ) -> None:
        january = date(2026, 1, 1)
        february = date(2026, 2, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=january,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        self._expense(self.root, '500.00', january)
        self._expense(self.root, '1500.00', february)
        Budget.objects.create(
            user=self.user,
            category=self.income,
            period=february,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        self._income('200.00', january)
        self._income('1000.00', february)

        response = self.client.get(
            reverse('budget:list'),
            {
                'tab': 'trends',
                'month': '2026-02',
                'range': '6',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['budget_tab'], 'trends')
        chart = response.context['trends_chart_data']
        self.assertEqual(len(chart['labels']), constants.SIX)
        expense_values = dict(
            zip(
                response.context['budget_matrix_months'],
                chart['expense'],
                strict=True,
            ),
        )
        income_values = dict(
            zip(
                response.context['budget_matrix_months'],
                chart['income'],
                strict=True,
            ),
        )
        self.assertEqual(expense_values[january], 50.0)
        self.assertIsNone(expense_values[february])
        self.assertIsNone(income_values[january])
        self.assertEqual(income_values[february], 100.0)
        self.assertContains(response, 'chart.umd.min.js?v=')
        self.assertContains(response, 'js/dist/pages/budget.js?v=')
        self.assertContains(response, 'id="budgetTrendsChart"')
        self.assertContains(response, 'id="budget-trends-data"')
        self.assertContains(response, '1 000.00 RUB')
        self.assertContains(response, '1 500.00 RUB')
        self.assertNotContains(response, 'new Chart')

    def test_month_tab_does_not_build_chart_or_matrix_data(self) -> None:
        response = self.client.get(reverse('budget:list'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['budget_tab'], 'month')
        self.assertNotIn('chart_data', response.context)
        self.assertNotIn('budget_limit_overview', response.context)
        self.assertNotIn('expense_data', response.context)
        self.assertContains(response, 'budget-tabs')

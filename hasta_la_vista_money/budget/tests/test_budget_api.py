"""Tests for the budget API endpoints."""

from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar

from django.contrib.sessions.backends.db import SessionStore
from django.test import TestCase
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory, force_authenticate

from core.test_helpers import setup_container_for_request
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.budget.views import (
    ExpenseBudgetAPIView,
    IncomeBudgetAPIView,
)
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User


class BudgetApiViewTestCase(TestCase):
    user: ClassVar[User]
    account: ClassVar[Account]
    root: ClassVar[Category]
    child: ClassVar[Category]
    income: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='budget-api-user',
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
        for month in (date(2026, 1, 1), date(2026, 2, 1)):
            Budget.objects.create(
                user=cls.user,
                category=cls.root,
                period=month,
                currency='RUB',
                amount_limit=Decimal('1000.00'),
            )
            Budget.objects.create(
                user=cls.user,
                category=cls.income,
                period=month,
                currency='RUB',
                amount_limit=Decimal('5000.00'),
            )
        moment = datetime(
            2026,
            1,
            10,
            12,
            0,
            tzinfo=timezone.get_current_timezone(),
        )
        Transaction.objects.create(
            user=cls.user,
            account=cls.account,
            category=cls.child,
            type=TransactionType.EXPENSE,
            amount=Decimal('250.50'),
            date=moment,
        )
        Transaction.objects.create(
            user=cls.user,
            account=cls.account,
            category=cls.income,
            type=TransactionType.INCOME,
            amount=Decimal('4000.00'),
            date=moment,
        )

    def _request(
        self,
        view: type[ExpenseBudgetAPIView] | type[IncomeBudgetAPIView],
        params: dict[str, str] | None = None,
    ) -> Response:
        request = APIRequestFactory().get('/', params or {})
        request.session = SessionStore()
        setup_container_for_request(request)
        force_authenticate(request, user=self.user)
        return view.as_view()(request)

    def test_expense_api_supports_month_range_and_float_serialization(
        self,
    ) -> None:
        response = self._request(
            ExpenseBudgetAPIView,
            {'start': '2026-01-01', 'end': '2026-02-01'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data['months'],
            ['2026-01-01', '2026-02-01'],
        )
        row = response.data['data'][0]
        self.assertEqual(row['category_id'], self.root.pk)
        self.assertEqual(row['fact_2026-01-01'], 250.5)
        self.assertEqual(row['plan_2026-01-01'], 1000.0)
        self.assertIsInstance(row['fact_2026-01-01'], float)
        self.assertIsInstance(row['plan_2026-01-01'], float)
        self.assertEqual(row['fact_2026-02-01'], 0.0)

    def test_income_api_uses_same_float_serialization(self) -> None:
        response = self._request(
            IncomeBudgetAPIView,
            {'start': '2026-01-01', 'end': '2026-01-01'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['months'], ['2026-01-01'])
        row = response.data['data'][0]
        self.assertEqual(row['fact_2026-01-01'], 4000.0)
        self.assertEqual(row['plan_2026-01-01'], 5000.0)
        self.assertIsInstance(row['fact_2026-01-01'], float)
        self.assertIsInstance(row['plan_2026-01-01'], float)

    def test_month_query_returns_single_month(self) -> None:
        response = self._request(ExpenseBudgetAPIView, {'month': '2026-02'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['months'], ['2026-02-01'])

    def test_multilevel_tree_rolls_facts_and_plans_in_api(self) -> None:
        groceries = Category.objects.create(
            user=self.user,
            name='Groceries',
            type=TransactionType.EXPENSE,
            parent_category=self.child,
        )
        january = date(2026, 1, 1)
        Budget.objects.create(
            user=self.user,
            category=groceries,
            period=january,
            currency='RUB',
            amount_limit=Decimal('700.00'),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=groceries,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=datetime(
                2026,
                1,
                12,
                12,
                0,
                tzinfo=timezone.get_current_timezone(),
            ),
        )

        response = self._request(
            ExpenseBudgetAPIView,
            {'month': '2026-01'},
        )

        self.assertEqual(response.status_code, 200)
        row = response.data['data'][0]
        self.assertEqual(row['fact_2026-01-01'], 350.5)
        self.assertEqual(row['plan_2026-01-01'], 700.0)

    def test_api_validates_range_bounds_for_both_endpoints(self) -> None:
        invalid_cases = [
            {'start': '2026-02-01', 'end': '2026-01-01'},
            {'start': '2026-01-01'},
            {'start': 'not-a-date', 'end': '2026-01-01'},
            {'month': '2026-13'},
            {'month': '2026-01', 'range': '0'},
            {'month': '2026-01', 'range': 'abc'},
            {'month': '9999-12', 'range': '121'},
            {'month': '0001-01', 'range': '2'},
            {'start': '0001-01-01', 'end': '9999-12-01'},
        ]
        for view in (ExpenseBudgetAPIView, IncomeBudgetAPIView):
            for params in invalid_cases:
                with self.subTest(view=view.__name__, params=params):
                    response = self._request(view, params)
                    self.assertEqual(response.status_code, 400)
                    self.assertTrue(response.data)

    def test_api_handles_extreme_but_valid_months(self) -> None:
        max_response = self._request(
            ExpenseBudgetAPIView,
            {'month': '9999-12', 'range': '2'},
        )
        min_response = self._request(
            IncomeBudgetAPIView,
            {'start': '0001-01', 'end': '0001-02'},
        )

        self.assertEqual(max_response.status_code, 200)
        self.assertEqual(
            max_response.data['months'],
            ['9999-11-01', '9999-12-01'],
        )
        self.assertEqual(min_response.status_code, 200)
        self.assertEqual(
            min_response.data['months'],
            ['0001-01-01', '0001-02-01'],
        )

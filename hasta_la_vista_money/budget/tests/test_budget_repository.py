from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import ClassVar

from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.budget.services.budget import BudgetService
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    SystemCategoryKind,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User


class BudgetRepositoryTestCase(TestCase):
    user: ClassVar[User]
    other_user: ClassVar[User]
    group: ClassVar[Group]
    period: ClassVar[date]
    category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username='budget-repo-user')
        cls.other_user = User.objects.create_user(
            username='budget-repo-other',
        )
        cls.group = Group.objects.create(name='Budget repo family')
        cls.period = date(2026, 2, 1)
        cls.category = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )

    def setUp(self) -> None:
        self.container = ApplicationContainer()
        self.repository = self.container.budget.budget_repository()

    def test_container_wires_unified_budget_service(self) -> None:
        service = self.container.budget.budget_service()

        self.assertIsInstance(service, BudgetService)
        self.assertFalse(hasattr(self.container.budget, 'planning_repository'))
        self.assertFalse(
            hasattr(self.container.budget, 'date_list_repository'),
        )

    def test_upsert_category_budget_creates_and_updates(self) -> None:
        created = self.repository.upsert_category_budget(
            user=self.user,
            category=self.category,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('500.00'),
            alert_threshold=75,
        )

        self.assertEqual(created.amount_limit, Decimal('500.00'))
        self.assertEqual(created.alert_threshold, 75)
        self.assertEqual(
            self.repository.get_category_budget(
                self.user,
                self.category,
                self.period,
                'RUB',
            ),
            created,
        )

        updated = self.repository.upsert_category_budget(
            user=self.user,
            category=self.category,
            period=date(2026, 2, 15),
            currency='RUB',
            amount_limit=Decimal('700.00'),
        )

        self.assertEqual(updated.pk, created.pk)
        self.assertEqual(updated.amount_limit, Decimal('700.00'))
        self.assertEqual(updated.alert_threshold, 75)
        self.assertEqual(Budget.objects.count(), 1)

    def test_category_budget_different_currency_is_separate(self) -> None:
        rub = self.repository.upsert_category_budget(
            user=self.user,
            category=self.category,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('500.00'),
        )
        usd = self.repository.upsert_category_budget(
            user=self.user,
            category=self.category,
            period=self.period,
            currency='USD',
            amount_limit=Decimal('10.00'),
        )

        self.assertNotEqual(rub.pk, usd.pk)
        self.assertEqual(Budget.objects.count(), 2)

    def test_upsert_overall_budget_for_user(self) -> None:
        created = self.repository.upsert_overall_budget_for_user(
            user=self.user,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
            alert_threshold=85,
        )
        updated = self.repository.upsert_overall_budget_for_user(
            user=self.user,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('40000.00'),
        )

        self.assertEqual(created.pk, updated.pk)
        self.assertIsNone(updated.category_id)
        self.assertIsNone(updated.group_id)
        self.assertEqual(updated.amount_limit, Decimal('40000.00'))
        self.assertEqual(updated.alert_threshold, 85)
        self.assertEqual(
            self.repository.get_overall_budget_for_user(
                self.user,
                self.period,
                'RUB',
            ),
            updated,
        )

    def test_upsert_overall_budget_for_group(self) -> None:
        created = self.repository.upsert_overall_budget_for_group(
            group=self.group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('50000.00'),
            alert_threshold=80,
        )
        updated = self.repository.upsert_overall_budget_for_group(
            group=self.group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('60000.00'),
        )

        self.assertEqual(created.pk, updated.pk)
        self.assertIsNone(updated.user_id)
        self.assertIsNone(updated.category_id)
        self.assertEqual(updated.group_id, self.group.pk)
        self.assertEqual(updated.amount_limit, Decimal('60000.00'))
        self.assertEqual(updated.alert_threshold, 80)
        self.assertEqual(
            self.repository.get_overall_budget_for_group(
                self.group,
                self.period,
                'RUB',
            ),
            updated,
        )

    def test_user_and_group_overall_budgets_are_independent(self) -> None:
        self.repository.upsert_overall_budget_for_user(
            user=self.user,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )
        self.repository.upsert_overall_budget_for_group(
            group=self.group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('50000.00'),
        )

        self.assertEqual(
            self.repository.get_overall_budget_for_user(
                self.user,
                self.period,
                'RUB',
            ).amount_limit,
            Decimal('30000.00'),
        )
        self.assertEqual(
            self.repository.get_overall_budget_for_group(
                self.group,
                self.period,
                'RUB',
            ).amount_limit,
            Decimal('50000.00'),
        )

    def test_delete_category_budget(self) -> None:
        self.repository.upsert_category_budget(
            user=self.user,
            category=self.category,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('500.00'),
        )

        deleted = self.repository.delete_category_budget(
            self.user,
            self.category,
            self.period,
            'RUB',
        )

        self.assertEqual(deleted, 1)
        self.assertIsNone(
            self.repository.get_category_budget(
                self.user,
                self.category,
                self.period,
                'RUB',
            ),
        )

    def test_zero_budget_methods_keep_records(self) -> None:
        category_budget = self.repository.upsert_category_budget(
            user=self.user,
            category=self.category,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('500.00'),
        )
        user_budget = self.repository.upsert_overall_budget_for_user(
            user=self.user,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )
        group_budget = self.repository.upsert_overall_budget_for_group(
            group=self.group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('50000.00'),
        )

        self.assertEqual(
            self.repository.zero_category_budget(
                self.user,
                self.category,
                self.period,
                'RUB',
            ),
            1,
        )
        self.assertEqual(
            self.repository.zero_overall_budget_for_user(
                self.user,
                self.period,
                'RUB',
            ),
            1,
        )
        self.assertEqual(
            self.repository.zero_overall_budget_for_group(
                self.group,
                self.period,
                'RUB',
            ),
            1,
        )

        for budget in (category_budget, user_budget, group_budget):
            budget.refresh_from_db()
            self.assertEqual(budget.amount_limit, Decimal(0))

    def test_upsert_category_budget_rejects_system_category(self) -> None:
        system_category = Category.objects.get(
            user=self.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
        )

        with self.assertRaises(ValidationError):
            self.repository.upsert_category_budget(
                user=self.user,
                category=system_category,
                period=self.period,
                currency='RUB',
                amount_limit=Decimal('500.00'),
            )

        self.assertFalse(Budget.objects.exists())

    def test_upsert_category_budget_rejects_foreign_category(self) -> None:
        foreign_category = Category.objects.create(
            user=self.other_user,
            name='Foreign budget category',
            type=TransactionType.EXPENSE,
        )

        with self.assertRaises(ValidationError):
            self.repository.upsert_category_budget(
                user=self.user,
                category=foreign_category,
                period=self.period,
                currency='RUB',
                amount_limit=Decimal('500.00'),
            )

        self.assertFalse(Budget.objects.exists())

    def test_delete_overall_budgets(self) -> None:
        self.repository.upsert_overall_budget_for_user(
            user=self.user,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )
        self.repository.upsert_overall_budget_for_group(
            group=self.group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('50000.00'),
        )

        self.assertEqual(
            self.repository.delete_overall_budget_for_user(
                self.user,
                self.period,
                'RUB',
            ),
            1,
        )
        self.assertIsNone(
            self.repository.get_overall_budget_for_user(
                self.user,
                self.period,
                'RUB',
            ),
        )
        self.assertIsNotNone(
            self.repository.get_overall_budget_for_group(
                self.group,
                self.period,
                'RUB',
            ),
        )
        self.assertEqual(
            self.repository.delete_overall_budget_for_group(
                self.group,
                self.period,
                'RUB',
            ),
            1,
        )

    def test_get_periods_includes_current_month_without_budget(self) -> None:
        current_month = timezone.localdate().replace(day=1)

        self.assertEqual(
            self.repository.get_periods([self.user]),
            [current_month],
        )
        self.assertFalse(Budget.objects.exists())

    def test_get_periods_returns_sorted_user_and_group_periods(self) -> None:
        current_month = timezone.localdate().replace(day=1)
        later = date(2026, 3, 1)
        earlier = date(2026, 1, 1)
        self.repository.upsert_category_budget(
            user=self.user,
            category=self.category,
            period=later,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )
        self.repository.upsert_overall_budget_for_user(
            user=self.user,
            period=earlier,
            currency='RUB',
            amount_limit=Decimal('200.00'),
        )
        self.repository.upsert_overall_budget_for_group(
            group=self.group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('300.00'),
        )

        self.assertEqual(
            self.repository.get_periods([self.user], group=self.group),
            sorted({earlier, self.period, later, current_month}),
        )
        self.assertEqual(
            self.repository.get_periods([self.user]),
            sorted({earlier, later, current_month}),
        )
        self.assertEqual(
            self.repository.get_periods([self.other_user]),
            [current_month],
        )

    def test_get_periods_includes_months_with_transactions(self) -> None:
        current_month = timezone.localdate().replace(day=1)
        transaction_month = date(2025, 12, 1)
        account = Account.objects.create(
            user=self.user,
            name_account='Budget repo account',
            currency='RUB',
        )
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=self.category,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=datetime(
                2025,
                12,
                10,
                tzinfo=timezone.get_current_timezone(),
            ),
        )
        other_account = Account.objects.create(
            user=self.other_user,
            name_account='Other budget repo account',
            currency='RUB',
        )
        other_category = Category.objects.create(
            user=self.other_user,
            name='Other Food',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.other_user,
            account=other_account,
            category=other_category,
            type=TransactionType.EXPENSE,
            amount=Decimal('50.00'),
            date=datetime(
                2024,
                6,
                10,
                tzinfo=timezone.get_current_timezone(),
            ),
        )

        self.assertEqual(
            self.repository.get_periods([self.user]),
            sorted({transaction_month, current_month}),
        )

    def test_get_periods_ignores_future_transactions(self) -> None:
        current_month = timezone.localdate().replace(day=1)
        future_month = (current_month + timedelta(days=32)).replace(day=1)
        account = Account.objects.create(
            user=self.user,
            name_account='Budget repo future account',
            currency='RUB',
        )
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=self.category,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=datetime(
                future_month.year,
                future_month.month,
                10,
                tzinfo=timezone.get_current_timezone(),
            ),
        )

        self.assertEqual(
            self.repository.get_periods([self.user]),
            [current_month],
        )

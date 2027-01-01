from datetime import date
from decimal import Decimal
from typing import ClassVar

from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.transactions.models import (
    Category,
    SystemCategoryKind,
    TransactionType,
)
from hasta_la_vista_money.users.models import User


class BudgetModelTestCase(TestCase):
    user: ClassVar[User]
    other_user: ClassVar[User]
    period: ClassVar[date]
    expense_category: ClassVar[Category]
    income_category: ClassVar[Category]
    foreign_category: ClassVar[Category]
    system_category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username='budget-model-user')
        cls.other_user = User.objects.create_user(
            username='budget-model-other',
        )
        cls.period = date(2026, 1, 1)
        cls.expense_category = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        cls.income_category = Category.objects.create(
            user=cls.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        cls.foreign_category = Category.objects.create(
            user=cls.other_user,
            name='Other food',
            type=TransactionType.EXPENSE,
        )
        cls.system_category = Category.objects.get(
            user=cls.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
        )

    def setUp(self) -> None:
        self.group = Group.objects.create(name='Budget model family')


class BudgetModelConstraintsTest(BudgetModelTestCase):
    def test_user_and_group_fields_are_nullable_as_designed(self) -> None:
        user_field = Budget._meta.get_field('user')
        group_field = Budget._meta.get_field('group')

        self.assertTrue(user_field.null)
        self.assertTrue(group_field.null)

    def test_family_overall_budget_is_stored_on_group(self) -> None:
        budget = Budget.objects.create(
            group=self.group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )

        self.assertIsNone(budget.user_id)
        self.assertIsNotNone(budget.group_id)
        self.assertEqual(budget.group, self.group)

    def test_income_category_budget_is_allowed(self) -> None:
        budget = Budget(
            user=self.user,
            category=self.income_category,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('50000.00'),
        )

        budget.full_clean()
        budget.save()

        self.assertEqual(budget.category, self.income_category)

    def test_clean_rejects_system_category(self) -> None:
        budget = Budget(
            user=self.user,
            category=self.system_category,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )

        with self.assertRaises(ValidationError):
            budget.full_clean()

    def test_clean_rejects_foreign_category(self) -> None:
        budget = Budget(
            user=self.user,
            category=self.foreign_category,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )

        with self.assertRaises(ValidationError):
            budget.full_clean()

    def test_clean_rejects_category_budget_with_group(self) -> None:
        budget = Budget(
            user=self.user,
            group=self.group,
            category=self.expense_category,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )

        with self.assertRaises(ValidationError):
            budget.full_clean()

    def test_clean_rejects_category_budget_without_user(self) -> None:
        budget = Budget(
            category=self.expense_category,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )

        with self.assertRaises(ValidationError):
            budget.full_clean()

    def test_clean_rejects_overall_budget_with_both_owners(self) -> None:
        budget = Budget(
            user=self.user,
            group=self.group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )

        with self.assertRaises(ValidationError):
            budget.full_clean()

    def test_clean_rejects_overall_budget_without_owner(self) -> None:
        budget = Budget(
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )

        with self.assertRaises(ValidationError):
            budget.full_clean()

    def test_db_rejects_category_budget_without_user(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            Budget.objects.create(
                user=None,
                category=self.expense_category,
                period=self.period,
                currency='RUB',
                amount_limit=Decimal('100.00'),
            )

    def test_db_rejects_category_budget_with_group(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            Budget.objects.create(
                user=self.user,
                group=self.group,
                category=self.expense_category,
                period=self.period,
                currency='RUB',
                amount_limit=Decimal('100.00'),
            )

    def test_db_rejects_overall_budget_with_both_owners(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            Budget.objects.create(
                user=self.user,
                group=self.group,
                period=self.period,
                currency='RUB',
                amount_limit=Decimal('100.00'),
            )

    def test_db_rejects_overall_budget_without_owner(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            Budget.objects.create(
                user=None,
                group=None,
                period=self.period,
                currency='RUB',
                amount_limit=Decimal('100.00'),
            )

    def test_unique_category_budget_per_user_period_currency(self) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.expense_category,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )

        with self.assertRaises(IntegrityError), transaction.atomic():
            Budget.objects.create(
                user=self.user,
                category=self.expense_category,
                period=self.period,
                currency='RUB',
                amount_limit=Decimal('200.00'),
            )

    def test_unique_overall_budget_for_group_period_currency(self) -> None:
        Budget.objects.create(
            group=self.group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )

        with self.assertRaises(IntegrityError), transaction.atomic():
            Budget.objects.create(
                group=self.group,
                period=self.period,
                currency='RUB',
                amount_limit=Decimal('200.00'),
            )

    def test_group_and_personal_overall_budgets_can_coexist(self) -> None:
        personal = Budget.objects.create(
            user=self.user,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )
        family = Budget.objects.create(
            group=self.group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('200.00'),
        )

        self.assertEqual(personal.category_id, None)
        self.assertEqual(family.category_id, None)
        self.assertEqual(Budget.objects.count(), 2)

    def test_deleting_group_deletes_family_budget(self) -> None:
        budget = Budget.objects.create(
            group=self.group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )

        self.group.delete()

        self.assertFalse(Budget.objects.filter(pk=budget.pk).exists())

    def test_other_groups_can_have_same_overall_period(self) -> None:
        other_group = Group.objects.create(name='Other family')
        Budget.objects.create(
            group=self.group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )
        other = Budget.objects.create(
            group=other_group,
            period=self.period,
            currency='RUB',
            amount_limit=Decimal('100.00'),
        )

        self.assertEqual(other.group, other_group)

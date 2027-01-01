"""Tests for TransactionForm and CategoryForm validation."""

from decimal import Decimal
from typing import ClassVar

from django.test import TestCase

from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.forms import (
    CategoryForm,
    TransactionForm,
)
from hasta_la_vista_money.transactions.models import Category, TransactionType
from hasta_la_vista_money.users.models import User


class TransactionFormTest(TestCase):
    fixtures = ['users.yaml']
    user: ClassVar[User]
    account: ClassVar[Account]
    income_category: ClassVar[Category]
    expense_category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.get(pk=1)
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Карта',
            balance=Decimal('500.00'),
            currency='RUB',
            type_account='D',
        )
        cls.income_category = Category.objects.create(
            user=cls.user,
            name='Зарплата',
            type=TransactionType.INCOME,
        )
        cls.expense_category = Category.objects.create(
            user=cls.user,
            name='Еда',
            type=TransactionType.EXPENSE,
        )

    def _build_form(self, **overrides: object) -> TransactionForm:
        data = {
            'type': TransactionType.EXPENSE,
            'category': self.expense_category.pk,
            'account': self.account.pk,
            'date': '2026-04-01T12:00',
            'amount': '100.00',
            **overrides,
        }
        return TransactionForm(
            data=data,
            category_queryset=Category.objects.filter(user=self.user),
            account_queryset=Account.objects.filter(user=self.user),
        )

    def test_valid_expense_within_balance(self) -> None:
        form = self._build_form()
        self.assertTrue(form.is_valid(), msg=form.errors)

    def test_naive_date_made_aware(self) -> None:
        form = self._build_form()
        self.assertTrue(form.is_valid())
        self.assertIsNotNone(form.cleaned_data['date'].tzinfo)

    def test_category_type_mismatch_rejected(self) -> None:
        form = self._build_form(category=self.income_category.pk)
        self.assertFalse(form.is_valid())
        self.assertIn('category', form.errors)

    def test_expense_exceeding_balance_rejected(self) -> None:
        form = self._build_form(amount='9999.00')
        self.assertFalse(form.is_valid())
        self.assertIn('account', form.errors)

    def test_income_does_not_check_balance(self) -> None:
        form = self._build_form(
            type=TransactionType.INCOME,
            category=self.income_category.pk,
            amount='9999.00',
        )
        self.assertTrue(form.is_valid(), msg=form.errors)

    def test_income_on_credit_card_rejected_with_transfer_link(self) -> None:
        card = Account.objects.create(
            user=self.user,
            name_account='Кредитка',
            type_account='CreditCard',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        form = self._build_form(
            type=TransactionType.INCOME,
            category=self.income_category.pk,
            account=card.pk,
            amount='199.00',
        )
        self.assertFalse(form.is_valid())
        self.assertIn('account', form.errors)
        self.assertIn(
            'На кредитную карту нельзя внести доход',
            str(form.errors['account']),
        )
        transfer_url = form.credit_card_transfer_url
        if transfer_url is None:
            self.fail('transfer url was not built')
        self.assertIn('transfer-money', transfer_url)
        self.assertIn(f'to_account={card.pk}', transfer_url)
        self.assertIn('amount=199.00', transfer_url)


class CategoryFormTest(TestCase):
    fixtures = ['users.yaml']
    user: ClassVar[User]
    income_parent: ClassVar[Category]
    expense_parent: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.get(pk=1)
        cls.income_parent = Category.objects.create(
            user=cls.user,
            name='Доходы',
            type=TransactionType.INCOME,
        )
        cls.expense_parent = Category.objects.create(
            user=cls.user,
            name='Дом',
            type=TransactionType.EXPENSE,
        )

    def test_create_with_matching_parent_valid(self) -> None:
        form = CategoryForm(
            data={
                'name': 'Аренда',
                'type': TransactionType.EXPENSE,
                'parent_category': self.expense_parent.pk,
            },
            category_queryset=Category.objects.filter(
                user=self.user,
                type=TransactionType.EXPENSE,
            ),
        )
        self.assertTrue(form.is_valid(), msg=form.errors)

    def test_parent_type_mismatch_rejected(self) -> None:
        form = CategoryForm(
            data={
                'name': 'Аренда',
                'type': TransactionType.EXPENSE,
                'parent_category': self.income_parent.pk,
            },
            category_queryset=Category.objects.filter(user=self.user),
        )
        self.assertFalse(form.is_valid())
        self.assertIn('parent_category', form.errors)

    def test_blank_parent_allowed(self) -> None:
        form = CategoryForm(
            data={
                'name': 'Без родителя',
                'type': TransactionType.INCOME,
                'parent_category': '',
            },
            category_queryset=Category.objects.filter(
                user=self.user,
                type=TransactionType.INCOME,
            ),
        )
        self.assertTrue(form.is_valid(), msg=form.errors)

    def test_parent_cannot_be_self(self) -> None:
        form = CategoryForm(
            data={
                'name': self.expense_parent.name,
                'type': TransactionType.EXPENSE,
                'parent_category': self.expense_parent.pk,
            },
            instance=self.expense_parent,
            category_queryset=Category.objects.filter(
                user=self.user,
                type=TransactionType.EXPENSE,
            ),
        )
        self.assertFalse(form.is_valid())
        self.assertIn('parent_category', form.errors)
        self.assertIn(
            'не может быть родителем самой себе или своей подкатегории',
            str(form.errors['parent_category']),
        )

    def test_parent_cannot_be_descendant(self) -> None:
        child = Category.objects.create(
            user=self.user,
            name='Ванная',
            type=TransactionType.EXPENSE,
            parent_category=self.expense_parent,
        )
        form = CategoryForm(
            data={
                'name': self.expense_parent.name,
                'type': TransactionType.EXPENSE,
                'parent_category': child.pk,
            },
            instance=self.expense_parent,
            category_queryset=Category.objects.filter(
                user=self.user,
                type=TransactionType.EXPENSE,
            ),
        )
        self.assertFalse(form.is_valid())
        self.assertIn('parent_category', form.errors)
        self.assertIn(
            'не может быть родителем самой себе или своей подкатегории',
            str(form.errors['parent_category']),
        )

    def test_system_category_cannot_be_parent(self) -> None:
        system = Category.objects.create(
            user=self.user,
            name='Системная',
            type=TransactionType.EXPENSE,
            system_kind='balance_adjustment',
        )
        form = CategoryForm(
            data={
                'name': 'Аренда',
                'type': TransactionType.EXPENSE,
                'parent_category': system.pk,
            },
            category_queryset=Category.objects.filter(
                user=self.user,
                type=TransactionType.EXPENSE,
            ),
        )
        self.assertFalse(form.is_valid())
        self.assertIn('parent_category', form.errors)
        self.assertIn(
            'Системную категорию нельзя выбрать родительской',
            str(form.errors['parent_category']),
        )

    def test_parent_depth_limit_accounts_for_branch_height(self) -> None:
        root = Category.objects.create(
            user=self.user,
            name='Корень',
            type=TransactionType.EXPENSE,
        )
        second_level = Category.objects.create(
            user=self.user,
            name='Второй уровень',
            type=TransactionType.EXPENSE,
            parent_category=root,
        )
        branch = Category.objects.create(
            user=self.user,
            name='Ветка',
            type=TransactionType.EXPENSE,
        )
        Category.objects.create(
            user=self.user,
            name='Дочерняя ветка',
            type=TransactionType.EXPENSE,
            parent_category=branch,
        )
        form = CategoryForm(
            data={
                'name': branch.name,
                'type': TransactionType.EXPENSE,
                'parent_category': second_level.pk,
            },
            instance=branch,
            category_queryset=Category.objects.filter(
                user=self.user,
                type=TransactionType.EXPENSE,
            ),
        )
        self.assertFalse(form.is_valid())
        self.assertIn('parent_category', form.errors)
        self.assertIn(
            'Превышена максимальная глубина вложенности категорий',
            str(form.errors['parent_category']),
        )

        allowed_form = CategoryForm(
            data={
                'name': branch.name,
                'type': TransactionType.EXPENSE,
                'parent_category': root.pk,
            },
            instance=branch,
            category_queryset=Category.objects.filter(
                user=self.user,
                type=TransactionType.EXPENSE,
            ),
        )
        self.assertTrue(allowed_form.is_valid(), msg=allowed_form.errors)

    def test_leaf_parent_at_max_parent_depth_valid(self) -> None:
        root = Category.objects.create(
            user=self.user,
            name='Корень листа',
            type=TransactionType.EXPENSE,
        )
        second_level = Category.objects.create(
            user=self.user,
            name='Родитель листа',
            type=TransactionType.EXPENSE,
            parent_category=root,
        )
        leaf = Category.objects.create(
            user=self.user,
            name='Лист',
            type=TransactionType.EXPENSE,
        )
        form = CategoryForm(
            data={
                'name': leaf.name,
                'type': TransactionType.EXPENSE,
                'parent_category': second_level.pk,
            },
            instance=leaf,
            category_queryset=Category.objects.filter(
                user=self.user,
                type=TransactionType.EXPENSE,
            ),
        )
        self.assertTrue(form.is_valid(), msg=form.errors)

    def test_unrelated_parent_allowed(self) -> None:
        unrelated = Category.objects.create(
            user=self.user,
            name='Прочее',
            type=TransactionType.EXPENSE,
        )
        form = CategoryForm(
            instance=self.expense_parent,
            data={
                'name': self.expense_parent.name,
                'type': TransactionType.EXPENSE,
                'parent_category': unrelated.pk,
            },
            category_queryset=Category.objects.filter(
                user=self.user,
                type=TransactionType.EXPENSE,
            ),
        )
        self.assertTrue(form.is_valid(), msg=form.errors)

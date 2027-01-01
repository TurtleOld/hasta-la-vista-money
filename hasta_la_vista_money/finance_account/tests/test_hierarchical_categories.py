"""Hierarchical categories in creation and editing entry points."""

from decimal import Decimal
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hasta_la_vista_money.constants import ACCOUNT_TYPE_DEBIT_CARD
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    SystemCategoryKind,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User


class HierarchicalCategoryViewsTest(TestCase):
    """Edit, create, and quick-add pages expose the category tree."""

    user: ClassVar[User]
    account: ClassVar[Account]
    parent: ClassVar[Category]
    child: ClassVar[Category]
    grandchild: ClassVar[Category]
    deep: ClassVar[Category]
    income_parent: ClassVar[Category]
    income_child: ClassVar[Category]
    system: ClassVar[Category]
    transaction: ClassVar[Transaction]
    child_label: ClassVar[str]
    deep_label: ClassVar[str]
    income_child_label: ClassVar[str]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username='tree-user')
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Карта',
            type_account=ACCOUNT_TYPE_DEBIT_CARD,
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        cls.parent = Category.objects.create(
            user=cls.user,
            name='Дом и ЖКХ',
            type=TransactionType.EXPENSE,
        )
        cls.child = Category.objects.create(
            user=cls.user,
            name='Аренда',
            type=TransactionType.EXPENSE,
            parent_category=cls.parent,
        )
        cls.child_label = '\u00a0\u00a0\u00a0↳ Аренда'
        cls.grandchild = Category.objects.create(
            user=cls.user,
            name='Водоснабжение',
            type=TransactionType.EXPENSE,
            parent_category=cls.child,
        )
        cls.deep = Category.objects.create(
            user=cls.user,
            name='Счётчик',
            type=TransactionType.EXPENSE,
            parent_category=cls.grandchild,
        )
        cls.deep_label = '\u00a0' * 9 + '↳ Счётчик'
        cls.income_parent = Category.objects.create(
            user=cls.user,
            name='Зарплата',
            type=TransactionType.INCOME,
        )
        cls.income_child = Category.objects.create(
            user=cls.user,
            name='Аванс',
            type=TransactionType.INCOME,
            parent_category=cls.income_parent,
        )
        cls.income_child_label = '\u00a0\u00a0\u00a0↳ Аванс'
        cls.system = Category.objects.get(
            user=cls.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
        )
        cls.transaction = Transaction.objects.create(
            user=cls.user,
            account=cls.account,
            category=cls.parent,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=timezone.now(),
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

    @staticmethod
    def _assert_parent_before_child(
        test: TestCase,
        content: str,
        parent_text: str,
        child_text: str,
    ) -> None:
        parent_pos = content.find(parent_text)
        child_pos = content.find(child_text)
        if parent_pos < 0:
            test.fail(f'parent label not found: {parent_text}')
        if child_pos < 0:
            test.fail(f'child label not found: {child_text}')
        test.assertLess(parent_pos, child_pos)

    def test_update_view_shows_hierarchical_choices(self) -> None:
        response = self.client.get(
            reverse(
                'finance_account:transaction_change',
                args=[self.transaction.pk],
            ),
        )

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn('<optgroup label="Расходы">', html)
        self.assertIn('<optgroup label="Доходы">', html)
        self._assert_parent_before_child(
            self,
            html,
            f'>{self.parent.name}</option>',
            f'>{self.child_label}</option>',
        )
        self._assert_parent_before_child(
            self,
            html,
            f'>{self.income_parent.name}</option>',
            f'>{self.income_child_label}</option>',
        )
        self.assertIn(f'>{self.deep_label}</option>', html)
        self.assertNotIn(f'value="{self.system.pk}"', html)

    def test_update_view_saves_child_category(self) -> None:
        response = self.client.post(
            reverse(
                'finance_account:transaction_change',
                args=[self.transaction.pk],
            ),
            {
                'type': self.transaction.type,
                'category': self.child.pk,
                'account': self.account.pk,
                'date': timezone.localtime().strftime('%Y-%m-%dT%H:%M'),
                'amount': '100.00',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.transaction.refresh_from_db()
        self.assertEqual(self.transaction.category, self.child)

    def test_update_view_saves_deep_category(self) -> None:
        response = self.client.post(
            reverse(
                'finance_account:transaction_change',
                args=[self.transaction.pk],
            ),
            {
                'type': self.transaction.type,
                'category': self.deep.pk,
                'account': self.account.pk,
                'date': timezone.localtime().strftime('%Y-%m-%dT%H:%M'),
                'amount': '100.00',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.transaction.refresh_from_db()
        self.assertEqual(self.transaction.category, self.deep)

    def test_create_view_shows_hierarchical_categories(self) -> None:
        response = self.client.get(reverse('finances_create'))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn(self.child_label, html)
        self.assertIn(self.deep_label, html)
        self._assert_parent_before_child(
            self,
            html,
            f'data-category-name="{self.parent.name}"',
            f'data-category-name="{self.child.name}"',
        )
        self._assert_parent_before_child(
            self,
            html,
            f'data-category-name="{self.income_parent.name}"',
            f'data-category-name="{self.income_child.name}"',
        )
        self.assertNotIn(
            f'data-category-id="{self.system.pk}"',
            html,
        )

    def test_create_view_saves_child_category(self) -> None:
        response = self.client.post(
            reverse('finances_create'),
            {
                'operation_type': 'expense',
                'category': self.child.pk,
                'account': self.account.pk,
                'amount': '50.00',
                'date': '2026-12-14T10:30',
            },
        )

        self.assertEqual(response.status_code, 302)
        saved = Transaction.objects.latest('pk')
        self.assertEqual(saved.category, self.child)
        self.assertEqual(saved.amount, Decimal('50.00'))

    def test_save_and_add_redirect_keeps_child_category_param(self) -> None:
        response = self.client.post(
            reverse('finances_create'),
            {
                'operation_type': 'expense',
                'category': self.child.pk,
                'account': self.account.pk,
                'amount': '50.00',
                'date': '2026-12-14T10:30',
                'action': 'save_and_add',
            },
        )

        self.assertEqual(response.status_code, 302)
        params = parse_qs(urlsplit(response['Location']).query)
        self.assertEqual(params['category'], [str(self.child.pk)])

    def test_drawer_config_shows_hierarchical_categories(self) -> None:
        response = self.client.get(reverse('finance_account:list'))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn(self.child_label, html)
        self.assertIn(self.deep_label, html)
        self._assert_parent_before_child(
            self,
            html,
            f'"name": "{self.parent.name}"',
            f'"name": "{self.child_label}"',
        )
        self._assert_parent_before_child(
            self,
            html,
            f'"name": "{self.income_parent.name}"',
            f'"name": "{self.income_child_label}"',
        )
        self.assertNotIn(f'"id": {self.system.pk}', html)

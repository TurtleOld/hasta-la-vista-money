"""Hierarchical category choices for transaction forms."""

from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, cast

from django.test import TestCase

from hasta_la_vista_money.custom_mixin import get_category_choices
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.forms import TransactionForm
from hasta_la_vista_money.transactions.models import (
    Category,
    SystemCategoryKind,
    TransactionType,
)
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from django.forms import ModelChoiceField


class CategoryChoicesTest(TestCase):
    """The in-memory tree builder keeps order, depth, and safety."""

    user: ClassVar[User]
    parent: ClassVar[Category]
    child: ClassVar[Category]
    grandchild: ClassVar[Category]
    great_grandchild: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username='choices-user')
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
        cls.grandchild = Category.objects.create(
            user=cls.user,
            name='Водоснабжение',
            type=TransactionType.EXPENSE,
            parent_category=cls.child,
        )
        cls.great_grandchild = Category.objects.create(
            user=cls.user,
            name='Счётчик',
            type=TransactionType.EXPENSE,
            parent_category=cls.grandchild,
        )

    def test_choices_keep_deep_categories_with_nbsp_indent(self) -> None:
        choices = list(
            get_category_choices(
                Category.objects.filter(
                    user=self.user,
                    type=TransactionType.EXPENSE,
                    system_kind='',
                ),
            ),
        )

        self.assertEqual(
            choices,
            [
                (self.parent.pk, 'Дом и ЖКХ'),
                (self.child.pk, '\u00a0\u00a0\u00a0↳ Аренда'),
                (
                    self.grandchild.pk,
                    '\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0↳ Водоснабжение',
                ),
                (
                    self.great_grandchild.pk,
                    '\u00a0' * 9 + '↳ Счётчик',
                ),
            ],
        )

    def test_choices_clamp_indent_to_max_level(self) -> None:
        choices = list(
            get_category_choices(
                Category.objects.filter(
                    user=self.user,
                    type=TransactionType.EXPENSE,
                    system_kind='',
                ),
                max_level=2,
            ),
        )

        self.assertIn(
            (
                self.great_grandchild.pk,
                '\u00a0' * 6 + '↳ Счётчик',
            ),
            choices,
        )

    def test_choices_query_database_once(self) -> None:
        with self.assertNumQueries(1):
            choices = list(
                get_category_choices(
                    Category.objects.filter(
                        user=self.user,
                        type=TransactionType.EXPENSE,
                        system_kind='',
                    ),
                ),
            )

        self.assertTrue(choices)

    def test_choices_treat_orphan_as_root(self) -> None:
        queryset = Category.objects.filter(
            user=self.user,
            pk__in=[self.child.pk, self.grandchild.pk],
        )

        choices = list(get_category_choices(queryset))

        self.assertEqual(
            choices,
            [
                (self.child.pk, 'Аренда'),
                (
                    self.grandchild.pk,
                    '\u00a0\u00a0\u00a0↳ Водоснабжение',
                ),
            ],
        )

    def test_choices_survive_cycles(self) -> None:
        cycle_a = Category.objects.create(
            user=self.user,
            name='Цикл А',
            type=TransactionType.EXPENSE,
        )
        cycle_b = Category.objects.create(
            user=self.user,
            name='Цикл Б',
            type=TransactionType.EXPENSE,
            parent_category=cycle_a,
        )
        Category.objects.filter(pk=cycle_a.pk).update(parent_category=cycle_b)

        choices = list(
            get_category_choices(
                Category.objects.filter(
                    pk__in=[cycle_a.pk, cycle_b.pk],
                ),
            ),
        )

        self.assertEqual(
            choices,
            [
                (cycle_a.pk, 'Цикл А'),
                (cycle_b.pk, '\u00a0\u00a0\u00a0↳ Цикл Б'),
            ],
        )


class TransactionFormCategoryChoicesTest(TestCase):
    """TransactionForm exposes hierarchical choices without system rows."""

    user: ClassVar[User]
    account: ClassVar[Account]
    parent: ClassVar[Category]
    child: ClassVar[Category]
    system: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username='form-choices-user')
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Карта',
            balance=Decimal('500.00'),
            currency='RUB',
            type_account='D',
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
        cls.system = Category.objects.get(
            user=cls.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
        )

    def test_choices_are_hierarchical_and_skip_system_category(self) -> None:
        form = TransactionForm(
            category_queryset=Category.objects.filter(user=self.user),
            account_queryset=Account.objects.filter(user=self.user),
        )

        category_field = cast(
            'ModelChoiceField[Category]',
            form.fields['category'],
        )
        choices = list(cast('list[tuple[Any, str]]', category_field.choices))

        self.assertIn((self.parent.pk, 'Дом и ЖКХ'), choices)
        self.assertIn(
            (self.child.pk, '\u00a0\u00a0\u00a0↳ Аренда'),
            choices,
        )
        self.assertNotIn(
            self.system.pk,
            [category_id for category_id, _ in choices],
        )
        self.assertLess(
            [category_id for category_id, _ in choices].index(self.parent.pk),
            [category_id for category_id, _ in choices].index(self.child.pk),
        )

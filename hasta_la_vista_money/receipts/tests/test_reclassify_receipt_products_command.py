"""Tests for the reclassify_receipt_products management command."""

from __future__ import annotations

import json
from io import StringIO
from typing import Any, ClassVar

import httpx
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from hasta_la_vista_money import constants
from hasta_la_vista_money.receipts.models import (
    Product,
    ProductCategory,
    ProductCategorySource,
    ProductNameCategoryMapping,
)
from hasta_la_vista_money.receipts.product_category_constants import (
    normalize_product_name,
)
from hasta_la_vista_money.receipts.repositories import (
    ProductCategoryRepository,
)
from hasta_la_vista_money.users.models import User

from .test_external_category import _patched_http

_COMMAND_NAME = 'reclassify_receipt_products'


def _external_decision(category: str) -> dict[str, Any]:
    """Build a chat-completion response selecting an existing category."""
    return {
        'choices': [
            {
                'message': {
                    'content': json.dumps(
                        {'action': 'existing', 'category': category},
                    ),
                },
            },
        ],
    }


def _chat_handler(
    response: httpx.Response,
) -> Any:
    """Return a mock transport handler answering chat completions."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return response

    return handler


class ReclassifyReceiptProductsCommandTests(TestCase):
    """Command flags, database writes and stage reporting."""

    user: ClassVar[User]
    other_user: ClassVar[User]
    category_repository: ClassVar[ProductCategoryRepository]
    default_category: ClassVar[ProductCategory]
    dairy: ClassVar[ProductCategory]

    @classmethod
    def setUpTestData(cls) -> None:
        """Create two owners with the seeded category directory."""
        cls.user = User.objects.create_user(
            username='command-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.other_user = User.objects.create_user(
            username='other-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.category_repository = ProductCategoryRepository()
        cls.default_category = cls._category(
            cls.user,
            constants.DEFAULT_PRODUCT_CATEGORY,
        )
        cls.dairy = cls._category(cls.user, 'Молочные продукты и яйца')

    @classmethod
    def _category(cls, user: User, name: str) -> ProductCategory:
        """Return the seeded category of an owner, creating it if missing."""
        category = cls.category_repository.get_by_name(user=user, name=name)
        if category is None:
            return cls.category_repository.get_or_create_category(
                user=user,
                name=name,
            )
        return category

    def _pin(self, product_name: str, category: ProductCategory) -> None:
        """Pin a normalized product name to a category."""
        ProductNameCategoryMapping.objects.create(
            user=category.user,
            normalized_product_name=normalize_product_name(product_name),
            category=category,
        )

    def _run(self, *args: str) -> str:
        """Run the command and return everything it printed."""
        output = StringIO()
        call_command(_COMMAND_NAME, *args, stdout=output)
        return output.getvalue()

    def test_dry_run_is_the_default_and_writes_nothing(self) -> None:
        """Without --apply the preview leaves the rows alone."""
        product = Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=self.default_category,
        )
        self._pin('Кефир Здравушка', self.dairy)

        output = self._run()

        self.assertIn('[dry-run]', output)
        self.assertIn('«Кефир Здравушка»', output)
        self.assertIn('«Молочные продукты и яйца»', output)
        self.assertIn('[name_match]', output)
        self.assertIn('Перенесено товаров: 1', output)
        self.assertIn('--apply', output)
        product.refresh_from_db()
        self.assertEqual(product.category, self.default_category)

    def test_apply_updates_the_product_row(self) -> None:
        """--apply writes the category and its source."""
        product = Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=self.default_category,
        )
        self._pin('Кефир Здравушка', self.dairy)

        output = self._run('--apply')

        self.assertIn('[apply]', output)
        product.refresh_from_db()
        self.assertEqual(product.category, self.dairy)
        self.assertEqual(
            product.category_source,
            ProductCategorySource.NAME_MATCH,
        )

    def test_username_limits_the_run_to_one_owner(self) -> None:
        """--username leaves other owners' products untouched."""
        own = Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=self.default_category,
        )
        foreign = Product.objects.create(
            user=self.other_user,
            product_name='Кефир Здравушка',
            category=self._category(
                self.other_user,
                constants.DEFAULT_PRODUCT_CATEGORY,
            ),
        )
        self._pin('Кефир Здравушка', self.dairy)
        self._pin(
            'Кефир Здравушка',
            self._category(self.other_user, 'Молочные продукты и яйца'),
        )

        output = self._run('--apply', '--username', 'command-user')

        own.refresh_from_db()
        foreign.refresh_from_db()
        self.assertEqual(own.category, self.dairy)
        self.assertEqual(
            foreign.category,
            self._category(
                self.other_user,
                constants.DEFAULT_PRODUCT_CATEGORY,
            ),
        )
        self.assertIn('command-user', output)
        self.assertNotIn('other-user', output)

    def test_unknown_username_is_rejected(self) -> None:
        """A username that does not exist stops the command."""
        with self.assertRaises(CommandError):
            self._run('--username', 'missing-user')

    def test_category_flag_selects_only_that_category(self) -> None:
        """--category replaces the default source selection."""
        snacks = self._category(self.user, 'Снеки')
        snack = Product.objects.create(
            user=self.user,
            product_name='Чипсы',
            category=snacks,
        )
        default_product = Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=self.default_category,
        )
        self._pin('Чипсы', self.dairy)
        self._pin('Кефир Здравушка', self.dairy)

        self._run('--apply', '--category', 'Снеки')

        snack.refresh_from_db()
        default_product.refresh_from_db()
        self.assertEqual(snack.category, self.dairy)
        self.assertEqual(default_product.category, self.default_category)

    def test_category_flag_skips_uncategorized_rows(self) -> None:
        """--include-uncategorized opts categoriless rows back in."""
        uncategorized = Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=None,
        )
        self._pin('Кефир Здравушка', self.dairy)

        self._run('--apply', '--category', 'Прочее')
        uncategorized.refresh_from_db()
        self.assertIsNone(uncategorized.category)

        self._run(
            '--apply',
            '--category',
            'Прочее',
            '--include-uncategorized',
        )
        uncategorized.refresh_from_db()
        self.assertEqual(uncategorized.category, self.dairy)

    def test_save_mapping_pins_moved_names(self) -> None:
        """--save-mapping creates a pin for every moved name."""
        Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка 900г',
            category=self.dairy,
        )
        Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка 900 г',
            category=self.default_category,
        )

        self._run('--apply', '--save-mapping')

        mapping = ProductNameCategoryMapping.objects.get(
            user=self.user,
            normalized_product_name='кефир здравушка 900 г',
        )
        self.assertEqual(mapping.category, self.dairy)

    def test_apply_without_save_mapping_creates_no_pin(self) -> None:
        """A plain --apply run does not cement the automatic choice."""
        Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка 900г',
            category=self.dairy,
        )
        Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка 900 г',
            category=self.default_category,
        )

        self._run('--apply')

        self.assertFalse(
            ProductNameCategoryMapping.objects.filter(
                user=self.user,
                normalized_product_name='кефир здравушка 900 г',
            ).exists(),
        )

    @override_settings(RECEIPT_CATEGORY_MODEL_BASE_URL='https://model.test')
    def test_logs_external_model_stage_and_counts_it(self) -> None:
        """The external-model stage shows up per product and in the summary."""
        product = Product.objects.create(
            user=self.user,
            product_name='Корм для аквариумных рыб',
            category=self.default_category,
        )
        handler = _chat_handler(
            httpx.Response(200, json=_external_decision(self.dairy.name)),
        )

        with _patched_http(handler):
            output = self._run('--apply')

        self.assertIn('[external_model]', output)
        self.assertIn('«Корм для аквариумных рыб»', output)
        self.assertIn(
            'по стадиям: name_match=0, writing_match=0, '
            'semantic_match=0, external_model=1',
            output,
        )
        self.assertIn(f'«{self.dairy.name}»=1', output)
        product.refresh_from_db()
        self.assertEqual(product.category, self.dairy)
        self.assertEqual(
            product.category_source,
            ProductCategorySource.EXTERNAL_MODEL,
        )

    @override_settings(RECEIPT_CATEGORY_MODEL_BASE_URL='https://model.test')
    def test_external_provider_error_is_reported_without_stopping(self) -> None:
        """A failing provider counts as an error and leaves the row alone."""
        failed_product = Product.objects.create(
            user=self.user,
            product_name='Корм для аквариумных рыб',
            category=self.default_category,
        )
        moved_product = Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=self.default_category,
        )
        self._pin('Кефир Здравушка', self.dairy)
        handler = _chat_handler(
            httpx.Response(500, json={'error': 'provider exploded'}),
        )

        with _patched_http(handler):
            output = self._run('--apply')

        self.assertIn('[external_model]', output)
        self.assertIn('ОШИБКА', output)
        self.assertIn('Ошибок: 1', output)
        self.assertIn('Перенесено товаров: 1', output)
        failed_product.refresh_from_db()
        moved_product.refresh_from_db()
        self.assertEqual(failed_product.category, self.default_category)
        self.assertEqual(moved_product.category, self.dairy)

    def test_summary_counts_rows_left_in_place(self) -> None:
        """Names the chain cannot classify are counted as unchanged."""
        Product.objects.create(
            user=self.user,
            product_name='Что-то непонятное',
            category=self.default_category,
        )

        output = self._run()

        self.assertIn('[none]', output)
        self.assertIn('Осталось без переноса: 1', output)
        self.assertIn('Перенесено товаров: 0', output)
        self.assertIn('по категориям: —', output)

    def test_dry_run_and_apply_are_mutually_exclusive(self) -> None:
        """Asking for both modes is a usage error."""
        with self.assertRaises(CommandError):
            self._run('--dry-run', '--apply')

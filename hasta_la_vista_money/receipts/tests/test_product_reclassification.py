"""Tests for re-running the categorization chain on unclassified rows."""

from __future__ import annotations

import json
from typing import Any, ClassVar, Final
from unittest.mock import patch

import httpx
from django.test import TestCase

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
    ProductNameCategoryMappingRepository,
    ProductRepository,
)
from hasta_la_vista_money.receipts.services.category_classifier import (
    ReceiptItemCategoryService,
)
from hasta_la_vista_money.receipts.services.external_category import (
    ExternalProductCategoryService,
)
from hasta_la_vista_money.receipts.services.product_reclassification import (
    ProductReclassificationService,
)
from hasta_la_vista_money.users.models import User

from .test_category_classifier import _FakeEmbeddingProvider, _vector
from .test_external_category import RecordingTransport


class FailingTransport:
    """Transport double that fails every request."""

    def __init__(self, error: Exception) -> None:
        """Store the error to raise on every completion."""
        self.error = error

    def complete(self, **kwargs: Any) -> dict[str, Any]:
        """Raise the configured transport error."""
        raise self.error


_FAILING_WRITE_ORDINAL: Final = 2


def _decision_response(action: str, category: str) -> dict[str, Any]:
    """Build a structured external-model response for one decision."""
    return {
        'choices': [
            {
                'message': {
                    'content': json.dumps(
                        {'action': action, 'category': category},
                    ),
                },
            },
        ],
    }


class ProductReclassificationServiceTests(TestCase):
    """Full pinned/writing/semantic/external chain over saved rows."""

    user: ClassVar[User]
    category_repository: ClassVar[ProductCategoryRepository]
    mapping_repository: ClassVar[ProductNameCategoryMappingRepository]
    product_repository: ClassVar[ProductRepository]
    default_category: ClassVar[ProductCategory]
    dairy: ClassVar[ProductCategory]

    @classmethod
    def setUpTestData(cls) -> None:
        """Create one owner with the seeded category directory."""
        cls.user = User.objects.create_user(
            username='reclassify-user',
            password='pass',  # nosec B106: test-only password
            email='reclassify@example.com',
        )
        cls.category_repository = ProductCategoryRepository()
        cls.mapping_repository = ProductNameCategoryMappingRepository()
        cls.product_repository = ProductRepository()
        cls.default_category = cls._category(
            constants.DEFAULT_PRODUCT_CATEGORY,
        )
        cls.dairy = cls._category('Молочные продукты и яйца')

    @classmethod
    def _category(cls, name: str) -> ProductCategory:
        """Return a seeded category of the test owner."""
        category = cls.category_repository.get_by_name(
            user=cls.user,
            name=name,
        )
        if category is None:
            return cls.category_repository.get_or_create_category(
                user=cls.user,
                name=name,
            )
        return category

    def _service(
        self,
        *,
        transport: Any = None,
        embedding_provider: Any = None,
    ) -> ProductReclassificationService:
        """Build the service with deterministic stage doubles."""
        return ProductReclassificationService(
            category_classifier=ReceiptItemCategoryService(
                embedding_provider=(
                    embedding_provider
                    or _FakeEmbeddingProvider(unavailable=True)
                ),
            ),
            external_category_service=ExternalProductCategoryService(
                transport=transport,
                product_category_repository=self.category_repository,
            ),
            product_repository=self.product_repository,
            mapping_repository=self.mapping_repository,
        )

    def _default_source(self) -> tuple[str, ...]:
        """Return the default source category selection."""
        return (constants.DEFAULT_PRODUCT_CATEGORY,)

    def _pin(self, product_name: str, category: ProductCategory) -> None:
        """Pin a normalized product name to a category for the owner."""
        ProductNameCategoryMapping.objects.create(
            user=self.user,
            normalized_product_name=normalize_product_name(product_name),
            category=category,
        )

    def test_pinned_mapping_stage_moves_product_name(self) -> None:
        """A pinned mapping wins and is reported as the fired stage."""
        product = Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=self.default_category,
        )
        self._pin('Кефир Здравушка', self.dairy)

        report = self._service().reclassify(
            source_category_names=self._default_source(),
        )

        self.assertEqual(len(report.decisions), 1)
        decision = report.decisions[0]
        self.assertEqual(decision.stage, ProductCategorySource.NAME_MATCH)
        self.assertEqual(decision.target_name, self.dairy.name)
        self.assertTrue(decision.moved)
        self.assertEqual(report.processed_rows, 1)
        self.assertEqual(report.moved_rows, 1)
        self.assertEqual(report.stayed_rows, 0)
        self.assertEqual(report.error_rows, 0)
        self.assertEqual(
            report.moved_rows_by_stage()['name_match'],
            1,
        )
        product.refresh_from_db()
        self.assertEqual(product.category, self.default_category)

    def test_apply_writes_category_and_source(self) -> None:
        """Applying the plan overwrites the row category and its source."""
        product = Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=self.default_category,
        )
        self._pin('Кефир Здравушка', self.dairy)

        report = self._service().reclassify(
            source_category_names=self._default_source(),
            apply=True,
        )

        self.assertFalse(report.dry_run)
        product.refresh_from_db()
        self.assertEqual(product.category, self.dairy)
        self.assertEqual(
            product.category_source,
            ProductCategorySource.NAME_MATCH,
        )

    def test_writing_match_stage_reuses_similar_categorized_name(self) -> None:
        """A similar already-categorized name classifies the row."""
        Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка 900г',
            category=self.dairy,
        )
        product = Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка 900 г',
            category=self.default_category,
        )

        report = self._service().reclassify(
            source_category_names=self._default_source(),
            apply=True,
        )

        decision = report.decisions[0]
        self.assertEqual(decision.stage, ProductCategorySource.WRITING_MATCH)
        self.assertEqual(decision.target_name, self.dairy.name)
        product.refresh_from_db()
        self.assertEqual(product.category, self.dairy)
        self.assertEqual(
            product.category_source,
            ProductCategorySource.WRITING_MATCH,
        )

    def test_semantic_match_stage_uses_embedding_distance(self) -> None:
        """Names written differently still resolve through embeddings."""
        Product.objects.create(
            user=self.user,
            product_name='Пакет молока',
            category=self.dairy,
        )
        product = Product.objects.create(
            user=self.user,
            product_name='Kefir pack',
            category=self.default_category,
        )
        provider = _FakeEmbeddingProvider(
            {
                'Пакет молока': _vector(0),
                'Kefir pack': _vector(0),
            },
        )

        report = self._service(embedding_provider=provider).reclassify(
            source_category_names=self._default_source(),
            apply=True,
        )

        decision = report.decisions[0]
        self.assertEqual(decision.stage, ProductCategorySource.SEMANTIC_MATCH)
        self.assertEqual(decision.target_name, self.dairy.name)
        product.refresh_from_db()
        self.assertEqual(product.category, self.dairy)
        self.assertEqual(
            product.category_source,
            ProductCategorySource.SEMANTIC_MATCH,
        )

    def test_default_category_match_falls_through_to_external_model(
        self,
    ) -> None:
        """A match onto the default bucket is not a classification."""
        Product.objects.create(
            user=self.user,
            product_name='Мыло жидкое',
            category=self.default_category,
        )
        Product.objects.create(
            user=self.user,
            product_name='Мыло жидкое 500мл',
            category=self.default_category,
        )
        transport = RecordingTransport(
            _decision_response('existing', self.dairy.name),
        )

        report = self._service(transport=transport).reclassify(
            source_category_names=self._default_source(),
            apply=True,
        )

        self.assertEqual(len(report.decisions), 2)
        for decision in report.decisions:
            self.assertEqual(
                decision.stage,
                ProductCategorySource.EXTERNAL_MODEL,
            )
            self.assertEqual(decision.target_name, self.dairy.name)
        self.assertEqual(
            report.moved_rows_by_stage()['external_model'],
            2,
        )
        self.assertEqual(
            report.moved_rows_by_category()[self.dairy.name],
            2,
        )
        self.assertFalse(
            Product.objects.filter(
                user=self.user,
                category=self.default_category,
            ).exists(),
        )

    def test_external_model_reports_new_category_before_it_exists(
        self,
    ) -> None:
        """A preview reports the planned name without creating it."""
        Product.objects.create(
            user=self.user,
            product_name='Корм для аквариумных рыб',
            category=self.default_category,
        )
        transport = RecordingTransport(
            _decision_response('new', 'Товары для аквариума'),
        )

        report = self._service(transport=transport).reclassify(
            source_category_names=self._default_source(),
        )

        decision = report.decisions[0]
        self.assertEqual(decision.stage, ProductCategorySource.EXTERNAL_MODEL)
        self.assertEqual(decision.target_name, 'Товары для аквариума')
        if decision.category is not None:
            self.fail('Preview created a category')
        self.assertEqual(
            ProductCategory.objects.filter(
                user=self.user,
                name='Товары для аквариума',
            ).count(),
            0,
        )

        applied = self._service(transport=transport).reclassify(
            source_category_names=self._default_source(),
            apply=True,
        )

        self.assertEqual(
            applied.decisions[0].target_name,
            'Товары для аквариума',
        )
        product = Product.objects.get(user=self.user)
        if product.category is None:
            self.fail('Applied decision did not assign a category')
        self.assertEqual(product.category.name, 'Товары для аквариума')
        self.assertEqual(
            product.category_source,
            ProductCategorySource.EXTERNAL_MODEL,
        )

    def test_external_provider_error_is_recorded_per_name(self) -> None:
        """A failing provider is reported and does not stop the run."""
        Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=self.default_category,
        )
        Product.objects.create(
            user=self.user,
            product_name='Корм для аквариумных рыб',
            category=self.default_category,
        )
        self._pin('Кефир Здравушка', self.dairy)
        transport = FailingTransport(httpx.ConnectError('provider down'))

        report = self._service(transport=transport).reclassify(
            source_category_names=self._default_source(),
            apply=True,
        )

        failed = [d for d in report.decisions if d.failed]
        self.assertEqual(len(failed), 1)
        self.assertIn('provider down', failed[0].error)
        self.assertEqual(report.error_rows, 1)
        self.assertEqual(report.moved_rows, 1)
        self.assertEqual(
            report.moved_rows_by_stage()['external_model'],
            0,
        )
        self.assertEqual(
            Product.objects.get(
                user=self.user,
                product_name='Корм для аквариумных рыб',
            ).category,
            self.default_category,
        )

    def test_invalid_external_response_is_recorded_as_error(self) -> None:
        """A malformed provider reply never leaks into the plan."""
        Product.objects.create(
            user=self.user,
            product_name='Корм для аквариумных рыб',
            category=self.default_category,
        )
        transport = RecordingTransport(ValueError('non-object response'))

        report = self._service(transport=transport).reclassify(
            source_category_names=self._default_source(),
        )

        self.assertTrue(report.decisions[0].failed)
        self.assertEqual(report.error_rows, 1)
        self.assertEqual(report.stayed_rows, 0)

    def test_save_mapping_pins_the_moved_name(self) -> None:
        """Saving a mapping pins the name to the chosen category."""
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

        self._service().reclassify(
            source_category_names=self._default_source(),
            apply=True,
            save_mapping=True,
        )

        mapping = ProductNameCategoryMapping.objects.get(
            user=self.user,
            normalized_product_name='кефир здравушка 900 г',
        )
        self.assertEqual(mapping.category, self.dairy)

    def test_save_mapping_keeps_existing_pins(self) -> None:
        """An existing pin keeps its category instead of being replaced."""
        Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=self.default_category,
        )
        self._pin('Кефир Здравушка', self.dairy)
        drinks = self._category('Напитки')

        self._service().reclassify(
            source_category_names=self._default_source(),
            apply=True,
            save_mapping=True,
        )

        mapping = ProductNameCategoryMapping.objects.get(
            user=self.user,
            normalized_product_name='кефир здравушка',
        )
        self.assertEqual(mapping.category, self.dairy)
        self.assertNotEqual(mapping.category, drinks)

    def test_rows_outside_the_source_selection_are_untouched(self) -> None:
        """Categorized rows outside the source selection are not processed."""
        Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка 900г',
            category=self.dairy,
            category_source=ProductCategorySource.WRITING_MATCH,
        )
        Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка 900 г',
            category=self.default_category,
        )

        report = self._service().reclassify(
            source_category_names=self._default_source(),
            apply=True,
        )

        self.assertEqual(report.processed_rows, 1)
        untouched = Product.objects.get(
            user=self.user,
            product_name='Кефир Здравушка 900г',
        )
        self.assertEqual(untouched.category, self.dairy)
        self.assertEqual(
            untouched.category_source,
            ProductCategorySource.WRITING_MATCH,
        )

    def test_manual_rows_are_never_reclassified(self) -> None:
        """A category a human set stays where the human put it."""
        Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=self.default_category,
            category_source=ProductCategorySource.MANUAL,
        )
        self._pin('Кефир Здравушка', self.dairy)

        report = self._service().reclassify(
            source_category_names=self._default_source(),
            apply=True,
        )

        self.assertEqual(report.processed_rows, 0)
        product = Product.objects.get(user=self.user)
        self.assertEqual(product.category, self.default_category)
        self.assertEqual(
            product.category_source,
            ProductCategorySource.MANUAL,
        )

    def test_category_selection_matches_normalized_name(self) -> None:
        """An explicit source category is matched case-insensitively."""
        snacks = self._category('Снеки')
        self._pin('Чипсы', self.dairy)
        Product.objects.create(
            user=self.user,
            product_name='Чипсы',
            category=snacks,
        )
        Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=self.default_category,
        )
        self._pin('Кефир Здравушка', self.dairy)

        report = self._service().reclassify(
            source_category_names=('снеки',),
            include_uncategorized=False,
            apply=True,
        )

        self.assertEqual(report.processed_rows, 1)
        self.assertEqual(report.decisions[0].product_name, 'Чипсы')
        self.assertEqual(
            Product.objects.get(
                user=self.user,
                product_name='Кефир Здравушка',
            ).category,
            self.default_category,
        )

    def test_uncategorized_rows_follow_the_include_flag(self) -> None:
        """Uncategorized rows join the selection only when requested."""
        Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=None,
        )
        self._pin('Кефир Здравушка', self.dairy)

        without = self._service().reclassify(
            source_category_names=self._default_source(),
            include_uncategorized=False,
        )
        with_uncategorized = self._service().reclassify(
            source_category_names=self._default_source(),
            include_uncategorized=True,
        )

        self.assertEqual(without.processed_rows, 0)
        self.assertEqual(with_uncategorized.processed_rows, 1)
        self.assertEqual(
            with_uncategorized.decisions[0].stage,
            ProductCategorySource.NAME_MATCH,
        )

    def test_empty_product_name_stays_unclassified(self) -> None:
        """A blank name has nothing to classify."""
        Product.objects.create(
            user=self.user,
            product_name='',
            category=self.default_category,
        )

        report = self._service().reclassify(
            source_category_names=self._default_source(),
        )

        decision = report.decisions[0]
        self.assertIsNone(decision.stage)
        self.assertEqual(decision.stage_label, 'none')
        self.assertFalse(decision.moved)
        self.assertEqual(report.stayed_rows, 1)

    def test_several_rows_with_one_name_move_together(self) -> None:
        """Rows sharing a normalized name are decided once and all move."""
        for product_name in (
            'Кефир Здравушка',
            'кефир здравушка',
            'КЕФИР  ЗДРАВУШКА',
        ):
            Product.objects.create(
                user=self.user,
                product_name=product_name,
                category=self.default_category,
            )
        self._pin('Кефир Здравушка', self.dairy)

        report = self._service().reclassify(
            source_category_names=self._default_source(),
            apply=True,
        )

        self.assertEqual(len(report.decisions), 1)
        self.assertEqual(report.processed_rows, 3)
        self.assertEqual(report.moved_rows, 3)
        self.assertEqual(
            Product.objects.filter(
                user=self.user,
                category=self.dairy,
            ).count(),
            3,
        )

    def test_route_back_to_the_source_category_is_not_a_move(self) -> None:
        """A row that matches its own source category stays untouched."""
        snacks = self._category('Снеки')
        product = Product.objects.create(
            user=self.user,
            product_name='Чипсы Лейс',
            category=snacks,
        )
        transport = RecordingTransport(
            _decision_response('existing', snacks.name),
        )

        report = self._service(transport=transport).reclassify(
            source_category_names=('Снеки',),
            include_uncategorized=False,
            apply=True,
            save_mapping=True,
        )

        decision = report.decisions[0]
        self.assertEqual(decision.stage, ProductCategorySource.EXTERNAL_MODEL)
        self.assertEqual(decision.target_name, snacks.name)
        self.assertFalse(decision.moved)
        self.assertEqual(report.moved_rows, 0)
        self.assertEqual(report.stayed_rows, 1)
        product.refresh_from_db()
        self.assertEqual(product.category, snacks)
        self.assertEqual(
            product.category_source,
            ProductCategorySource.WRITING_MATCH,
        )
        self.assertFalse(
            ProductNameCategoryMapping.objects.filter(user=self.user).exists(),
        )

    def test_unclassified_names_do_not_shadow_a_real_writing_match(
        self,
    ) -> None:
        """A closer name still in the default bucket hides nothing."""
        household = self._category('Бытовая химия')
        Product.objects.create(
            user=self.user,
            product_name='Детское мыло туалетное',
            category=household,
        )
        Product.objects.create(
            user=self.user,
            product_name='Мыло детско',
            category=self.default_category,
        )
        product = Product.objects.create(
            user=self.user,
            product_name='Мыло детское',
            category=self.default_category,
        )

        report = self._service().reclassify(
            source_category_names=self._default_source(),
            apply=True,
        )

        decision = next(
            item
            for item in report.decisions
            if item.product_name == 'Мыло детское'
        )
        self.assertEqual(decision.stage, ProductCategorySource.WRITING_MATCH)
        self.assertEqual(decision.target_name, household.name)
        product.refresh_from_db()
        self.assertEqual(product.category, household)

    def test_apply_creates_external_category_inside_the_transaction(
        self,
    ) -> None:
        """A category invented on apply is rolled back with the rows."""
        pinned_product = Product.objects.create(
            user=self.user,
            product_name='Кефир Здравушка',
            category=self.default_category,
        )
        self._pin('Кефир Здравушка', self.dairy)
        external_product = Product.objects.create(
            user=self.user,
            product_name='Корм для аквариумных рыб',
            category=self.default_category,
        )
        transport = RecordingTransport(
            _decision_response('new', 'Товары для аквариума'),
        )
        assign_category = ProductRepository.assign_category
        written_ids: list[int] = []

        def failing_assign(
            repository: ProductRepository,
            **kwargs: Any,
        ) -> int:
            written_ids.append(kwargs['product_ids'][0])
            if len(written_ids) == _FAILING_WRITE_ORDINAL:
                raise RuntimeError('write failed')
            return assign_category(repository, **kwargs)

        with (
            patch.object(
                ProductRepository,
                'assign_category',
                failing_assign,
            ),
            self.assertRaises(RuntimeError),
        ):
            self._service(transport=transport).reclassify(
                source_category_names=self._default_source(),
                apply=True,
            )

        self.assertEqual(
            written_ids,
            [pinned_product.pk, external_product.pk],
        )
        self.assertFalse(
            ProductCategory.objects.filter(
                user=self.user,
                name='Товары для аквариума',
            ).exists(),
        )
        pinned_product.refresh_from_db()
        external_product.refresh_from_db()
        self.assertEqual(pinned_product.category, self.default_category)
        self.assertEqual(external_product.category, self.default_category)

    def test_save_mapping_never_replaces_an_existing_pin(self) -> None:
        """Pinning a name that is pinned already keeps the first category."""
        drinks = self._category('Напитки')
        self._pin('Кефир Здравушка', drinks)

        created = self.mapping_repository.create_if_absent(
            user=self.user,
            normalized_product_name='кефир здравушка',
            category=self.dairy,
        )

        self.assertFalse(created)
        mapping = ProductNameCategoryMapping.objects.get(
            user=self.user,
            normalized_product_name='кефир здравушка',
        )
        self.assertEqual(mapping.category, drinks)

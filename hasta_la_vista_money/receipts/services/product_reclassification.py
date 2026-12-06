"""Re-run the product categorization chain over unclassified rows.

Product rows pile up in the default category, or with no category at all,
while a later stage of the chain could now classify them: a name someone
pinned, a category created afterwards, a working embedding service, or the
optional external model. This module runs the whole chain again -- pinned
name mapping, then writing match, then semantic match, then the external
model -- and reports which stage decided each product name.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import httpx
import structlog
from django.db import transaction

from hasta_la_vista_money import constants
from hasta_la_vista_money.receipts.models import ProductCategorySource
from hasta_la_vista_money.receipts.product_category_constants import (
    normalize_product_category_name,
    normalize_product_name,
)
from hasta_la_vista_money.receipts.services.external_category import (
    ExternalCategoryResponseError,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from hasta_la_vista_money.receipts.models import Product, ProductCategory
    from hasta_la_vista_money.receipts.protocols.services import (
        ExternalProductCategoryServiceProtocol,
    )
    from hasta_la_vista_money.receipts.repositories.product_name_category_mapping_repository import (  # noqa: E501
        ProductNameCategoryMappingRepository,
    )
    from hasta_la_vista_money.receipts.repositories.product_repository import (
        ProductRepository,
    )
    from hasta_la_vista_money.receipts.services.category_classifier import (
        ReceiptItemCategoryService,
    )
    from hasta_la_vista_money.receipts.services.external_category import (
        ExternalCategoryDecision,
    )
    from hasta_la_vista_money.users.models import User

logger = structlog.get_logger(__name__)

_CHAIN_STAGES: Final[tuple[ProductCategorySource, ...]] = (
    ProductCategorySource.NAME_MATCH,
    ProductCategorySource.WRITING_MATCH,
    ProductCategorySource.SEMANTIC_MATCH,
    ProductCategorySource.EXTERNAL_MODEL,
)
_EXTERNAL_FAILURES: Final = (
    ExternalCategoryResponseError,
    httpx.HTTPError,
)
_DEFAULT_CATEGORY_KEY: Final = normalize_product_category_name(
    constants.DEFAULT_PRODUCT_CATEGORY,
)


def _is_default_category(category: ProductCategory) -> bool:
    """Return whether a category name denotes the default bucket."""
    return normalize_product_category_name(category.name) == (
        _DEFAULT_CATEGORY_KEY
    )


@dataclass(frozen=True)
class ReclassificationDecision:
    """Category the chain chose for one product name of one owner."""

    user: User
    product_name: str
    normalized_name: str
    source_category_names: tuple[str, ...]
    stage: ProductCategorySource | None
    category: ProductCategory | None
    planned_category_name: str
    product_ids: tuple[int, ...]
    external_decision: ExternalCategoryDecision | None = None
    error: str = ''

    @property
    def stage_label(self) -> str:
        """Return the fired stage as a stable lowercase label."""
        return self.stage.value if self.stage is not None else 'none'

    @property
    def target_name(self) -> str:
        """Return the category name the rows would move to."""
        if self.category is not None:
            return self.category.name
        return self.planned_category_name

    @property
    def moved(self) -> bool:
        """Return whether the decision changes the category of any row.

        A decision that lands on the default bucket classifies nothing, and
        one that lands on the category the rows already sit in (for example
        a row selected with ``--category`` that matches its own category)
        leaves them as they are.
        """
        target = normalize_product_category_name(self.target_name)
        if not target or target == _DEFAULT_CATEGORY_KEY:
            return False
        if not self.source_category_names:
            return True
        return any(source != target for source in self.source_category_names)

    @property
    def failed(self) -> bool:
        """Return whether a categorization stage raised an error."""
        return bool(self.error)


@dataclass(frozen=True)
class ReclassificationReport:
    """Outcome of one reclassification run."""

    dry_run: bool
    decisions: tuple[ReclassificationDecision, ...]

    @property
    def processed_rows(self) -> int:
        """Return how many product rows were examined."""
        return sum(len(decision.product_ids) for decision in self.decisions)

    @property
    def moved_rows(self) -> int:
        """Return how many product rows changed category."""
        return sum(
            len(decision.product_ids)
            for decision in self.decisions
            if decision.moved and not decision.failed
        )

    @property
    def stayed_rows(self) -> int:
        """Return how many product rows kept their category."""
        return sum(
            len(decision.product_ids)
            for decision in self.decisions
            if not decision.moved and not decision.failed
        )

    @property
    def error_rows(self) -> int:
        """Return how many product rows hit a categorization error."""
        return sum(
            len(decision.product_ids)
            for decision in self.decisions
            if decision.failed
        )

    def moved_rows_by_stage(self) -> dict[str, int]:
        """Return moved row counts per chain stage, in chain order."""
        counts = {stage.value: 0 for stage in _CHAIN_STAGES}
        for decision in self.decisions:
            if decision.failed or not decision.moved:
                continue
            if decision.stage is None:
                continue
            counts[decision.stage.value] += len(decision.product_ids)
        return counts

    def moved_rows_by_category(self) -> dict[str, int]:
        """Return moved row counts per target category, largest first."""
        counts: dict[str, int] = {}
        for decision in self.decisions:
            if decision.failed or not decision.moved:
                continue
            counts[decision.target_name] = counts.get(
                decision.target_name,
                0,
            ) + len(decision.product_ids)
        return dict(
            sorted(counts.items(), key=lambda item: (-item[1], item[0])),
        )


class ProductReclassificationService:
    """Re-run the categorization chain over selected product rows."""

    def __init__(
        self,
        *,
        category_classifier: ReceiptItemCategoryService,
        external_category_service: ExternalProductCategoryServiceProtocol,
        product_repository: ProductRepository,
        mapping_repository: ProductNameCategoryMappingRepository,
    ) -> None:
        """Initialize the service.

        Args:
            category_classifier: Source of the pinned, writing and semantic
                matching stages.
            external_category_service: Optional external-model fallback.
            product_repository: Repository for product data access.
            mapping_repository: Repository for pinned name mappings.
        """
        self._category_classifier = category_classifier
        self._external_category_service = external_category_service
        self._product_repository = product_repository
        self._mapping_repository = mapping_repository

    def reclassify(
        self,
        *,
        users: Iterable[User] | None = None,
        source_category_names: Sequence[str] = (),
        include_uncategorized: bool = True,
        apply: bool = False,
        save_mapping: bool = False,
    ) -> ReclassificationReport:
        """Run the chain over the selected rows and report the outcome.

        Rows sharing an owner and a normalized name are decided once and
        move together. With ``apply`` the decisions are written in a single
        transaction; without it nothing but the embedding cache is touched.
        A decision that would keep the rows in the category they came from
        is reported but never written.

        Args:
            users: Restrict the run to these owners. Defaults to all owners.
            source_category_names: Categories the source rows are selected
                from.
            include_uncategorized: Also select rows without a category.
            apply: Write the decisions to the database.
            save_mapping: Pin every moved name to its new category. Existing
                pins are never replaced.

        Returns:
            The decisions taken and the aggregate counts over them.
        """
        candidates = list(
            self._product_repository.list_reclassification_candidates(
                users=users,
                category_names=source_category_names,
                include_uncategorized=include_uncategorized,
            ),
        )
        excluded_product_ids = tuple(product.pk for product in candidates)
        decisions = tuple(
            self._decide_group(
                products=products,
                excluded_product_ids=excluded_product_ids,
            )
            for products in self._group_by_name(candidates)
        )
        for decision in decisions:
            decision_category = decision.target_name
            log = logger.warning if decision.failed else logger.info
            log(
                'receipt_product_reclassification',
                user_id=decision.user.pk,
                product_name=decision.product_name,
                stage=decision.stage_label,
                category=decision_category,
                products=len(decision.product_ids),
                dry_run=not apply,
                error=decision.error,
            )
        if apply:
            self._apply(decisions, save_mapping=save_mapping)
        return ReclassificationReport(dry_run=not apply, decisions=decisions)

    @staticmethod
    def _group_by_name(
        candidates: Iterable[Product],
    ) -> list[list[Product]]:
        """Group candidate rows by owner and normalized product name."""
        groups: dict[tuple[int, str], list[Product]] = {}
        for product in candidates:
            key = (
                product.user.pk,
                normalize_product_name(product.product_name),
            )
            groups.setdefault(key, []).append(product)
        return list(groups.values())

    def _decide_group(
        self,
        *,
        products: list[Product],
        excluded_product_ids: tuple[int, ...],
    ) -> ReclassificationDecision:
        """Run the chain once for one group of same-name rows.

        The rows selected for reclassification carry no category of their
        own, so they are kept out of the writing and semantic candidate
        search: a nearby unclassified name would otherwise win the closest
        match and hide a genuine one.
        """
        product = products[0]
        product_ids = tuple(item.pk for item in products)
        source_category_names = tuple(
            sorted(
                {
                    normalize_product_category_name(item.category.name)
                    for item in products
                    if item.category is not None
                },
            ),
        )
        normalized_name = normalize_product_name(product.product_name)
        if not normalized_name:
            return self._decision(
                product=product,
                normalized_name=normalized_name,
                source_category_names=source_category_names,
                product_ids=product_ids,
            )

        pinned_category = self._category_classifier.pinned_category(
            product.user,
            normalized_name,
        )
        if pinned_category is not None:
            return self._decision(
                product=product,
                normalized_name=normalized_name,
                source_category_names=source_category_names,
                product_ids=product_ids,
                stage=ProductCategorySource.NAME_MATCH,
                category=pinned_category,
            )

        writing_category = self._category_classifier.writing_match_category(
            product.user,
            normalized_name,
            exclude_product_ids=excluded_product_ids,
        )
        if writing_category is not None and not _is_default_category(
            writing_category,
        ):
            return self._decision(
                product=product,
                normalized_name=normalized_name,
                source_category_names=source_category_names,
                product_ids=product_ids,
                stage=ProductCategorySource.WRITING_MATCH,
                category=writing_category,
            )

        semantic_category = self._category_classifier.semantic_match_category(
            product.user,
            product.product_name,
            exclude_product_ids=excluded_product_ids,
        )
        if semantic_category is not None and not _is_default_category(
            semantic_category,
        ):
            return self._decision(
                product=product,
                normalized_name=normalized_name,
                source_category_names=source_category_names,
                product_ids=product_ids,
                stage=ProductCategorySource.SEMANTIC_MATCH,
                category=semantic_category,
            )

        return self._external_decision(
            product=product,
            normalized_name=normalized_name,
            source_category_names=source_category_names,
            product_ids=product_ids,
        )

    def _external_decision(
        self,
        *,
        product: Product,
        normalized_name: str,
        source_category_names: tuple[str, ...],
        product_ids: tuple[int, ...],
    ) -> ReclassificationDecision:
        """Ask the optional external model to classify the product name."""
        try:
            external_decision = self._external_category_service.decide(
                user=product.user,
                product_name=product.product_name,
            )
            if external_decision is None:
                return self._decision(
                    product=product,
                    normalized_name=normalized_name,
                    source_category_names=source_category_names,
                    product_ids=product_ids,
                )
            category = self._external_category_service.resolve_category(
                user=product.user,
                decision=external_decision,
                create_missing=False,
            )
        except _EXTERNAL_FAILURES as error:
            return self._decision(
                product=product,
                normalized_name=normalized_name,
                source_category_names=source_category_names,
                product_ids=product_ids,
                stage=ProductCategorySource.EXTERNAL_MODEL,
                error=str(error),
            )
        return self._decision(
            product=product,
            normalized_name=normalized_name,
            source_category_names=source_category_names,
            product_ids=product_ids,
            stage=ProductCategorySource.EXTERNAL_MODEL,
            category=category,
            planned_category_name=external_decision.category_name,
            external_decision=external_decision,
        )

    @staticmethod
    def _decision(
        *,
        product: Product,
        normalized_name: str,
        source_category_names: tuple[str, ...],
        product_ids: tuple[int, ...],
        stage: ProductCategorySource | None = None,
        category: ProductCategory | None = None,
        planned_category_name: str = '',
        external_decision: ExternalCategoryDecision | None = None,
        error: str = '',
    ) -> ReclassificationDecision:
        """Build the decision for one group of same-name rows."""
        return ReclassificationDecision(
            user=product.user,
            product_name=product.product_name,
            normalized_name=normalized_name,
            source_category_names=source_category_names,
            stage=stage,
            category=category,
            planned_category_name=planned_category_name,
            product_ids=product_ids,
            external_decision=external_decision,
            error=error,
        )

    def _target_category(
        self,
        decision: ReclassificationDecision,
    ) -> ProductCategory | None:
        """Return the decision target, creating a missing external category."""
        if decision.category is not None:
            return decision.category
        if decision.external_decision is None:
            return None
        return self._external_category_service.resolve_category(
            user=decision.user,
            decision=decision.external_decision,
            create_missing=True,
        )

    @transaction.atomic
    def _apply(
        self,
        decisions: Iterable[ReclassificationDecision],
        *,
        save_mapping: bool,
    ) -> None:
        """Write the moved decisions and the mappings that pin them.

        A category the external model invented is created here, inside the
        transaction that moves the product rows, so a failed run leaves
        neither behind.
        """
        for decision in decisions:
            if decision.failed or not decision.moved or decision.stage is None:
                continue
            category = self._target_category(decision)
            if category is None:
                continue
            self._product_repository.assign_category(
                user=decision.user,
                product_ids=decision.product_ids,
                category=category,
                source=decision.stage,
            )
            if save_mapping:
                self._mapping_repository.create_if_absent(
                    user=decision.user,
                    normalized_product_name=decision.normalized_name,
                    category=category,
                )


__all__ = [
    'ProductReclassificationService',
    'ReclassificationDecision',
    'ReclassificationReport',
]

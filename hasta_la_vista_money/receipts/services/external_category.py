"""External fallback for receipt product categorization."""

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from django.conf import settings

from core.repositories.protocols import ProductCategoryRepositoryProtocol
from hasta_la_vista_money import constants
from hasta_la_vista_money.receipts.models import (
    Product,
    ProductCategory,
    ProductCategorySource,
)
from hasta_la_vista_money.receipts.product_category_constants import (
    normalize_product_category_name,
)
from hasta_la_vista_money.receipts.protocols.services import (
    ReceiptCategoryModelTransportProtocol,
)
from hasta_la_vista_money.users.models import User


class ExternalCategoryResponseError(ValueError):
    """Raised when an external category response is invalid."""


class ExternalCategoryAction(StrEnum):
    """Allowed structured-response actions."""

    EXISTING = 'existing'
    NEW = 'new'


@dataclass(frozen=True)
class ExternalCategoryDecision:
    """A validated category choice requested from the external model."""

    action: ExternalCategoryAction
    category_name: str


class ExternalProductCategoryService:
    """Apply the optional external-model fallback to one product row."""

    def __init__(
        self,
        *,
        transport: ReceiptCategoryModelTransportProtocol | None,
        product_category_repository: ProductCategoryRepositoryProtocol,
    ) -> None:
        """Initialize the fallback service.

        Args:
            transport: Optional structured completion transport.
            product_category_repository: Owner category directory gateway.
        """
        self._transport = transport
        self._product_category_repository = product_category_repository

    @property
    def enabled(self) -> bool:
        """Return whether an external model transport is configured."""
        return self._transport is not None

    def categorize_product(self, product: Product) -> bool:
        """Choose an existing category for a product left uncategorized."""
        decision = self.decide(
            user=product.user,
            product_name=product.product_name,
        )
        if decision is None:
            return False
        category = self.resolve_category(
            user=product.user,
            decision=decision,
            create_missing=True,
        )
        if category is None:
            raise ExternalCategoryResponseError(
                'External model decision could not be resolved',
            )
        product.category = category
        product.category_source = ProductCategorySource.EXTERNAL_MODEL
        product.save(update_fields=['category', 'category_source'])
        return True

    def decide(
        self,
        *,
        user: User,
        product_name: str,
    ) -> ExternalCategoryDecision | None:
        """Ask the external model to choose a category without applying it.

        Args:
            user: Owner whose category directory is offered to the model.
            product_name: Product name to categorize.

        Returns:
            The validated decision, or ``None`` when no transport is
            configured.
        """
        if self._transport is None:
            return None
        categories = list(
            self._product_category_repository.list_for_user(user),
        )
        return self._request_decision(
            product_name=product_name,
            category_names=[category.name for category in categories],
        )

    def resolve_category(
        self,
        *,
        user: User,
        decision: ExternalCategoryDecision,
        create_missing: bool,
    ) -> ProductCategory | None:
        """Resolve a validated decision against the owner directory.

        Args:
            user: Owner of the category directory.
            decision: Validated decision returned by :meth:`decide`.
            create_missing: Create the requested category when no similar
                one exists. When ``False`` an unknown new category is not
                created and ``None`` is returned instead.

        Returns:
            The target category, or ``None`` for a not-yet-created one.

        Raises:
            ExternalCategoryResponseError: If the decision names the default
                category or a category outside the owner directory.
        """
        if normalize_product_category_name(decision.category_name) == (
            normalize_product_category_name(
                constants.DEFAULT_PRODUCT_CATEGORY,
            )
        ):
            raise ExternalCategoryResponseError(
                'External model selected the default category',
            )
        if decision.action is ExternalCategoryAction.NEW:
            return self._resolve_new_category(
                user=user,
                category_name=decision.category_name,
                create_missing=create_missing,
            )
        category = self._product_category_repository.get_by_name(
            user=user,
            name=decision.category_name,
        )
        if category is None:
            raise ExternalCategoryResponseError(
                'External model selected a category outside the directory',
            )
        return category

    def _resolve_new_category(
        self,
        *,
        user: User,
        category_name: str,
        create_missing: bool,
    ) -> ProductCategory | None:
        """Reuse a similar category or create the requested one."""
        category = self._product_category_repository.find_similar_by_name(
            user=user,
            name=category_name,
            minimum_similarity=(
                settings.RECEIPT_CATEGORY_NEW_CATEGORY_SIMILARITY_THRESHOLD
            ),
        )
        if category is not None or not create_missing:
            return category
        return self._product_category_repository.get_or_create_category(
            user=user,
            name=category_name,
        )

    def _request_decision(
        self,
        *,
        product_name: str,
        category_names: list[str],
    ) -> ExternalCategoryDecision:
        """Request and validate one structured category decision."""
        if self._transport is None:
            raise RuntimeError('External category transport is disabled')
        try:
            response = self._transport.complete(
                messages=[
                    {
                        'role': 'system',
                        'content': (
                            'Выбери категорию товара из справочника владельца. '
                            'Не выбирай категорию «Прочее». Если подходящей '
                            'категории нет, предложи новую.'
                        ),
                    },
                    {
                        'role': 'user',
                        'content': json.dumps(
                            {
                                'product_name': product_name,
                                'categories': category_names,
                            },
                            ensure_ascii=False,
                        ),
                    },
                ],
                max_tokens=constants.RECEIPT_CATEGORY_MAX_RESPONSE_TOKENS,
                temperature=0,
                response_format=constants.RECEIPT_CATEGORY_RESPONSE_FORMAT,
            )
        except ValueError as error:
            raise ExternalCategoryResponseError(
                'External model returned a non-object response',
            ) from error
        return self._parse_response(response)

    @staticmethod
    def _parse_response(
        response: dict[str, Any],
    ) -> ExternalCategoryDecision:
        try:
            content = response['choices'][0]['message']['content']
            decision = json.loads(content)
            if not isinstance(decision, dict) or set(decision) != {
                'action',
                'category',
            }:
                raise ExternalCategoryResponseError(
                    'External category response does not match its schema',
                )
            action = decision['action']
            category = decision['category']
        except (IndexError, KeyError, TypeError, json.JSONDecodeError) as error:
            raise ExternalCategoryResponseError(
                'External model returned an invalid structured response',
            ) from error
        try:
            parsed_action = ExternalCategoryAction(action)
        except (TypeError, ValueError) as error:
            raise ExternalCategoryResponseError(
                'Unknown category action',
            ) from error
        if not isinstance(category, str) or not category.strip():
            raise ExternalCategoryResponseError('Category must be non-empty')
        if len(category) > constants.TWO_HUNDRED_FIFTY:
            raise ExternalCategoryResponseError('Category is too long')
        return ExternalCategoryDecision(
            action=parsed_action,
            category_name=category.strip(),
        )

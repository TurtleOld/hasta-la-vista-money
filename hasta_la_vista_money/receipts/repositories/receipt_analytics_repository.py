"""Database aggregations behind the receipt analytics screen.

Every method is a single database query: the screen aggregates with
``Sum``/``Count``/``Case`` instead of walking receipts in Python.
"""

from collections.abc import Iterable
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, cast

from django.db.models import (
    Case,
    Count,
    DecimalField,
    ExpressionWrapper,
    F,
    Min,
    QuerySet,
    Sum,
    Value,
    When,
)
from django.db.models.functions import TruncMonth
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.receipts.models import (
    Product,
    ProductCategory,
    Receipt,
    Seller,
)
from hasta_la_vista_money.users.models import User

_SPEND_OPERATION_TYPES = (
    constants.RECEIPT_OPERATION_PURCHASE,
    constants.RECEIPT_OPERATION_RETURN,
)


def _date_to_aware(value: date, *, end_of_day: bool = False) -> datetime:
    edge = time.max if end_of_day else time.min
    return timezone.make_aware(datetime.combine(value, edge))


class ReceiptAnalyticsRepository:
    """Read-only aggregations for the receipt analytics screen."""

    def receipts_in_period(
        self,
        *,
        users: Iterable[User],
        currency: str,
        start: date | None,
        end: date | None,
        account_id: int | None = None,
        seller_name: str | None = None,
        category_name: str | None = None,
        uncategorized: bool = False,
    ) -> QuerySet[Receipt]:
        """Return purchase and purchase-return receipts of one slice.

        Sales, winnings and their returns never reach the spend model, so
        they are excluded here for every downstream aggregation.
        """
        queryset = Receipt.objects.filter(
            user__in=users,
            operation_type__in=_SPEND_OPERATION_TYPES,
            account__currency=currency,
        )
        if start is not None:
            queryset = queryset.filter(
                receipt_date__gte=_date_to_aware(start),
            )
        if end is not None:
            queryset = queryset.filter(
                receipt_date__lte=_date_to_aware(end, end_of_day=True),
            )
        if account_id is not None:
            queryset = queryset.filter(account_id=account_id)
        if seller_name is not None:
            queryset = queryset.filter(seller__name_seller=seller_name)
        if uncategorized or category_name is not None:
            products = Product.objects.all()
            if uncategorized:
                products = products.filter(category__isnull=True)
            else:
                products = products.filter(
                    category__normalized_name=category_name,
                )
            queryset = queryset.filter(
                pk__in=products.values('receipt_products'),
            )
        return queryset

    def spend_by_category(
        self,
        receipts: QuerySet[Receipt],
        *,
        category_name: str | None = None,
        uncategorized: bool = False,
    ) -> list[dict[str, Any]]:
        """Net item spend per product category, richest first.

        Purchases add and purchase returns subtract, so a category whose
        returns outweigh its purchases keeps a non-positive total. Product
        categories are matched by normalized name, which keeps one row per
        category name across a family scope.
        """
        products = self._products_in_category(
            receipts,
            category_name=category_name,
            uncategorized=uncategorized,
        )
        return list(
            products.values('category__normalized_name')
            .annotate(
                category_pk=Min('category_id'),
                name=Min('category__name'),
                total=Sum(
                    ExpressionWrapper(
                        F('amount') * self._product_operation_sign(),
                        output_field=DecimalField(),
                    ),
                ),
                items_count=Count('id'),
                receipts_count=Count(
                    'receipt_products',
                    distinct=True,
                ),
            )
            .order_by('-total'),
        )

    def spend_by_category_month(
        self,
        receipts: QuerySet[Receipt],
        *,
        category_name: str | None = None,
        uncategorized: bool = False,
    ) -> list[dict[str, Any]]:
        """Net item spend per product category and month, oldest first.

        The month axis and the series split are assembled from these rows,
        so a monthly trend stays one query however many categories it
        covers.
        """
        products = self._products_in_category(
            receipts,
            category_name=category_name,
            uncategorized=uncategorized,
        )
        return list(
            products.annotate(
                month=TruncMonth('receipt_products__receipt_date'),
            )
            .values('month', 'category__normalized_name')
            .annotate(
                name=Min('category__name'),
                total=Sum(
                    ExpressionWrapper(
                        F('amount') * self._product_operation_sign(),
                        output_field=DecimalField(),
                    ),
                ),
            )
            .order_by('month'),
        )

    def spend_by_product(
        self,
        receipts: QuerySet[Receipt],
        *,
        category_name: str | None = None,
        uncategorized: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Net spend and quantity per product name, richest first."""
        products = self._products_in_category(
            receipts,
            category_name=category_name,
            uncategorized=uncategorized,
        )
        rows = (
            products.values('product_name')
            .annotate(
                total=Sum(
                    ExpressionWrapper(
                        F('amount') * self._product_operation_sign(),
                        output_field=DecimalField(),
                    ),
                ),
                quantity=Sum(
                    ExpressionWrapper(
                        F('quantity') * self._product_operation_sign(),
                        output_field=DecimalField(),
                    ),
                ),
                items_count=Count('id'),
            )
            .order_by('-total', 'product_name')
        )
        return list(rows if limit is None else rows[:limit])

    def spend_by_seller(
        self,
        receipts: QuerySet[Receipt],
        *,
        category_name: str | None = None,
        uncategorized: bool = False,
    ) -> list[dict[str, Any]]:
        """Net spend per seller of the category products, richest first.

        Grouped through the receipt seller, and narrowed to the category
        products so a shop total never grows to the whole receipt.
        """
        products = self._products_in_category(
            receipts,
            category_name=category_name,
            uncategorized=uncategorized,
        )
        return list(
            products.values('receipt_products__seller__name_seller')
            .annotate(
                total=Sum(
                    ExpressionWrapper(
                        F('amount') * self._product_operation_sign(),
                        output_field=DecimalField(),
                    ),
                ),
                receipts_count=Count(
                    'receipt_products',
                    distinct=True,
                ),
            )
            .order_by('-total'),
        )

    def frequent_products(
        self,
        receipts: QuerySet[Receipt],
        *,
        category_name: str | None = None,
        uncategorized: bool = False,
        limit: int,
    ) -> list[dict[str, Any]]:
        """Products ranked by the number of distinct receipts buying them."""
        products = self._products_in_category(
            receipts,
            category_name=category_name,
            uncategorized=uncategorized,
        )
        return list(
            products.values('product_name')
            .annotate(
                total=Sum(
                    ExpressionWrapper(
                        F('amount') * self._product_operation_sign(),
                        output_field=DecimalField(),
                    ),
                ),
                quantity=Sum(
                    ExpressionWrapper(
                        F('quantity') * self._product_operation_sign(),
                        output_field=DecimalField(),
                    ),
                ),
                receipts_count=Count(
                    'receipt_products',
                    distinct=True,
                ),
            )
            .order_by('-receipts_count', '-total', 'product_name')[:limit],
        )

    def product_purchases(
        self,
        receipts: QuerySet[Receipt],
        *,
        product_name: str,
        category_name: str | None = None,
        uncategorized: bool = False,
        offset: int,
        limit: int,
    ) -> list[dict[str, Any]]:
        """One page of the individual lines of a product, newest first.

        Ordered by a bare primary key as well, so a page never repeats or
        skips a line when two receipts share a timestamp.
        """
        rows = self._product_lines(
            receipts,
            product_name=product_name,
            category_name=category_name,
            uncategorized=uncategorized,
        ).values(
            'receipt_products__receipt_date',
            'receipt_products__seller__name_seller',
            'receipt_products__operation_type',
            'price',
            'quantity',
            'amount',
        )
        return cast(
            'list[dict[str, Any]]',
            list(
                rows.order_by(
                    '-receipt_products__receipt_date',
                    'pk',
                )[offset : offset + limit],
            ),
        )

    def product_purchases_count(
        self,
        receipts: QuerySet[Receipt],
        *,
        product_name: str,
        category_name: str | None = None,
        uncategorized: bool = False,
    ) -> int:
        """Number of individual lines of one product."""
        return self._product_lines(
            receipts,
            product_name=product_name,
            category_name=category_name,
            uncategorized=uncategorized,
        ).count()

    def _product_lines(
        self,
        receipts: QuerySet[Receipt],
        *,
        product_name: str,
        category_name: str | None,
        uncategorized: bool,
    ) -> QuerySet[Product]:
        """Lines of one product name, matched exactly as it is displayed."""
        return self._products_in_category(
            receipts,
            category_name=category_name,
            uncategorized=uncategorized,
        ).filter(product_name=product_name)

    def receipts_count_by_seller(
        self,
        receipts: QuerySet[Receipt],
    ) -> dict[str | None, int]:
        """Receipts per seller, counting receipts without product lines."""
        return {
            row['seller__name_seller']: int(row['receipts'])
            for row in receipts.values('seller__name_seller').annotate(
                receipts=Count('id'),
            )
        }

    @staticmethod
    def _products_in_category(
        receipts: QuerySet[Receipt],
        *,
        category_name: str | None,
        uncategorized: bool,
    ) -> QuerySet[Product]:
        """Product lines of the selected receipts and category.

        Categories are matched by normalized name, which keeps one category
        name together across a family scope.
        """
        products = Product.objects.filter(receipt_products__in=receipts)
        if uncategorized:
            return products.filter(category__isnull=True)
        if category_name is not None:
            return products.filter(category__normalized_name=category_name)
        return products

    def receipt_totals(
        self,
        receipts: QuerySet[Receipt],
    ) -> dict[str, Any]:
        """Receipt count and sign-aware receipt adjustment of one slice.

        The adjustment is never spread over product categories: it is a
        reference value explaining why item sums differ from receipt totals.
        """
        return receipts.aggregate(
            receipts_count=Count('id'),
            adjustment=Sum(
                ExpressionWrapper(
                    F('adjustment') * self._receipt_operation_sign(),
                    output_field=DecimalField(),
                ),
            ),
        )

    def accounts_for_users(
        self,
        users: Iterable[User],
        currency: str,
    ) -> QuerySet[Account]:
        """Accounts of the read scope in the analytics currency."""
        return Account.objects.filter(
            user__in=users,
            currency=currency,
        ).order_by('name_account')

    def sellers_for_users(
        self,
        users: Iterable[User],
    ) -> QuerySet[Seller]:
        """Distinct-by-name sellers of the read scope."""
        return Seller.objects.unique_by_name_for_users(users).order_by(
            'name_seller',
        )

    def product_categories_for_users(
        self,
        users: Iterable[User],
    ) -> QuerySet[ProductCategory]:
        """Product-category directory of the read scope."""
        return ProductCategory.objects.filter(user__in=users).order_by(
            'name',
            'pk',
        )

    def seller_name(
        self,
        users: Iterable[User],
        seller_id: int,
    ) -> str | None:
        """Return the seller name, or None when it is outside the scope."""
        return (
            Seller.objects.filter(pk=seller_id, user__in=users)
            .values_list('name_seller', flat=True)
            .first()
        )

    def category_normalized_name(
        self,
        users: Iterable[User],
        category_id: int,
    ) -> str | None:
        """Return the category key, or None when it is outside the scope."""
        return (
            ProductCategory.objects.filter(pk=category_id, user__in=users)
            .values_list('normalized_name', flat=True)
            .first()
        )

    def category_in_scope(
        self,
        users: Iterable[User],
        category_id: int,
    ) -> tuple[str, str] | None:
        """Return the category key and name, or None when it is foreign."""
        return (
            ProductCategory.objects.filter(pk=category_id, user__in=users)
            .values_list('normalized_name', 'name')
            .first()
        )

    @staticmethod
    def _product_operation_sign() -> Case:
        """Add purchases, subtract purchase returns, ignore the rest."""
        return Case(
            When(
                receipt_products__operation_type=(
                    constants.RECEIPT_OPERATION_PURCHASE
                ),
                then=Value(Decimal(1)),
            ),
            When(
                receipt_products__operation_type=(
                    constants.RECEIPT_OPERATION_RETURN
                ),
                then=Value(Decimal(-1)),
            ),
            default=Value(Decimal(0)),
            output_field=DecimalField(),
        )

    @staticmethod
    def _receipt_operation_sign() -> Case:
        """Add purchase adjustments, subtract return adjustments."""
        return Case(
            When(
                operation_type=constants.RECEIPT_OPERATION_RETURN,
                then=Value(Decimal(-1)),
            ),
            default=Value(Decimal(1)),
            output_field=DecimalField(),
        )

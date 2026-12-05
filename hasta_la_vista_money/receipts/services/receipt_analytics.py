"""Calculation model for the receipt analytics screen.

The screen answers "what do my receipts actually cost me": purchases add,
purchase returns subtract, sales and winnings stay out of spend, and the
receipt adjustment is reported next to the totals instead of being spread
over product categories.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from dateutil.relativedelta import relativedelta
from django.http import QueryDict
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _
from typing_extensions import TypedDict

from hasta_la_vista_money import constants
from hasta_la_vista_money.receipts.models import ProductCategory
from hasta_la_vista_money.receipts.repositories.receipt_analytics_repository import (  # noqa: E501
    ReceiptAnalyticsRepository,
)
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.groups import readable_users

UNCATEGORIZED_KEY = 'none'
UNCATEGORIZED_LABEL = _('Без категории')
NO_SELLER_LABEL = _('Без продавца')
OTHER_SERIES_LABEL = _('Остальные')
PERIOD_CURRENT_MONTH = 'current_month'
PERIOD_LAST_MONTH = 'last_month'
PERIOD_RANGE = 'range'
PERIOD_ALL = 'all'
DEFAULT_PERIOD = '6'
DEFAULT_GROUP_ID = 'my'
PERIOD_VALUES = (
    PERIOD_CURRENT_MONTH,
    PERIOD_LAST_MONTH,
    '3',
    DEFAULT_PERIOD,
    '12',
    PERIOD_RANGE,
    PERIOD_ALL,
)
_RANGE_DEFAULT_START = date(2000, 1, 1)
_MONEY_QUANT = Decimal('0.01')

PERIOD_CHOICES: list[dict[str, Any]] = [
    {'value': PERIOD_CURRENT_MONTH, 'label': _('Текущий месяц')},
    {'value': PERIOD_LAST_MONTH, 'label': _('Прошлый месяц')},
    {'value': '3', 'label': _('3 месяца')},
    {'value': DEFAULT_PERIOD, 'label': _('6 месяцев')},
    {'value': '12', 'label': _('12 месяцев')},
    {'value': PERIOD_RANGE, 'label': _('Диапазон')},
    {'value': PERIOD_ALL, 'label': _('Всё время')},
]


class ReceiptAnalyticsKpisDict(TypedDict):
    """Headline numbers of the selected slice."""

    net_spend: Decimal
    receipts_count: int
    average_receipt: Decimal
    adjustment: Decimal


class ReceiptAnalyticsCategoryRowDict(TypedDict):
    """One row of the product-category ranking."""

    category_id: int | None
    category_key: str | None
    name: str
    total: Decimal
    share_percent: float
    items_count: int
    receipts_count: int
    delta_amount: Decimal | None
    delta_percent: float | None


class ReceiptAnalyticsChartDict(TypedDict):
    """Share data for the donut: positive categories only."""

    labels: list[str]
    values: list[float]
    keys: list[str]


class ReceiptAnalyticsTrendSeriesDict(TypedDict):
    """One monthly line of the dynamics chart.

    ``aggregate`` marks the line that folds the categories outside the top
    list, so the chart can show it as context instead of a peer.
    """

    label: str
    values: list[float]
    aggregate: bool


class ReceiptAnalyticsTrendDict(TypedDict):
    """Monthly dynamics of the spend of one or several categories."""

    labels: list[str]
    series: list[ReceiptAnalyticsTrendSeriesDict]


class ReceiptAnalyticsProductRowDict(TypedDict):
    """One product line: of a category drill-down or of the top products."""

    product_name: str
    quantity: Decimal
    total: Decimal
    average_price: Decimal | None


class ReceiptAnalyticsSellerRowDict(TypedDict):
    """One shop: of a category drill-down or of the top shops."""

    seller_name: str
    receipts_count: int
    total: Decimal
    share_percent: float | None


class ReceiptAnalyticsFrequentProductDict(TypedDict):
    """One product of the frequency ranking."""

    product_name: str
    receipts_count: int
    quantity: Decimal
    total: Decimal


class ReceiptAnalyticsOverviewDict(TypedDict):
    """Everything the analytics screen renders."""

    kpis: ReceiptAnalyticsKpisDict
    categories: list[ReceiptAnalyticsCategoryRowDict]
    chart: ReceiptAnalyticsChartDict
    trend: ReceiptAnalyticsTrendDict
    top_sellers: list[ReceiptAnalyticsSellerRowDict]
    top_products: list[ReceiptAnalyticsProductRowDict]
    frequent_products: list[ReceiptAnalyticsFrequentProductDict]
    has_data: bool


class ReceiptAnalyticsPurchaseDict(TypedDict):
    """One individual purchase of a frequently bought product."""

    purchased_at: datetime
    seller_name: str
    price: Decimal
    quantity: Decimal
    total: Decimal


class ReceiptAnalyticsProductPurchasesDict(TypedDict):
    """One page of the individual purchases of a frequently bought product."""

    product_name: str
    purchases: list[ReceiptAnalyticsPurchaseDict]
    total: int
    page: int
    previous_page: int | None
    next_page: int | None
    range_start: int
    range_end: int
    has_data: bool


class ReceiptAnalyticsChoiceDict(TypedDict):
    """One option of a filter select."""

    value: str | int
    label: str


class ReceiptAnalyticsCategoryDrilldownDict(TypedDict):
    """The products and the shops of one product category."""

    category_key: str
    name: str
    total: Decimal
    items_count: int
    receipts_count: int
    products: list[ReceiptAnalyticsProductRowDict]
    sellers: list[ReceiptAnalyticsSellerRowDict]
    trend: ReceiptAnalyticsTrendDict
    has_data: bool


class ReceiptAnalyticsFilterOptionsDict(TypedDict):
    """Selectable accounts, sellers and product categories."""

    accounts: list[ReceiptAnalyticsChoiceDict]
    sellers: list[ReceiptAnalyticsChoiceDict]
    categories: list[ReceiptAnalyticsChoiceDict]


class ReceiptAnalyticsScreenDict(TypedDict):
    """Filters, filter options and the numbers they produce."""

    filters: 'ReceiptAnalyticsFilters'
    overview: ReceiptAnalyticsOverviewDict
    options: ReceiptAnalyticsFilterOptionsDict


def _parse_filter_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _optional_int(value: str | None) -> int | None:
    if not value:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > constants.ZERO else None


def _normalize_group_id(value: str | None) -> str:
    if not value or value == DEFAULT_GROUP_ID:
        return DEFAULT_GROUP_ID
    if value == constants.FAMILY_SCOPE:
        return constants.FAMILY_SCOPE
    group_number = _optional_int(value)
    return str(group_number) if group_number is not None else DEFAULT_GROUP_ID


def _month_starts(start: date, end: date) -> list[date]:
    """Return every month start between two dates, oldest first.

    Stops on the last month before stepping forward: december of year 9999
    has no next month to compute.
    """
    months: list[date] = []
    current = start.replace(day=1)
    last = end.replace(day=1)
    while current <= last:
        months.append(current)
        if current == last:
            break
        current += relativedelta(months=constants.ONE)
    return months


def _local_month_start(value: datetime) -> date:
    """Return the first day of the value's month in the project time zone."""
    moment = timezone.localtime(value) if timezone.is_aware(value) else value
    return moment.date().replace(day=1)


def _normalize_category_key(value: str | None) -> str:
    raw_value = (value or '').strip()
    if raw_value == UNCATEGORIZED_KEY:
        return UNCATEGORIZED_KEY
    category_number = _optional_int(raw_value)
    return str(category_number) if category_number is not None else ''


@dataclass(frozen=True)
class ReceiptAnalyticsFilters:
    """GET parameters of the receipt analytics screen."""

    period: str = DEFAULT_PERIOD
    date_from: date | None = None
    date_to: date | None = None
    account_id: int | None = None
    seller_id: int | None = None
    category_key: str = ''
    currency: str = ''
    group_id: str = DEFAULT_GROUP_ID

    @classmethod
    def from_query(cls, query: QueryDict) -> 'ReceiptAnalyticsFilters':
        period = query.get('period') or DEFAULT_PERIOD
        if period not in PERIOD_VALUES:
            period = DEFAULT_PERIOD
        group_id = _normalize_group_id(query.get('group_id'))
        return cls(
            period=period,
            date_from=_parse_filter_date(query.get('date_from')),
            date_to=_parse_filter_date(query.get('date_to')),
            account_id=_optional_int(query.get('account')),
            seller_id=_optional_int(query.get('seller')),
            category_key=_normalize_category_key(query.get('category')),
            currency=(query.get('currency') or '').strip().upper(),
            group_id=group_id,
        )

    def as_query(self) -> QueryDict:
        """Return the canonical query of these filters.

        Only parameters that describe the current screen survive: dropped or
        irrelevant ones (a stale account after a currency switch, dates of a
        non-range period) never come back through links or the address bar.
        """
        query = QueryDict(mutable=True)
        query['period'] = self.period
        if self.period == PERIOD_RANGE:
            if self.date_from is not None:
                query['date_from'] = self.date_from.isoformat()
            if self.date_to is not None:
                query['date_to'] = self.date_to.isoformat()
        if self.account_id is not None:
            query['account'] = str(self.account_id)
        if self.seller_id is not None:
            query['seller'] = str(self.seller_id)
        if self.category_key:
            query['category'] = self.category_key
        if self.currency:
            query['currency'] = self.currency
        query['group_id'] = self.group_id
        return query

    def date_range(self, today: date) -> tuple[date | None, date | None]:
        """Return the inclusive period bounds, or ``(None, None)``."""
        if self.period == PERIOD_ALL:
            return None, None
        if self.period == PERIOD_RANGE:
            start = self.date_from or _RANGE_DEFAULT_START
            end = self.date_to or today
            return (end, start) if start > end else (start, end)
        if self.period == PERIOD_CURRENT_MONTH:
            return today.replace(day=1), today
        if self.period == PERIOD_LAST_MONTH:
            month_start = today.replace(day=1)
            previous_month_end = month_start - timedelta(days=constants.ONE)
            return previous_month_end.replace(day=1), previous_month_end
        months_count = int(self.period)
        start = today.replace(day=1) - relativedelta(
            months=months_count - constants.ONE,
        )
        return start, today

    def previous_date_range(
        self,
        today: date,
    ) -> tuple[date, date] | None:
        """Return the equal-length period right before the selected one.

        ``None`` means there is nothing to compare with: the all-time
        period has no previous interval.
        """
        start, end = self.date_range(today)
        if start is None or end is None:
            return None
        length = (end - start).days + constants.ONE
        try:
            previous_end = start - timedelta(days=constants.ONE)
            previous_start = previous_end - timedelta(
                days=length - constants.ONE,
            )
        except OverflowError:
            return None
        return previous_start, previous_end

    def trend_months(self, today: date) -> list[date] | None:
        """Return the months the selected period spans, or ``None``.

        ``None`` leaves the axis to the receipts themselves, which is the
        honest choice for all time and for a custom range left without any
        date: its placeholder start would stretch the axis over decades.
        """
        empty_range = self.period == PERIOD_RANGE and (
            self.date_from is None and self.date_to is None
        )
        if self.period == PERIOD_ALL or empty_range:
            return None
        start, end = self.date_range(today)
        if start is None or end is None:
            return None
        return _month_starts(start, end)


class ReceiptAnalyticsService:
    """Aggregate one receipt analytics slice for the selected read scope."""

    def __init__(
        self,
        analytics_repository: ReceiptAnalyticsRepository,
    ) -> None:
        self.repository = analytics_repository

    def get_screen(
        self,
        *,
        user: User,
        filters: ReceiptAnalyticsFilters,
    ) -> ReceiptAnalyticsScreenDict:
        """Return the whole screen: cleaned filters, options and numbers.

        A selected account, seller or category that does not exist in the
        current read scope and currency is dropped, so switching scope or
        currency never leaves an invisible filter that empties the screen.
        """
        users = readable_users(user, filters.group_id)
        options = self._options_for(users, filters.currency)
        filters = self._cleaned_filters(filters, options)
        return {
            'filters': filters,
            'overview': self._overview(users=users, filters=filters),
            'options': options,
        }

    def get_overview(
        self,
        *,
        user: User,
        filters: ReceiptAnalyticsFilters,
    ) -> ReceiptAnalyticsOverviewDict:
        users = readable_users(user, filters.group_id)
        return self._overview(users=users, filters=filters)

    def _overview(
        self,
        *,
        users: list[User],
        filters: ReceiptAnalyticsFilters,
    ) -> ReceiptAnalyticsOverviewDict:
        today = timezone.localdate()
        if not users:
            return self._empty_overview()
        start, end = filters.date_range(today)
        seller_name = self._scoped_seller_name(users, filters.seller_id)
        category_name, uncategorized = self._scoped_category(
            users,
            filters.category_key,
        )
        scope_matches = not (
            (filters.seller_id is not None and seller_name is None)
            or (filters.category_key.isdigit() and category_name is None)
        )
        receipts = self.repository.receipts_in_period(
            users=users,
            currency=filters.currency,
            start=start,
            end=end,
            account_id=filters.account_id,
            seller_name=seller_name,
            category_name=category_name,
            uncategorized=uncategorized,
        )
        if not scope_matches:
            receipts = receipts.none()

        rows = self.repository.spend_by_category(
            receipts,
            category_name=category_name,
            uncategorized=uncategorized,
        )
        totals = self.repository.receipt_totals(receipts)
        categories = self._category_rows(
            rows,
            self._previous_totals(
                filters=filters,
                users=users,
                today=today,
                seller_name=seller_name,
                category_name=category_name,
                uncategorized=uncategorized,
            ),
        )
        seller_rows = self.repository.spend_by_seller(
            receipts,
            category_name=category_name,
            uncategorized=uncategorized,
        )
        # A shop total comes from product lines, so on its own it would drop
        # receipts without any line; the count follows the receipts instead
        # unless the category filter has already narrowed them.
        seller_receipts_counts = (
            None
            if category_name is not None or uncategorized
            else self.repository.receipts_count_by_seller(receipts)
        )
        net_spend = sum(
            (row['total'] for row in categories),
            Decimal(0),
        )
        receipts_count = int(totals['receipts_count'] or constants.ZERO)
        return {
            'kpis': {
                'net_spend': net_spend,
                'receipts_count': receipts_count,
                'average_receipt': self._average(
                    net_spend,
                    receipts_count,
                ),
                'adjustment': totals['adjustment'] or Decimal(0),
            },
            'categories': categories,
            'chart': {
                'labels': [
                    row['name'] for row in categories if row['total'] > 0
                ],
                'values': [
                    float(row['total'])
                    for row in categories
                    if row['total'] > 0
                ],
                'keys': [
                    str(row['category_id'])
                    if row['category_id'] is not None
                    else UNCATEGORIZED_KEY
                    for row in categories
                    if row['total'] > 0
                ],
            },
            'trend': self._trend(
                self.repository.spend_by_category_month(
                    receipts,
                    category_name=category_name,
                    uncategorized=uncategorized,
                ),
                months=filters.trend_months(today),
            ),
            'top_sellers': self._seller_rows(
                seller_rows,
                receipts_counts=seller_receipts_counts,
            )[: constants.RECEIPT_ANALYTICS_TOP_LIMIT],
            'top_products': self._product_rows(
                self.repository.spend_by_product(
                    receipts,
                    category_name=category_name,
                    uncategorized=uncategorized,
                    limit=constants.RECEIPT_ANALYTICS_TOP_LIMIT,
                ),
                with_average_price=False,
            ),
            'frequent_products': self._frequent_products(
                self.repository.frequent_products(
                    receipts,
                    category_name=category_name,
                    uncategorized=uncategorized,
                    limit=constants.RECEIPT_ANALYTICS_TOP_LIMIT,
                ),
            ),
            'has_data': bool(categories),
        }

    def get_filter_options(
        self,
        *,
        user: User,
        filters: ReceiptAnalyticsFilters,
    ) -> ReceiptAnalyticsFilterOptionsDict:
        return self._options_for(
            readable_users(user, filters.group_id),
            filters.currency,
        )

    def get_category_drilldown(
        self,
        *,
        user: User,
        filters: ReceiptAnalyticsFilters,
        category_key: str,
    ) -> ReceiptAnalyticsCategoryDrilldownDict:
        """Return the products and shops of one product category.

        Narrows the products to the requested category whatever the top-level
        category filter says. A category or seller outside the read scope
        yields an empty drill-down with no name, so a stale or foreign link
        never reveals what it points at.
        """
        normalized_key = _normalize_category_key(category_key)
        users = readable_users(user, filters.group_id)
        if not normalized_key or not users:
            return self._empty_drilldown('')
        if normalized_key == UNCATEGORIZED_KEY:
            category_name: str | None = None
            uncategorized = True
            name = str(UNCATEGORIZED_LABEL)
        else:
            category = self.repository.category_in_scope(
                users,
                int(normalized_key),
            )
            if category is None:
                return self._empty_drilldown('')
            category_name, name = category
            uncategorized = False
        seller_name = self._scoped_seller_name(users, filters.seller_id)
        if filters.seller_id is not None and seller_name is None:
            return self._empty_drilldown('')
        today = timezone.localdate()
        start, end = filters.date_range(today)
        # Product lines are narrowed to the category below; narrowing the
        # receipts too would repeat the same subquery in every aggregation.
        receipts = self.repository.receipts_in_period(
            users=users,
            currency=filters.currency,
            start=start,
            end=end,
            account_id=filters.account_id,
            seller_name=seller_name,
        )
        product_rows = self.repository.spend_by_product(
            receipts,
            category_name=category_name,
            uncategorized=uncategorized,
        )
        seller_rows = self.repository.spend_by_seller(
            receipts,
            category_name=category_name,
            uncategorized=uncategorized,
        )
        products = self._product_rows(product_rows)
        return {
            'category_key': normalized_key,
            'name': name,
            'total': sum((row['total'] for row in products), Decimal(0)),
            'items_count': int(
                sum(
                    row['items_count'] or constants.ZERO for row in product_rows
                ),
            ),
            'receipts_count': int(
                sum(
                    row['receipts_count'] or constants.ZERO
                    for row in seller_rows
                ),
            ),
            'products': products,
            'sellers': self._seller_rows(seller_rows),
            'trend': self._trend(
                self.repository.spend_by_category_month(
                    receipts,
                    category_name=category_name,
                    uncategorized=uncategorized,
                ),
                months=filters.trend_months(today),
            ),
            'has_data': bool(products),
        }

    def get_product_purchases(
        self,
        *,
        user: User,
        filters: ReceiptAnalyticsFilters,
        product_name: str,
        page: int = 1,
    ) -> ReceiptAnalyticsProductPurchasesDict:
        """Return one page of the purchases of a frequently bought product.

        A category or seller outside the read scope yields nothing, so a
        stale or foreign link never reveals what it points at.
        """
        name = product_name or ''
        users = readable_users(user, filters.group_id)
        if not name or not users:
            return self._empty_purchases(name)
        seller_name = self._scoped_seller_name(users, filters.seller_id)
        if filters.seller_id is not None and seller_name is None:
            return self._empty_purchases(name)
        category_name, uncategorized = self._scoped_category(
            users,
            filters.category_key,
        )
        if filters.category_key.isdigit() and category_name is None:
            return self._empty_purchases(name)
        start, end = filters.date_range(timezone.localdate())
        receipts = self.repository.receipts_in_period(
            users=users,
            currency=filters.currency,
            start=start,
            end=end,
            account_id=filters.account_id,
            seller_name=seller_name,
        )
        total = self.repository.product_purchases_count(
            receipts,
            product_name=name,
            category_name=category_name,
            uncategorized=uncategorized,
        )
        page = min(max(page, constants.ONE), self._page_count(total))
        offset = (page - constants.ONE) * (
            constants.RECEIPT_ANALYTICS_PURCHASES_LIMIT
        )
        purchases = self._purchases(
            self.repository.product_purchases(
                receipts,
                product_name=name,
                category_name=category_name,
                uncategorized=uncategorized,
                offset=offset,
                limit=constants.RECEIPT_ANALYTICS_PURCHASES_LIMIT,
            ),
        )
        page_count = self._page_count(total)
        return {
            'product_name': name,
            'purchases': purchases,
            'total': total,
            'page': page,
            'previous_page': page - constants.ONE
            if page > constants.ONE
            else None,
            'next_page': page + constants.ONE if page < page_count else None,
            'range_start': offset + constants.ONE if purchases else 0,
            'range_end': offset + len(purchases),
            'has_data': bool(purchases),
        }

    def _options_for(
        self,
        users: list[User],
        currency: str,
    ) -> ReceiptAnalyticsFilterOptionsDict:
        if not users:
            return {'accounts': [], 'sellers': [], 'categories': []}
        return {
            'accounts': [
                {'value': account.pk, 'label': account.name_account}
                for account in self.repository.accounts_for_users(
                    users,
                    currency,
                )
            ],
            'sellers': [
                {'value': seller.pk, 'label': seller.name_seller}
                for seller in self.repository.sellers_for_users(users)
            ],
            'categories': [
                {'value': category.pk, 'label': category.name}
                for category in self._unique_categories(
                    self.repository.product_categories_for_users(users),
                )
            ],
        }

    @staticmethod
    def _cleaned_filters(
        filters: ReceiptAnalyticsFilters,
        options: ReceiptAnalyticsFilterOptionsDict,
    ) -> ReceiptAnalyticsFilters:
        account_ids = {choice['value'] for choice in options['accounts']}
        seller_ids = {choice['value'] for choice in options['sellers']}
        category_ids = {
            str(choice['value']) for choice in options['categories']
        }
        return replace(
            filters,
            account_id=(
                filters.account_id
                if filters.account_id in account_ids
                else None
            ),
            seller_id=(
                filters.seller_id if filters.seller_id in seller_ids else None
            ),
            category_key=(
                filters.category_key
                if filters.category_key in {'', UNCATEGORIZED_KEY}
                or filters.category_key in category_ids
                else ''
            ),
        )

    def _previous_totals(
        self,
        *,
        filters: ReceiptAnalyticsFilters,
        users: list[User],
        today: date,
        seller_name: str | None,
        category_name: str | None,
        uncategorized: bool,
    ) -> dict[str | None, Decimal]:
        previous_range = filters.previous_date_range(today)
        if previous_range is None:
            return {}
        previous_receipts = self.repository.receipts_in_period(
            users=users,
            currency=filters.currency,
            start=previous_range[0],
            end=previous_range[1],
            account_id=filters.account_id,
            seller_name=seller_name,
            category_name=category_name,
            uncategorized=uncategorized,
        )
        return {
            row['category__normalized_name']: row['total'] or Decimal(0)
            for row in self.repository.spend_by_category(
                previous_receipts,
                category_name=category_name,
                uncategorized=uncategorized,
            )
        }

    def _category_rows(
        self,
        rows: list[dict[str, Any]],
        previous_totals: dict[str | None, Decimal],
    ) -> list[ReceiptAnalyticsCategoryRowDict]:
        positive_total = sum(
            (
                row['total']
                for row in rows
                if row['total'] is not None and row['total'] > 0
            ),
            Decimal(0),
        )
        categories: list[ReceiptAnalyticsCategoryRowDict] = []
        for row in rows:
            total = row['total'] or Decimal(0)
            category_key = row['category__normalized_name']
            previous_total = previous_totals.get(category_key)
            delta_amount = (
                total - previous_total if previous_total is not None else None
            )
            categories.append(
                {
                    'category_id': row['category_pk'],
                    'category_key': category_key,
                    'name': row['name'] or str(UNCATEGORIZED_LABEL),
                    'total': total,
                    'share_percent': (
                        float(total)
                        / float(positive_total)
                        * constants.PERCENTAGE_MULTIPLIER
                        if positive_total > 0
                        else 0.0
                    ),
                    'items_count': int(row['items_count'] or constants.ZERO),
                    'receipts_count': int(
                        row['receipts_count'] or constants.ZERO,
                    ),
                    'delta_amount': delta_amount,
                    'delta_percent': (
                        float(delta_amount)
                        / float(previous_total)
                        * constants.PERCENTAGE_MULTIPLIER
                        if (
                            delta_amount is not None
                            and previous_total is not None
                            and previous_total > 0
                        )
                        else None
                    ),
                },
            )
        return categories

    def _scoped_seller_name(
        self,
        users: list[User],
        seller_id: int | None,
    ) -> str | None:
        if seller_id is None:
            return None
        return self.repository.seller_name(users, seller_id)

    def _scoped_category(
        self,
        users: list[User],
        category_key: str,
    ) -> tuple[str | None, bool]:
        if category_key == UNCATEGORIZED_KEY:
            return None, True
        if category_key.isdigit():
            return (
                self.repository.category_normalized_name(
                    users,
                    int(category_key),
                ),
                False,
            )
        return None, False

    @staticmethod
    def _unique_categories(
        categories: Iterable[ProductCategory],
    ) -> list[ProductCategory]:
        seen: set[str] = set()
        unique: list[ProductCategory] = []
        for category in categories:
            if category.normalized_name in seen:
                continue
            seen.add(category.normalized_name)
            unique.append(category)
        return unique

    @staticmethod
    def _average(net_spend: Decimal, receipts_count: int) -> Decimal:
        if receipts_count == constants.ZERO:
            return Decimal(0)
        return (net_spend / receipts_count).quantize(
            _MONEY_QUANT,
            rounding=ROUND_HALF_UP,
        )

    @staticmethod
    def _trend(
        rows: list[dict[str, Any]],
        *,
        months: list[date] | None,
    ) -> ReceiptAnalyticsTrendDict:
        """Split the monthly rows into the series of the dynamics chart.

        The richest categories keep their own line up to the top limit and
        the rest share one aggregate line, so the chart stays readable with
        dozens of categories.
        """
        if not rows:
            return {'labels': [], 'series': []}
        names: dict[str | None, str] = {}
        monthly: dict[str | None, dict[date, Decimal]] = {}
        for row in rows:
            key = row['category__normalized_name']
            names[key] = row['name'] or str(UNCATEGORIZED_LABEL)
            bucket = monthly.setdefault(key, {})
            month = _local_month_start(row['month'])
            bucket[month] = bucket.get(month, Decimal(0)) + (
                row['total'] or Decimal(0)
            )
        axis = months or _month_starts(
            min(month for bucket in monthly.values() for month in bucket),
            max(month for bucket in monthly.values() for month in bucket),
        )
        totals = {
            key: sum(months.values(), Decimal(0))
            for key, months in monthly.items()
        }
        order = sorted(monthly, key=lambda key: (-totals[key], names[key]))
        top = order[: constants.RECEIPT_ANALYTICS_TREND_TOP_CATEGORIES]
        rest = order[constants.RECEIPT_ANALYTICS_TREND_TOP_CATEGORIES :]
        series: list[ReceiptAnalyticsTrendSeriesDict] = [
            {
                'label': names[key],
                'values': [
                    float(monthly[key].get(month, Decimal(0))) for month in axis
                ],
                'aggregate': False,
            }
            for key in top
        ]
        if rest:
            series.append(
                {
                    'label': str(OTHER_SERIES_LABEL),
                    'values': [
                        float(
                            sum(
                                (
                                    monthly[key].get(month, Decimal(0))
                                    for key in rest
                                ),
                                Decimal(0),
                            ),
                        )
                        for month in axis
                    ],
                    'aggregate': True,
                },
            )
        return {
            'labels': [date_format(month, 'N Y') for month in axis],
            'series': series,
        }

    @staticmethod
    def _product_rows(
        rows: list[dict[str, Any]],
        *,
        with_average_price: bool = True,
    ) -> list[ReceiptAnalyticsProductRowDict]:
        products: list[ReceiptAnalyticsProductRowDict] = []
        for row in rows:
            total = row['total'] or Decimal(0)
            quantity = row['quantity'] or Decimal(0)
            products.append(
                {
                    'product_name': row['product_name'] or '',
                    'quantity': quantity,
                    'total': total,
                    'average_price': (
                        (total / quantity).quantize(
                            _MONEY_QUANT,
                            rounding=ROUND_HALF_UP,
                        )
                        if with_average_price and quantity != constants.ZERO
                        else None
                    ),
                },
            )
        return products

    @staticmethod
    def _seller_rows(
        rows: list[dict[str, Any]],
        receipts_counts: dict[str | None, int] | None = None,
    ) -> list[ReceiptAnalyticsSellerRowDict]:
        """Rank shops as shares of the net the panel shows.

        Shops add up to the total the panel shows, including when returns make
        one negative. A non-positive net has no meaningful share, so it stays
        undefined rather than 0. ``receipts_counts`` replaces the count of the
        receipts holding product lines with a count over every receipt, and
        adds the shops whose receipts hold no product line at all, ranked last
        with a zero total.
        """
        entries: list[tuple[str | None, Decimal, int]] = []
        for row in rows:
            seller_key = row['receipt_products__seller__name_seller']
            receipts_count = int(row['receipts_count'] or constants.ZERO)
            if receipts_counts is not None:
                receipts_count = receipts_counts.get(
                    seller_key,
                    receipts_count,
                )
            entries.append(
                (seller_key, row['total'] or Decimal(0), receipts_count),
            )
        if receipts_counts is not None:
            ranked = {seller_key for seller_key, _, _ in entries}
            entries.extend(
                (seller_key, Decimal(0), receipts_count)
                for seller_key, receipts_count in receipts_counts.items()
                if seller_key not in ranked
            )
        net_total = sum(
            (total for _, total, _ in entries),
            Decimal(0),
        )
        return [
            {
                'seller_name': seller_key or str(NO_SELLER_LABEL),
                'receipts_count': receipts_count,
                'total': total,
                'share_percent': (
                    float(total)
                    / float(net_total)
                    * constants.PERCENTAGE_MULTIPLIER
                    if net_total > 0
                    else None
                ),
            }
            for seller_key, total, receipts_count in entries
        ]

    @staticmethod
    def _frequent_products(
        rows: list[dict[str, Any]],
    ) -> list[ReceiptAnalyticsFrequentProductDict]:
        return [
            {
                'product_name': row['product_name'] or '',
                'receipts_count': int(row['receipts_count'] or constants.ZERO),
                'quantity': row['quantity'] or Decimal(0),
                'total': row['total'] or Decimal(0),
            }
            for row in rows
        ]

    @staticmethod
    def _purchases(
        rows: list[dict[str, Any]],
    ) -> list[ReceiptAnalyticsPurchaseDict]:
        purchases: list[ReceiptAnalyticsPurchaseDict] = []
        for row in rows:
            sign = (
                Decimal(-1)
                if row['receipt_products__operation_type']
                == constants.RECEIPT_OPERATION_RETURN
                else Decimal(1)
            )
            purchases.append(
                {
                    'purchased_at': row['receipt_products__receipt_date'],
                    'seller_name': (
                        row['receipt_products__seller__name_seller']
                        or str(NO_SELLER_LABEL)
                    ),
                    'price': row['price'] or Decimal(0),
                    'quantity': (row['quantity'] or Decimal(0)) * sign,
                    'total': (row['amount'] or Decimal(0)) * sign,
                },
            )
        return purchases

    @staticmethod
    def _page_count(total: int) -> int:
        page_size = constants.RECEIPT_ANALYTICS_PURCHASES_LIMIT
        return max(
            constants.ONE,
            -(-total // page_size),
        )

    @staticmethod
    def _empty_purchases(
        product_name: str,
    ) -> ReceiptAnalyticsProductPurchasesDict:
        return {
            'product_name': product_name,
            'purchases': [],
            'total': constants.ZERO,
            'page': constants.ONE,
            'previous_page': None,
            'next_page': None,
            'range_start': constants.ZERO,
            'range_end': constants.ZERO,
            'has_data': False,
        }

    @staticmethod
    def _empty_drilldown(
        category_key: str,
    ) -> ReceiptAnalyticsCategoryDrilldownDict:
        return {
            'category_key': category_key,
            'name': '',
            'total': Decimal(0),
            'items_count': constants.ZERO,
            'receipts_count': constants.ZERO,
            'products': [],
            'sellers': [],
            'trend': {'labels': [], 'series': []},
            'has_data': False,
        }

    @staticmethod
    def _empty_overview() -> ReceiptAnalyticsOverviewDict:
        return {
            'kpis': {
                'net_spend': Decimal(0),
                'receipts_count': constants.ZERO,
                'average_receipt': Decimal(0),
                'adjustment': Decimal(0),
            },
            'categories': [],
            'chart': {'labels': [], 'values': [], 'keys': []},
            'trend': {'labels': [], 'series': []},
            'top_sellers': [],
            'top_products': [],
            'frequent_products': [],
            'has_data': False,
        }

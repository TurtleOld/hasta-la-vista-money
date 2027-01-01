"""Tests for the receipt analytics screen (issue #1243).

The service seam is exercised through the DI container and the HTTP seam
through the receipts analytics route, both on real PostgreSQL.
"""

import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from html import unescape
from typing import ClassVar, cast

from dateutil.relativedelta import relativedelta
from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.receipts.models import (
    Product,
    ProductCategory,
    Receipt,
    Seller,
)
from hasta_la_vista_money.receipts.services.receipt_analytics import (
    PERIOD_ALL,
    PERIOD_CHOICES,
    PERIOD_RANGE,
    UNCATEGORIZED_KEY,
    ReceiptAnalyticsCategoryDrilldownDict,
    ReceiptAnalyticsFilters,
    ReceiptAnalyticsOverviewDict,
    ReceiptAnalyticsProductPurchasesDict,
    ReceiptAnalyticsSellerRowDict,
    ReceiptAnalyticsTrendDict,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User

OPERATION_PURCHASE = constants.RECEIPT_OPERATION_PURCHASE
OPERATION_RETURN = constants.RECEIPT_OPERATION_RETURN


class ReceiptAnalyticsFixtureMixin:
    """Build receipts, products, accounts and sellers for analytics tests."""

    @staticmethod
    def create_user(username: str) -> User:
        user = User.objects.create_user(
            username=username,
            password='test-pass-123',  # nosec B106: test-only password
        )
        ProductCategory.objects.filter(user=user).delete()
        return user

    @staticmethod
    def create_account(
        user: User,
        *,
        name: str = 'Основной',
        currency: str = 'RUB',
    ) -> Account:
        return Account.objects.create(
            user=user,
            name_account=name,
            balance=Decimal('100000.00'),
            currency=currency,
        )

    @staticmethod
    def create_seller(user: User, name: str = 'Магазин') -> Seller:
        return Seller.objects.create(user=user, name_seller=name)

    @staticmethod
    def create_category(user: User, name: str) -> ProductCategory:
        return ProductCategory.objects.create(
            user=user,
            name=name,
            normalized_name=name.lower(),
        )

    @staticmethod
    def create_product(
        user: User,
        *,
        name: str,
        amount: Decimal,
        category: ProductCategory | None = None,
        quantity: Decimal = Decimal('1.00'),
    ) -> Product:
        return Product.objects.create(
            user=user,
            product_name=name,
            category=category,
            price=amount,
            quantity=quantity,
            amount=amount,
        )

    @staticmethod
    def create_receipt(
        user: User,
        account: Account,
        *,
        products: list[Product] | None = None,
        operation_type: int = OPERATION_PURCHASE,
        date: datetime | None = None,
        seller: Seller | None = None,
        adjustment: Decimal = Decimal(0),
        total_sum: Decimal | None = None,
    ) -> Receipt:
        receipt_date = date or timezone.now() - timedelta(days=5)
        receipt = Receipt.objects.create(
            user=user,
            account=account,
            seller=seller,
            receipt_date=receipt_date,
            operation_type=operation_type,
            adjustment=adjustment,
            total_sum=total_sum
            if total_sum is not None
            else sum(
                (product.amount for product in products or []),
                Decimal(0),
            ),
        )
        if products:
            receipt.product.add(*products)
        return receipt


class ReceiptAnalyticsServiceTest(
    ReceiptAnalyticsFixtureMixin,
    TestCase,
):
    """Service-level behaviour of the receipt analytics aggregation."""

    user: ClassVar[User]
    account: ClassVar[Account]
    seller: ClassVar[Seller]
    today: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cls.create_user('analytics-owner')
        cls.account = cls.create_account(cls.user)
        cls.seller = cls.create_seller(cls.user)
        cls.today = timezone.localdate()

    def setUp(self) -> None:
        self.service = (
            ApplicationContainer().receipts.receipt_analytics_service()
        )

    def _filters(self, **overrides: object) -> ReceiptAnalyticsFilters:
        values: dict[str, object] = {
            'period': constants.SIX,
            'currency': 'RUB',
            'group_id': 'my',
        }
        values.update(overrides)
        return ReceiptAnalyticsFilters(**values)  # type: ignore[arg-type]

    def test_purchases_add_and_purchase_returns_subtract(self) -> None:
        food = self.create_category(self.user, 'Продукты')
        purchase_product = self.create_product(
            self.user,
            name='Хлеб',
            amount=Decimal('1000.00'),
            category=food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[purchase_product],
            seller=self.seller,
        )
        return_product = self.create_product(
            self.user,
            name='Хлеб',
            amount=Decimal('200.00'),
            category=food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[return_product],
            operation_type=OPERATION_RETURN,
            seller=self.seller,
        )
        sale_product = self.create_product(
            self.user,
            name='Телевизор',
            amount=Decimal('5000.00'),
            category=food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[sale_product],
            operation_type=3,
            seller=self.seller,
        )

        overview = self.service.get_overview(
            user=self.user,
            filters=self._filters(),
        )

        self.assertEqual(overview['kpis']['net_spend'], Decimal('800.00'))
        self.assertEqual(overview['kpis']['receipts_count'], 2)
        self.assertEqual(overview['kpis']['average_receipt'], Decimal('400.00'))
        self.assertEqual(len(overview['categories']), 1)
        category_row = overview['categories'][0]
        self.assertEqual(category_row['name'], 'Продукты')
        self.assertEqual(category_row['total'], Decimal('800.00'))
        self.assertEqual(category_row['items_count'], 2)
        self.assertEqual(category_row['receipts_count'], 2)
        self.assertEqual(category_row['share_percent'], 100.0)

    def test_adjustment_is_reported_separately_from_category_totals(
        self,
    ) -> None:
        food = self.create_category(self.user, 'Продукты')
        product = self.create_product(
            self.user,
            name='Сыр',
            amount=Decimal('1000.00'),
            category=food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[product],
            adjustment=Decimal('-50.00'),
            total_sum=Decimal('950.00'),
        )
        returned = self.create_product(
            self.user,
            name='Сыр',
            amount=Decimal('100.00'),
            category=food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[returned],
            operation_type=OPERATION_RETURN,
            adjustment=Decimal('10.00'),
            total_sum=Decimal('90.00'),
        )

        overview = self.service.get_overview(
            user=self.user,
            filters=self._filters(),
        )

        self.assertEqual(overview['kpis']['net_spend'], Decimal('900.00'))
        self.assertEqual(overview['kpis']['adjustment'], Decimal('-60.00'))
        self.assertEqual(
            overview['categories'][0]['total'],
            Decimal('900.00'),
        )

    def test_uncategorized_products_form_their_own_row(self) -> None:
        food = self.create_category(self.user, 'Продукты')
        categorized = self.create_product(
            self.user,
            name='Молоко',
            amount=Decimal('300.00'),
            category=food,
        )
        uncategorized = self.create_product(
            self.user,
            name='Нечто',
            amount=Decimal('100.00'),
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[categorized, uncategorized],
        )

        overview = self.service.get_overview(
            user=self.user,
            filters=self._filters(),
        )

        names = [row['name'] for row in overview['categories']]
        self.assertEqual(names, ['Продукты', 'Без категории'])
        self.assertEqual(
            [row['total'] for row in overview['categories']],
            [Decimal('300.00'), Decimal('100.00')],
        )

    def test_non_positive_category_stays_in_ranking_but_not_in_chart(
        self,
    ) -> None:
        food = self.create_category(self.user, 'Продукты')
        refunds = self.create_category(self.user, 'Возвраты')
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Мясо',
                    amount=Decimal('500.00'),
                    category=food,
                ),
            ],
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Возврат',
                    amount=Decimal('100.00'),
                    category=refunds,
                ),
            ],
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Возврат',
                    amount=Decimal('300.00'),
                    category=refunds,
                ),
            ],
            operation_type=OPERATION_RETURN,
        )

        overview = self.service.get_overview(
            user=self.user,
            filters=self._filters(),
        )

        totals = {row['name']: row['total'] for row in overview['categories']}
        self.assertEqual(totals['Продукты'], Decimal('500.00'))
        self.assertEqual(totals['Возвраты'], Decimal('-200.00'))
        self.assertEqual(
            overview['chart']['labels'],
            ['Продукты'],
        )
        self.assertEqual(
            overview['chart']['values'],
            [Decimal('500.00')],
        )

    def test_delta_compares_with_the_previous_equal_period(self) -> None:
        food = self.create_category(self.user, 'Продукты')
        new_shop = self.create_category(self.user, 'Новая категория')
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Хлеб',
                    amount=Decimal('600.00'),
                    category=food,
                ),
            ],
            date=timezone.now() - timedelta(days=5),
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Хлеб',
                    amount=Decimal('300.00'),
                    category=food,
                ),
            ],
            date=timezone.now() - timedelta(days=40),
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Новинка',
                    amount=Decimal('50.00'),
                    category=new_shop,
                ),
            ],
            date=timezone.now() - timedelta(days=3),
        )

        overview = self.service.get_overview(
            user=self.user,
            filters=self._filters(
                period=PERIOD_RANGE,
                date_from=self.today - timedelta(days=29),
                date_to=self.today,
            ),
        )

        rows = {row['name']: row for row in overview['categories']}
        self.assertEqual(
            rows['Продукты']['delta_amount'],
            Decimal('300.00'),
        )
        self.assertEqual(rows['Продукты']['delta_percent'], 100.0)
        self.assertIsNone(rows['Новая категория']['delta_amount'])
        self.assertIsNone(rows['Новая категория']['delta_percent'])

    def test_negative_previous_base_still_reports_money_delta(self) -> None:
        food = self.create_category(self.user, 'Продукты')
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Хлеб',
                    amount=Decimal('100.00'),
                    category=food,
                ),
            ],
            date=timezone.now() - timedelta(days=5),
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Хлеб',
                    amount=Decimal('100.00'),
                    category=food,
                ),
            ],
            date=timezone.now() - timedelta(days=40),
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Хлеб',
                    amount=Decimal('300.00'),
                    category=food,
                ),
            ],
            operation_type=OPERATION_RETURN,
            date=timezone.now() - timedelta(days=41),
        )

        overview = self.service.get_overview(
            user=self.user,
            filters=self._filters(
                period=PERIOD_RANGE,
                date_from=self.today - timedelta(days=29),
                date_to=self.today,
            ),
        )

        row = overview['categories'][0]
        self.assertEqual(row['total'], Decimal('100.00'))
        self.assertEqual(row['delta_amount'], Decimal('300.00'))
        self.assertIsNone(row['delta_percent'])

    def test_all_time_period_has_no_delta(self) -> None:
        food = self.create_category(self.user, 'Продукты')
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Хлеб',
                    amount=Decimal('600.00'),
                    category=food,
                ),
            ],
            date=timezone.now() - timedelta(days=400),
        )

        overview = self.service.get_overview(
            user=self.user,
            filters=self._filters(period=PERIOD_ALL),
        )

        self.assertEqual(len(overview['categories']), 1)
        self.assertIsNone(overview['categories'][0]['delta_amount'])
        self.assertIsNone(overview['categories'][0]['delta_percent'])

    def test_account_seller_and_currency_filters(self) -> None:
        food = self.create_category(self.user, 'Продукты')
        other_account = self.create_account(self.user, name='Второй')
        euro_account = self.create_account(
            self.user,
            name='Евро',
            currency='EUR',
        )
        other_seller = self.create_seller(self.user, 'Другой магазин')
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Хлеб',
                    amount=Decimal('100.00'),
                    category=food,
                ),
            ],
            seller=self.seller,
        )
        self.create_receipt(
            self.user,
            other_account,
            products=[
                self.create_product(
                    self.user,
                    name='Сыр',
                    amount=Decimal('200.00'),
                    category=food,
                ),
            ],
            seller=other_seller,
        )
        self.create_receipt(
            self.user,
            euro_account,
            products=[
                self.create_product(
                    self.user,
                    name='Вино',
                    amount=Decimal('900.00'),
                    category=food,
                ),
            ],
            seller=self.seller,
        )

        by_account = self.service.get_overview(
            user=self.user,
            filters=self._filters(account_id=self.account.pk),
        )
        by_seller = self.service.get_overview(
            user=self.user,
            filters=self._filters(seller_id=other_seller.pk),
        )
        by_category = self.service.get_overview(
            user=self.user,
            filters=self._filters(category_key=str(food.pk)),
        )
        all_rub = self.service.get_overview(
            user=self.user,
            filters=self._filters(),
        )

        self.assertEqual(
            by_account['kpis']['net_spend'],
            Decimal('100.00'),
        )
        self.assertEqual(
            by_seller['kpis']['net_spend'],
            Decimal('200.00'),
        )
        self.assertEqual(
            by_category['kpis']['net_spend'],
            Decimal('300.00'),
        )
        self.assertEqual(all_rub['kpis']['net_spend'], Decimal('300.00'))

    def test_category_filter_accepts_uncategorized_key(self) -> None:
        food = self.create_category(self.user, 'Продукты')
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Молоко',
                    amount=Decimal('300.00'),
                    category=food,
                ),
                self.create_product(
                    self.user,
                    name='Нечто',
                    amount=Decimal('100.00'),
                ),
            ],
        )

        overview = self.service.get_overview(
            user=self.user,
            filters=self._filters(category_key=UNCATEGORIZED_KEY),
        )

        self.assertEqual(overview['kpis']['net_spend'], Decimal('100.00'))
        self.assertEqual(overview['kpis']['receipts_count'], 1)
        self.assertEqual(
            [row['name'] for row in overview['categories']],
            ['Без категории'],
        )

    def test_group_scope_includes_members_and_excludes_outsiders(self) -> None:
        member = self.create_user('analytics-member')
        outsider = self.create_user('analytics-outsider')
        group = Group.objects.create(name='Семья аналитики')
        for user in (self.user, member):
            FamilyGroupMembership.objects.create(
                group=group,
                user=user,
                role=FamilyGroupMembership.Role.VIEWER,
            )

        member_account = self.create_account(member, name='Счёт участника')
        outsider_account = self.create_account(outsider, name='Чужой счёт')
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Мой хлеб',
                    amount=Decimal('100.00'),
                ),
            ],
        )
        self.create_receipt(
            member,
            member_account,
            products=[
                self.create_product(
                    member,
                    name='Общий хлеб',
                    amount=Decimal('200.00'),
                ),
            ],
        )
        self.create_receipt(
            outsider,
            outsider_account,
            products=[
                self.create_product(
                    outsider,
                    name='Чужой хлеб',
                    amount=Decimal('900.00'),
                ),
            ],
        )

        own = self.service.get_overview(
            user=self.user,
            filters=self._filters(),
        )
        family = self.service.get_overview(
            user=self.user,
            filters=self._filters(group_id=str(group.pk)),
        )

        self.assertEqual(own['kpis']['net_spend'], Decimal('100.00'))
        self.assertEqual(family['kpis']['net_spend'], Decimal('300.00'))

    def test_seller_or_category_outside_scope_yields_nothing(self) -> None:
        outsider = self.create_user('analytics-foreign')
        outsider_account = self.create_account(outsider, name='Чужой счёт')
        outsider_seller = self.create_seller(outsider, 'Чужой магазин')
        outsider_category = self.create_category(outsider, 'Чужая категория')
        self.create_receipt(
            outsider,
            outsider_account,
            products=[
                self.create_product(
                    outsider,
                    name='Чужой товар',
                    amount=Decimal('900.00'),
                    category=outsider_category,
                ),
            ],
            seller=outsider_seller,
        )

        by_seller = self.service.get_overview(
            user=self.user,
            filters=self._filters(seller_id=outsider_seller.pk),
        )
        by_category = self.service.get_overview(
            user=self.user,
            filters=self._filters(category_key=str(outsider_category.pk)),
        )

        self.assertEqual(by_seller['kpis']['net_spend'], Decimal(0))
        self.assertEqual(by_seller['kpis']['receipts_count'], 0)
        self.assertEqual(by_category['kpis']['net_spend'], Decimal(0))
        self.assertEqual(by_category['kpis']['receipts_count'], 0)

    def test_filter_options_respect_scope_and_currency(self) -> None:
        self.create_category(self.user, 'Продукты')
        self.create_seller(self.user, 'Магазин')
        self.create_account(self.user, name='Евро', currency='EUR')

        options = self.service.get_filter_options(
            user=self.user,
            filters=self._filters(),
        )

        self.assertEqual(
            [option['label'] for option in options['accounts']],
            ['Основной'],
        )
        self.assertEqual(
            [option['label'] for option in options['sellers']],
            ['Магазин'],
        )
        self.assertEqual(
            [option['label'] for option in options['categories']],
            ['Продукты'],
        )
        self.assertEqual(
            [str(choice['label']) for choice in PERIOD_CHOICES],
            [
                'Текущий месяц',
                'Прошлый месяц',
                '3 месяца',
                '6 месяцев',
                '12 месяцев',
                'Диапазон',
                'Всё время',
            ],
        )


class ReceiptAnalyticsTrendTest(
    ReceiptAnalyticsFixtureMixin,
    TestCase,
):
    """Monthly dynamics of the net spend by product category."""

    user: ClassVar[User]
    account: ClassVar[Account]
    seller: ClassVar[Seller]
    today: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cls.create_user('analytics-trend-owner')
        cls.account = cls.create_account(cls.user)
        cls.seller = cls.create_seller(cls.user)
        cls.today = timezone.localdate()

    def setUp(self) -> None:
        self.service = (
            ApplicationContainer().receipts.receipt_analytics_service()
        )

    def _filters(self, **overrides: object) -> ReceiptAnalyticsFilters:
        values: dict[str, object] = {
            'period': '3',
            'currency': 'RUB',
            'group_id': 'my',
        }
        values.update(overrides)
        return ReceiptAnalyticsFilters(**values)  # type: ignore[arg-type]

    def _trend(self, **overrides: object) -> ReceiptAnalyticsTrendDict:
        return cast(
            'ReceiptAnalyticsOverviewDict',
            self.service.get_overview(
                user=self.user,
                filters=self._filters(**overrides),
            ),
        )['trend']

    @classmethod
    def _purchase(
        cls,
        *,
        months_back: int,
        amount: Decimal,
        category: ProductCategory | None = None,
        operation_type: int = OPERATION_PURCHASE,
        account: Account | None = None,
        seller: Seller | None = None,
    ) -> None:
        month_start = cls.today.replace(day=1) - relativedelta(
            months=months_back,
        )
        cls.create_receipt(
            cls.user,
            account or cls.account,
            products=[
                cls.create_product(
                    cls.user,
                    name=f'Товар {months_back}',
                    amount=amount,
                    category=category,
                ),
            ],
            operation_type=operation_type,
            date=datetime(
                month_start.year,
                month_start.month,
                1,
                12,
                tzinfo=timezone.get_current_timezone(),
            ),
            seller=seller or cls.seller,
        )

    def test_trend_splits_top_five_categories_and_the_rest(self) -> None:
        amounts = [
            Decimal('600.00'),
            Decimal('500.00'),
            Decimal('400.00'),
            Decimal('300.00'),
            Decimal('200.00'),
            Decimal('100.00'),
        ]
        for index, amount in enumerate(amounts):
            self._purchase(
                months_back=1,
                amount=amount,
                category=self.create_category(
                    self.user,
                    f'Категория {index}',
                ),
            )

        trend = self._trend()

        self.assertEqual(len(trend['labels']), 3)
        self.assertEqual(len(set(trend['labels'])), 3)
        self.assertEqual(
            [series['label'] for series in trend['series']],
            [
                'Категория 0',
                'Категория 1',
                'Категория 2',
                'Категория 3',
                'Категория 4',
                'Остальные',
            ],
        )
        self.assertEqual(trend['series'][0]['values'], [0.0, 600.0, 0.0])
        self.assertEqual(trend['series'][-1]['values'], [0.0, 100.0, 0.0])
        self.assertEqual(
            [series['aggregate'] for series in trend['series']],
            [False, False, False, False, False, True],
        )

    def test_fewer_categories_have_no_rest_series(self) -> None:
        self._purchase(
            months_back=1,
            amount=Decimal('100.00'),
            category=self.create_category(self.user, 'Продукты'),
        )

        trend = self._trend()

        self.assertEqual(
            [series['label'] for series in trend['series']],
            ['Продукты'],
        )

    def test_trend_follows_the_selected_category(self) -> None:
        food = self.create_category(self.user, 'Продукты')
        self._purchase(months_back=2, amount=Decimal('100.00'), category=food)
        self._purchase(
            months_back=1,
            amount=Decimal('300.00'),
            category=self.create_category(self.user, 'Техника'),
        )
        self._purchase(months_back=1, amount=Decimal('40.00'))

        food_trend = self._trend(category_key=str(food.pk))
        uncategorized_trend = self._trend(category_key=UNCATEGORIZED_KEY)

        self.assertEqual(
            [series['label'] for series in food_trend['series']],
            ['Продукты'],
        )
        self.assertEqual(
            food_trend['series'][0]['values'],
            [100.0, 0.0, 0.0],
        )
        self.assertEqual(
            [series['label'] for series in uncategorized_trend['series']],
            ['Без категории'],
        )
        self.assertEqual(
            uncategorized_trend['series'][0]['values'],
            [0.0, 40.0, 0.0],
        )

    def test_trend_subtracts_returns_and_drops_sales(self) -> None:
        food = self.create_category(self.user, 'Продукты')
        self._purchase(months_back=1, amount=Decimal('1000.00'), category=food)
        self._purchase(
            months_back=0,
            amount=Decimal('300.00'),
            category=food,
            operation_type=OPERATION_RETURN,
        )
        self._purchase(
            months_back=0,
            amount=Decimal('5000.00'),
            category=food,
            operation_type=3,
        )

        trend = self._trend()

        self.assertEqual(
            [series['label'] for series in trend['series']],
            ['Продукты'],
        )
        self.assertEqual(trend['series'][0]['values'], [0.0, 1000.0, -300.0])

    def test_trend_respects_account_and_seller_filters(self) -> None:
        food = self.create_category(self.user, 'Продукты')
        other_account = self.create_account(self.user, name='Второй')
        other_seller = self.create_seller(self.user, 'Другой магазин')
        self._purchase(months_back=1, amount=Decimal('100.00'), category=food)
        self._purchase(
            months_back=1,
            amount=Decimal('200.00'),
            category=food,
            account=other_account,
        )
        self._purchase(
            months_back=1,
            amount=Decimal('400.00'),
            category=food,
            seller=other_seller,
        )

        by_account = self._trend(account_id=other_account.pk)
        by_seller = self._trend(seller_id=other_seller.pk)

        self.assertEqual(by_account['series'][0]['values'], [0.0, 200.0, 0.0])
        self.assertEqual(by_seller['series'][0]['values'], [0.0, 400.0, 0.0])

    def test_december_of_the_last_calendar_year_has_an_axis(self) -> None:
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Последний месяц',
                    amount=Decimal('500.00'),
                ),
            ],
            date=datetime(
                9999,
                12,
                15,
                12,
                tzinfo=timezone.get_current_timezone(),
            ),
        )

        trend = self._trend(
            period=PERIOD_RANGE,
            date_from=date(9999, 12, 1),
            date_to=date(9999, 12, 31),
        )

        self.assertEqual(len(trend['labels']), 1)
        self.assertEqual(
            [series['label'] for series in trend['series']],
            ['Без категории'],
        )
        self.assertEqual(trend['series'][0]['values'], [500.0])

    def test_custom_range_keeps_its_empty_edge_months(self) -> None:
        food = self.create_category(self.user, 'Продукты')
        self._purchase(months_back=3, amount=Decimal('100.00'), category=food)
        self._purchase(
            months_back=1,
            amount=Decimal('300.00'),
            category=self.create_category(self.user, 'Техника'),
        )
        range_filters = {
            'period': PERIOD_RANGE,
            'date_from': self.today.replace(day=1) - relativedelta(months=4),
            'date_to': self.today,
        }

        whole = self._trend(**range_filters)
        food_only = self._trend(**range_filters, category_key=str(food.pk))

        self.assertEqual(len(whole['labels']), 5)
        self.assertEqual(food_only['labels'], whole['labels'])
        self.assertEqual(
            food_only['series'][0]['values'],
            [0.0, 100.0, 0.0, 0.0, 0.0],
        )

    def test_all_time_axis_spans_the_months_with_receipts(self) -> None:
        food = self.create_category(self.user, 'Продукты')
        self._purchase(months_back=3, amount=Decimal('100.00'), category=food)
        self._purchase(months_back=1, amount=Decimal('200.00'), category=food)

        trend = self._trend(period=PERIOD_ALL)

        self.assertEqual(len(trend['labels']), 3)
        self.assertEqual(trend['series'][0]['values'], [100.0, 0.0, 200.0])

    def test_screen_without_receipts_has_no_trend(self) -> None:
        trend = self._trend()

        self.assertEqual(trend['labels'], [])
        self.assertEqual(trend['series'], [])


class ReceiptAnalyticsViewTest(
    ReceiptAnalyticsFixtureMixin,
    TestCase,
):
    """HTTP behaviour of the analytics screen and its HTMX partial."""

    user: ClassVar[User]
    account: ClassVar[Account]
    seller: ClassVar[Seller]
    food: ClassVar[ProductCategory]
    today: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cls.create_user('analytics-view-owner')
        cls.account = cls.create_account(cls.user)
        cls.seller = cls.create_seller(cls.user)
        ProductCategory.objects.filter(user=cls.user).delete()
        cls.food = cls.create_category(cls.user, 'Продукты')
        cls.today = timezone.localdate()
        cls._create_purchase()
        cls._create_return()
        cls._create_sale()

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.url = reverse('receipts:analytics')

    @classmethod
    def _create_purchase(cls) -> None:
        product = cls.create_product(
            cls.user,
            name='Хлеб',
            amount=Decimal('1000.00'),
            category=cls.food,
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[product],
            seller=cls.seller,
        )

    @classmethod
    def _create_return(cls) -> None:
        product = cls.create_product(
            cls.user,
            name='Хлеб',
            amount=Decimal('200.00'),
            category=cls.food,
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[product],
            operation_type=OPERATION_RETURN,
        )

    @classmethod
    def _create_sale(cls) -> None:
        product = cls.create_product(
            cls.user,
            name='Телевизор',
            amount=Decimal('5000.00'),
            category=cls.food,
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[product],
            operation_type=3,
        )

    def test_screen_opens_with_default_six_month_period(self) -> None:
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['filters'].period, '6')
        self.assertContains(response, 'Аналитика чеков')
        self.assertContains(response, 'value="6"')
        self.assertContains(response, 'checked')
        self.assertEqual(
            response.context['overview']['kpis']['net_spend'],
            Decimal('800.00'),
        )
        self.assertContains(response, '800.00')
        self.assertNotContains(response, '5 000.00')

    def test_htmx_request_returns_content_partial_only(self) -> None:
        response = self.client.get(self.url, HTTP_HX_REQUEST='true')

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'id="receipt-analytics-content"')
        self.assertContains(response, 'id="receipt-analytics-results"')
        self.assertContains(response, 'id="receipt-analytics-account"')
        self.assertContains(response, 'id="receiptAnalyticsTrendChart"')
        self.assertContains(response, 'id="receipt-analytics-trend-data"')
        self.assertNotContains(response, '<html')

    def test_calendar_end_range_does_not_fail(self) -> None:
        response = self.client.get(
            self.url,
            {
                'period': PERIOD_RANGE,
                'date_from': '9999-12-01',
                'date_to': '9999-12-31',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['overview']['trend']['series'], [])

    def test_trend_shows_the_monthly_series_of_the_screen(self) -> None:
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            [
                series['label']
                for series in response.context['overview']['trend']['series']
            ],
            ['Продукты'],
        )
        self.assertContains(response, 'Динамика по месяцам')

    def test_screen_shows_top_blocks_and_product_drilldown_hook(self) -> None:
        response = self.client.get(reverse('receipts:analytics'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Топ магазинов')
        self.assertContains(response, 'Топ товаров')
        self.assertContains(response, 'Часто покупаемое')
        self.assertContains(
            response,
            'id="receipt-analytics-product-drilldown"',
        )
        html = unescape(response.content.decode())
        product_links = re.findall(
            r'hx-get="([^"]*analytics/product/[^"]*)"',
            html,
        )
        self.assertTrue(product_links)
        self.assertTrue(
            any('product=' in link for link in product_links),
        )
        self.assertIn(
            'hx-sync="#receipt-analytics-product-drilldown:replace"',
            html,
        )

    def test_top_sellers_block_keeps_a_seller_without_product_lines(
        self,
    ) -> None:
        empty_shop = self.create_seller(self.user, 'Киоск')
        self.create_receipt(self.user, self.account, seller=empty_shop)

        response = self.client.get(
            self.url,
            {'seller': str(empty_shop.pk)},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            [
                row['seller_name']
                for row in response.context['overview']['top_sellers']
            ],
            ['Киоск'],
        )
        self.assertContains(response, 'Топ магазинов')
        self.assertContains(response, 'Киоск')
        self.assertNotContains(response, 'Часто покупаемое')

    def test_top_blocks_follow_the_active_filters(self) -> None:
        second_account = self.create_account(self.user, name='Второй')
        self.create_receipt(
            self.user,
            second_account,
            products=[
                self.create_product(
                    self.user,
                    name='Кефир',
                    amount=Decimal('120.00'),
                    category=self.food,
                ),
            ],
        )

        response = self.client.get(
            reverse('receipts:analytics'),
            {'account': str(second_account.pk)},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        overview = response.context['overview']
        self.assertEqual(
            [row['product_name'] for row in overview['top_products']],
            ['Кефир'],
        )
        self.assertEqual(
            [row['product_name'] for row in overview['frequent_products']],
            ['Кефир'],
        )
        self.assertNotContains(response, 'Хлеб')

    def test_history_restore_returns_the_full_page(self) -> None:
        response = self.client.get(
            self.url,
            HTTP_HX_REQUEST='true',
            HTTP_HX_HISTORY_RESTORE_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, '<html')
        self.assertContains(response, 'id="receipt-analytics-content"')

    def test_financial_content_is_excluded_from_history_cache(self) -> None:
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'hx-history="false"')

    def test_invalid_filter_parameters_do_not_fail(self) -> None:
        response = self.client.get(
            self.url,
            {
                'account': '\u00b2',
                'seller': '\u00b2',
                'category': '\u00b2',
                'group_id': '\u00b2',
                'period': '\u00b2',
                'date_from': 'not-a-date',
                'date_to': '',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['filters'].period, '6')
        self.assertEqual(response.context['filters'].group_id, 'my')
        self.assertIsNone(response.context['filters'].account_id)
        self.assertEqual(
            response.context['overview']['kpis']['net_spend'],
            Decimal('800.00'),
        )

    def test_earliest_date_range_does_not_overflow(self) -> None:
        response = self.client.get(
            self.url,
            {
                'period': 'range',
                'date_from': '0001-01-01',
                'date_to': '0001-01-01',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertFalse(response.context['overview']['has_data'])

    def test_selection_unavailable_in_new_currency_is_cleared(self) -> None:
        euro_account = self.create_account(
            self.user,
            name='Евро',
            currency='EUR',
        )
        self.create_receipt(
            self.user,
            euro_account,
            products=[
                self.create_product(
                    self.user,
                    name='Сыр',
                    amount=Decimal('700.00'),
                    category=self.food,
                ),
            ],
        )

        response = self.client.get(
            self.url,
            {'currency': 'EUR', 'account': str(self.account.pk)},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertIsNone(response.context['filters'].account_id)
        self.assertEqual(
            response.context['overview']['kpis']['net_spend'],
            Decimal('700.00'),
        )

    def test_negative_previous_base_shows_money_delta(self) -> None:
        product_current = self.create_product(
            self.user,
            name='Хлеб',
            amount=Decimal('100.00'),
            category=self.food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[product_current],
            date=timezone.now() - timedelta(days=5),
        )
        product_previous = self.create_product(
            self.user,
            name='Хлеб',
            amount=Decimal('100.00'),
            category=self.food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[product_previous],
            date=timezone.now() - timedelta(days=40),
        )
        product_refund = self.create_product(
            self.user,
            name='Хлеб',
            amount=Decimal('300.00'),
            category=self.food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[product_refund],
            operation_type=OPERATION_RETURN,
            date=timezone.now() - timedelta(days=41),
        )

        response = self.client.get(
            self.url,
            {
                'period': 'range',
                'date_from': (self.today - timedelta(days=29)).isoformat(),
                'date_to': self.today.isoformat(),
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        row = response.context['overview']['categories'][0]
        self.assertEqual(row['total'], Decimal('900.00'))
        self.assertEqual(row['delta_amount'], Decimal('1100.00'))
        self.assertIsNone(row['delta_percent'])
        self.assertContains(response, '1 100.00')

    def test_seller_search_is_excluded_from_auto_apply(self) -> None:
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        html = unescape(response.content.decode())
        self.assertIn('id="receipt-analytics-seller-search"', html)
        form_tag = re.search(
            r'<form[^>]*id="receipt-analytics-filters"[^>]*>',
            html,
        )
        self.assertIsNotNone(form_tag)
        if form_tag is None:
            self.fail('Фильтры аналитики не отрисовались')
        trigger = re.search(r'hx-trigger="([^"]*)"', form_tag.group(0))
        self.assertIsNotNone(trigger)
        if trigger is None:
            self.fail('У формы фильтров нет hx-trigger')
        self.assertEqual(trigger.group(1).strip(), 'submit')
        self.assertNotIn('change', trigger.group(1))

    def test_currency_links_use_normalized_filters(self) -> None:
        euro_account = self.create_account(
            self.user,
            name='Евро',
            currency='EUR',
        )
        self.create_receipt(
            self.user,
            euro_account,
            products=[
                self.create_product(
                    self.user,
                    name='Сыр',
                    amount=Decimal('700.00'),
                    category=self.food,
                ),
            ],
        )

        response = self.client.get(
            self.url,
            {'currency': 'EUR', 'account': str(self.account.pk)},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotIn('account=', response.context['canonical_url'])
        self.assertIn('currency=EUR', response.context['canonical_url'])
        html = unescape(response.content.decode())
        rub_links = re.findall(r'href="([^"]*currency=RUB[^"]*)"', html)
        self.assertTrue(rub_links)
        for link in rub_links:
            self.assertNotIn('account=', link)

    def test_htmx_response_pushes_canonical_url(self) -> None:
        euro_account = self.create_account(
            self.user,
            name='Евро',
            currency='EUR',
        )
        self.create_receipt(
            self.user,
            euro_account,
            products=[
                self.create_product(
                    self.user,
                    name='Сыр',
                    amount=Decimal('700.00'),
                    category=self.food,
                ),
            ],
        )

        response = self.client.get(
            self.url,
            {'currency': 'EUR', 'account': str(self.account.pk)},
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        pushed_url = response['HX-Push-Url']
        self.assertEqual(pushed_url, response.context['canonical_url'])
        self.assertIn('currency=EUR', pushed_url)
        self.assertNotIn('account=', pushed_url)

    def test_filters_are_reflected_in_the_results(self) -> None:
        other_account = self.create_account(self.user, name='Второй')
        product = self.create_product(
            self.user,
            name='Сыр',
            amount=Decimal('300.00'),
            category=self.food,
        )
        self.create_receipt(
            self.user,
            other_account,
            products=[product],
        )

        response = self.client.get(self.url, {'account': other_account.pk})

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            response.context['overview']['kpis']['net_spend'],
            Decimal('300.00'),
        )

    def test_screen_shows_reset_and_filter_controls(self) -> None:
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'hx-push-url="true"')
        self.assertContains(
            response,
            'hx-target="#receipt-analytics-content"',
        )
        self.assertContains(response, 'Сбросить')

    def test_filters_open_collapsed_behind_a_named_bar(self) -> None:
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        html = unescape(response.content.decode())
        disclosure = re.search(r'<details[^>]*>', html)
        self.assertIsNotNone(disclosure)
        if disclosure is None:
            self.fail('Панель фильтров не отрисовалась')
        self.assertIn('receipts-analytics-disclosure', disclosure.group(0))
        self.assertNotIn(' open', disclosure.group(0))
        self.assertIn(
            'receipts-analytics-filter-bar',
            html,
            'у свёрнутой панели нет компактной полосы',
        )

    def test_bar_names_the_scope_and_the_period(self) -> None:
        response = self.client.get(self.url)

        self.assertEqual(
            response.context['active_filter_chips'],
            [
                {'label': 'Область чтения', 'value': 'Мои'},
                {'label': 'Период', 'value': '6 месяцев'},
            ],
        )

    def test_bar_adds_chips_only_for_narrowing_filters(self) -> None:
        response = self.client.get(
            self.url,
            {
                'account': str(self.account.pk),
                'seller': str(self.seller.pk),
                'category': UNCATEGORIZED_KEY,
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            [
                {'label': chip['label'], 'value': chip['value']}
                for chip in response.context['active_filter_chips'][2:]
            ],
            [
                {'label': 'Счёт', 'value': self.account.name_account},
                {'label': 'Продавец', 'value': self.seller.name_seller},
                {'label': 'Категория товара', 'value': 'Без категории'},
            ],
        )

    def test_bar_shows_the_bounds_of_a_custom_range(self) -> None:
        response = self.client.get(
            self.url,
            {
                'period': PERIOD_RANGE,
                'date_from': '2026-01-01',
                'date_to': '2026-03-31',
            },
        )

        self.assertEqual(
            response.context['active_filter_chips'][1]['value'],
            '01.01.2026 — 31.03.2026',
        )

    def test_bar_names_a_half_filled_range_by_its_bound(self) -> None:
        response = self.client.get(
            self.url,
            {'period': PERIOD_RANGE, 'date_from': '2026-01-01'},
        )

        self.assertEqual(
            response.context['active_filter_chips'][1]['value'],
            'С 01.01.2026',
        )

        response = self.client.get(
            self.url,
            {'period': PERIOD_RANGE, 'date_to': '2026-03-31'},
        )

        self.assertEqual(
            response.context['active_filter_chips'][1]['value'],
            'По 31.03.2026',
        )

    def test_date_fields_use_the_project_date_widget(self) -> None:
        response = self.client.get(self.url)

        html = unescape(response.content.decode())
        for field_id in ('id_date_from', 'id_date_to'):
            field = re.search(rf'<input id="{field_id}"[^>]*>', html)
            self.assertIsNotNone(field, f'поле {field_id} не отрисовалось')
            if field is None:
                self.fail(f'поле {field_id} не отрисовалось')
            self.assertIn('data-flatpickr', field.group(0))

    def test_currency_block_is_hidden_with_a_single_currency(self) -> None:
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotContains(response, 'Валюта аналитики')

    def test_currency_block_appears_with_a_second_currency(self) -> None:
        self.create_account(self.user, name='Евро', currency='EUR')

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Валюта аналитики')

    def test_analytics_labels_follow_the_active_language(self) -> None:
        with translation.override('en'):
            response = self.client.get(
                self.url,
                headers={'accept-language': 'en'},
            )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Filters')
        self.assertContains(response, 'Product category')
        self.assertContains(response, 'Apply')
        self.assertContains(response, 'Reset')
        self.assertNotContains(response, 'Применить')
        self.assertNotContains(response, 'Область чтения')
        self.assertNotContains(response, 'Фильтры')

    def test_other_users_receipts_are_hidden(self) -> None:
        outsider = self.create_user('analytics-view-outsider')
        outsider_account = self.create_account(outsider, name='Чужой счёт')
        self.create_receipt(
            outsider,
            outsider_account,
            products=[
                self.create_product(
                    outsider,
                    name='Чужой хлеб',
                    amount=Decimal('9000.00'),
                ),
            ],
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            response.context['overview']['kpis']['net_spend'],
            Decimal('800.00'),
        )
        self.assertNotContains(response, '9 000.00')

    def test_screen_shows_empty_state_without_data(self) -> None:
        response = self.client.get(
            self.url,
            {
                'period': 'range',
                'date_from': '2001-01-01',
                'date_to': '2001-01-31',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertFalse(response.context['overview']['has_data'])
        self.assertContains(response, 'Нет данных за выбранный период')

    def test_login_is_required(self) -> None:
        self.client.logout()

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, constants.REDIRECTS)

    def test_query_count_does_not_grow_with_categories(self) -> None:
        with CaptureQueriesContext(connection) as few_categories:
            self.client.get(self.url)
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name=f'Товар {index}',
                    amount=Decimal('10.00'),
                    category=self.create_category(
                        self.user,
                        f'Категория {index}',
                    ),
                )
                for index in range(5)
            ],
        )

        with CaptureQueriesContext(connection) as many_categories:
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(len(response.context['overview']['categories']), 6)
        self.assertEqual(len(many_categories), len(few_categories))


class ReceiptAnalyticsCategoryDrilldownTest(
    ReceiptAnalyticsFixtureMixin,
    TestCase,
):
    """Drill-down of one product category: its products and its shops."""

    user: ClassVar[User]
    account: ClassVar[Account]
    shop: ClassVar[Seller]
    market: ClassVar[Seller]
    food: ClassVar[ProductCategory]
    today: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cls.create_user('drilldown-owner')
        cls.account = cls.create_account(cls.user)
        cls.shop = cls.create_seller(cls.user, 'Пятёрочка')
        cls.market = cls.create_seller(cls.user, 'Магнит')
        cls.food = cls.create_category(cls.user, 'Продукты')
        cls.today = timezone.localdate()
        cls._create_shop_purchase()
        cls._create_shop_return()
        cls._create_market_purchase()
        cls._create_uncategorized_purchase()

    def setUp(self) -> None:
        self.service = (
            ApplicationContainer().receipts.receipt_analytics_service()
        )

    @classmethod
    def _create_shop_purchase(cls) -> None:
        milk = cls.create_product(
            cls.user,
            name='Молоко',
            amount=Decimal('200.00'),
            category=cls.food,
            quantity=Decimal('2.00'),
        )
        bread = cls.create_product(
            cls.user,
            name='Хлеб',
            amount=Decimal('100.00'),
            category=cls.food,
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[milk, bread],
            seller=cls.shop,
        )

    @classmethod
    def _create_shop_return(cls) -> None:
        milk = cls.create_product(
            cls.user,
            name='Молоко',
            amount=Decimal('50.00'),
            category=cls.food,
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[milk],
            operation_type=OPERATION_RETURN,
            seller=cls.shop,
        )

    @classmethod
    def _create_market_purchase(cls) -> None:
        cheese = cls.create_product(
            cls.user,
            name='Сыр',
            amount=Decimal('600.00'),
            category=cls.food,
            quantity=Decimal('2.00'),
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[cheese],
            seller=cls.market,
        )

    @classmethod
    def _create_uncategorized_purchase(cls) -> None:
        napkins = cls.create_product(
            cls.user,
            name='Салфетки',
            amount=Decimal('300.00'),
        )
        cls.create_receipt(cls.user, cls.account, products=[napkins])

    def _filters(self, **overrides: object) -> ReceiptAnalyticsFilters:
        values: dict[str, object] = {
            'period': constants.SIX,
            'currency': 'RUB',
            'group_id': 'my',
        }
        values.update(overrides)
        return ReceiptAnalyticsFilters(**values)  # type: ignore[arg-type]

    def _share(self, row: ReceiptAnalyticsSellerRowDict) -> float:
        share = row['share_percent']
        if share is None:
            self.fail('Доля магазина в категории не рассчитана')
        return share

    def _drilldown(
        self,
        category_key: str,
        **overrides: object,
    ) -> ReceiptAnalyticsCategoryDrilldownDict:
        return cast(
            'ReceiptAnalyticsCategoryDrilldownDict',
            self.service.get_category_drilldown(
                user=self.user,
                filters=self._filters(**overrides),
                category_key=category_key,
            ),
        )

    def test_products_net_returns_quantity_and_average_price(self) -> None:
        drilldown = self._drilldown(str(self.food.pk))

        self.assertEqual(drilldown['category_key'], str(self.food.pk))
        self.assertEqual(drilldown['name'], 'Продукты')
        self.assertEqual(drilldown['total'], Decimal('850.00'))
        self.assertEqual(drilldown['items_count'], 4)
        self.assertEqual(drilldown['receipts_count'], 3)
        self.assertTrue(drilldown['has_data'])
        self.assertEqual(
            [row['product_name'] for row in drilldown['products']],
            ['Сыр', 'Молоко', 'Хлеб'],
        )
        self.assertEqual(
            [row['total'] for row in drilldown['products']],
            [Decimal('600.00'), Decimal('150.00'), Decimal('100.00')],
        )
        self.assertEqual(
            [row['quantity'] for row in drilldown['products']],
            [Decimal('2.00'), Decimal('1.00'), Decimal('1.00')],
        )
        self.assertEqual(
            [row['average_price'] for row in drilldown['products']],
            [Decimal('300.00'), Decimal('150.00'), Decimal('100.00')],
        )

    def test_drilldown_carries_the_category_monthly_trend(self) -> None:
        drilldown = self._drilldown(str(self.food.pk))

        self.assertEqual(
            [series['label'] for series in drilldown['trend']['series']],
            ['Продукты'],
        )
        self.assertEqual(len(drilldown['trend']['labels']), 6)
        self.assertAlmostEqual(
            sum(drilldown['trend']['series'][0]['values']),
            850.0,
        )

    def test_sellers_show_receipts_and_share_inside_the_category(self) -> None:
        sellers = self._drilldown(str(self.food.pk))['sellers']

        self.assertEqual(
            [row['seller_name'] for row in sellers],
            ['Магнит', 'Пятёрочка'],
        )
        self.assertEqual(
            [row['total'] for row in sellers],
            [Decimal('600.00'), Decimal('250.00')],
        )
        self.assertEqual(
            [row['receipts_count'] for row in sellers],
            [1, 2],
        )
        self.assertAlmostEqual(self._share(sellers[0]), 70.588, places=2)
        self.assertAlmostEqual(self._share(sellers[1]), 29.411, places=2)

    def test_uncategorized_category_has_its_own_drilldown(self) -> None:
        drilldown = self._drilldown(UNCATEGORIZED_KEY)

        self.assertEqual(drilldown['name'], 'Без категории')
        self.assertEqual(
            [row['product_name'] for row in drilldown['products']],
            ['Салфетки'],
        )
        self.assertEqual(drilldown['total'], Decimal('300.00'))
        self.assertEqual(drilldown['receipts_count'], 1)
        self.assertEqual(
            [row['seller_name'] for row in drilldown['sellers']],
            ['Без продавца'],
        )
        self.assertEqual(self._share(drilldown['sellers'][0]), 100.0)

    def test_drilldown_uses_the_screen_filters(self) -> None:
        other_account = self.create_account(self.user, name='Второй')
        self.create_receipt(
            self.user,
            other_account,
            products=[
                self.create_product(
                    self.user,
                    name='Кефир',
                    amount=Decimal('120.00'),
                    category=self.food,
                ),
            ],
            seller=self.market,
        )

        by_account = self._drilldown(
            str(self.food.pk),
            account_id=other_account.pk,
        )
        self.assertEqual(
            [row['product_name'] for row in by_account['products']],
            ['Кефир'],
        )
        self.assertEqual(by_account['total'], Decimal('120.00'))

        own_account = self._drilldown(
            str(self.food.pk),
            account_id=self.account.pk,
        )
        self.assertNotIn(
            'Кефир',
            [row['product_name'] for row in own_account['products']],
        )

        by_seller = self._drilldown(str(self.food.pk), seller_id=self.market.pk)
        self.assertEqual(
            [row['product_name'] for row in by_seller['products']],
            ['Сыр', 'Кефир'],
        )

    def test_drilldown_respects_currency_and_period(self) -> None:
        euro_account = self.create_account(
            self.user,
            name='Евро',
            currency='EUR',
        )
        self.create_receipt(
            self.user,
            euro_account,
            products=[
                self.create_product(
                    self.user,
                    name='Оливки',
                    amount=Decimal('90.00'),
                    category=self.food,
                ),
            ],
            seller=self.shop,
        )

        euro = self._drilldown(str(self.food.pk), currency='EUR')
        self.assertEqual(
            [row['product_name'] for row in euro['products']],
            ['Оливки'],
        )
        self.assertEqual(euro['total'], Decimal('90.00'))

        empty_period = self._drilldown(
            str(self.food.pk),
            period=PERIOD_RANGE,
            date_from=self.today.replace(year=2001, month=1, day=1),
            date_to=self.today.replace(year=2001, month=1, day=31),
        )
        self.assertFalse(empty_period['has_data'])
        self.assertEqual(empty_period['products'], [])
        self.assertEqual(empty_period['sellers'], [])

    def test_category_outside_the_scope_is_empty(self) -> None:
        outsider = self.create_user('drilldown-outsider')
        outsider_category = self.create_category(outsider, 'Чужая категория')

        drilldown = self._drilldown(str(outsider_category.pk))

        self.assertFalse(drilldown['has_data'])
        self.assertEqual(drilldown['name'], '')
        self.assertEqual(drilldown['products'], [])
        self.assertEqual(drilldown['sellers'], [])

    def test_invalid_category_keys_do_not_fail(self) -> None:
        for category_key in ('', '\u00b2', 'нет', '999999'):
            with self.subTest(category_key=category_key):
                drilldown = self._drilldown(category_key)
                self.assertFalse(drilldown['has_data'])
                self.assertEqual(drilldown['products'], [])

    def test_shop_shares_are_of_the_category_net_the_panel_shows(self) -> None:
        mixed = self.create_category(self.user, 'Смешанное')
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Мясо',
                    amount=Decimal('100.00'),
                    category=mixed,
                ),
            ],
            seller=self.shop,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Мясо',
                    amount=Decimal('40.00'),
                    category=mixed,
                ),
            ],
            operation_type=OPERATION_RETURN,
            seller=self.market,
        )

        drilldown = self._drilldown(str(mixed.pk))

        self.assertEqual(drilldown['total'], Decimal('60.00'))
        shares = {
            row['seller_name']: self._share(row) for row in drilldown['sellers']
        }
        self.assertAlmostEqual(shares['Пятёрочка'], 166.667, places=2)
        self.assertAlmostEqual(shares['Магнит'], -66.667, places=2)
        self.assertAlmostEqual(sum(shares.values()), 100.0, places=2)

    def test_category_without_positive_totals_keeps_products(self) -> None:
        refunds = self.create_category(self.user, 'Возвраты')
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Мясо',
                    amount=Decimal('100.00'),
                    category=refunds,
                ),
            ],
            seller=self.shop,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Мясо',
                    amount=Decimal('300.00'),
                    category=refunds,
                    quantity=Decimal('3.00'),
                ),
            ],
            operation_type=OPERATION_RETURN,
            seller=self.shop,
        )

        drilldown = self._drilldown(str(refunds.pk))

        self.assertEqual(drilldown['total'], Decimal('-200.00'))
        product = drilldown['products'][0]
        self.assertEqual(product['total'], Decimal('-200.00'))
        self.assertEqual(product['quantity'], Decimal('-2.00'))
        self.assertEqual(product['average_price'], Decimal('100.00'))
        self.assertIsNone(drilldown['sellers'][0]['share_percent'])

    def test_product_with_cancelled_quantity_has_no_average_price(self) -> None:
        cancelled = self.create_category(self.user, 'Отменённое')
        for operation_type in (OPERATION_PURCHASE, OPERATION_RETURN):
            self.create_receipt(
                self.user,
                self.account,
                products=[
                    self.create_product(
                        self.user,
                        name='Сыр',
                        amount=Decimal('90.00'),
                        category=cancelled,
                    ),
                ],
                operation_type=operation_type,
                seller=self.shop,
            )

        product = self._drilldown(str(cancelled.pk))['products'][0]

        self.assertEqual(product['quantity'], Decimal('0.00'))
        self.assertEqual(product['total'], Decimal('0.00'))
        self.assertIsNone(product['average_price'])

    def test_family_scope_includes_member_receipts(self) -> None:
        group = Group.objects.create(name='Семья')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        member = self.create_user('drilldown-member')
        FamilyGroupMembership.objects.create(
            group=group,
            user=member,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        member_category = self.create_category(member, 'Продукты')
        self.create_receipt(
            member,
            self.create_account(member, name='Счёт члена'),
            products=[
                self.create_product(
                    member,
                    name='Рыба',
                    amount=Decimal('400.00'),
                    category=member_category,
                ),
            ],
        )

        own_scope = self._drilldown(str(self.food.pk))
        self.assertNotIn(
            'Рыба',
            [row['product_name'] for row in own_scope['products']],
        )

        family_scope = self._drilldown(
            str(self.food.pk),
            group_id=str(group.pk),
        )
        self.assertIn(
            'Рыба',
            [row['product_name'] for row in family_scope['products']],
        )
        self.assertEqual(family_scope['total'], Decimal('1250.00'))


class ReceiptAnalyticsCategoryDrilldownViewTest(
    ReceiptAnalyticsFixtureMixin,
    TestCase,
):
    """HTTP behaviour of the HTMX category drill-down fragment."""

    user: ClassVar[User]
    account: ClassVar[Account]
    shop: ClassVar[Seller]
    food: ClassVar[ProductCategory]
    today: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cls.create_user('drilldown-view-owner')
        cls.account = cls.create_account(cls.user)
        cls.shop = cls.create_seller(cls.user, 'Пятёрочка')
        cls.food = cls.create_category(cls.user, 'Продукты')
        cls.today = timezone.localdate()
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[
                cls.create_product(
                    cls.user,
                    name='Молоко',
                    amount=Decimal('200.00'),
                    category=cls.food,
                    quantity=Decimal('2.00'),
                ),
            ],
            seller=cls.shop,
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[
                cls.create_product(
                    cls.user,
                    name='Молоко',
                    amount=Decimal('50.00'),
                    category=cls.food,
                ),
            ],
            operation_type=OPERATION_RETURN,
            seller=cls.shop,
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[
                cls.create_product(
                    cls.user,
                    name='Салфетки',
                    amount=Decimal('300.00'),
                ),
            ],
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.url = reverse('receipts:analytics_category')

    def test_drilldown_renders_products_and_sellers_sections(self) -> None:
        response = self.client.get(self.url, {'category': self.food.pk})

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['drilldown']['name'], 'Продукты')
        self.assertContains(response, 'Молоко')
        self.assertContains(response, 'Пятёрочка')
        self.assertContains(response, 'Товары')
        self.assertContains(response, 'По магазинам')
        self.assertContains(response, 'hx-history="false"')
        self.assertNotContains(response, '<html')

    def test_drilldown_carries_the_category_trend(self) -> None:
        response = self.client.get(self.url, {'category': self.food.pk})

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(
            response,
            'id="receipt-analytics-drilldown-trend-data"',
        )
        self.assertEqual(
            [
                series['label']
                for series in response.context['drilldown']['trend']['series']
            ],
            ['Продукты'],
        )

    def test_drilldown_applies_the_active_screen_filters(self) -> None:
        other_account = self.create_account(self.user, name='Второй')
        self.create_receipt(
            self.user,
            other_account,
            products=[
                self.create_product(
                    self.user,
                    name='Кефир',
                    amount=Decimal('120.00'),
                    category=self.food,
                ),
            ],
        )

        response = self.client.get(
            self.url,
            {
                'category': str(self.food.pk),
                'account': str(other_account.pk),
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Кефир')
        self.assertNotContains(response, 'Молоко')

    def test_drilldown_with_invalid_parameters_does_not_fail(self) -> None:
        response = self.client.get(
            self.url,
            {
                'category': '\u00b2',
                'account': '\u00b2',
                'seller': '\u00b2',
                'period': '\u00b2',
                'group_id': '\u00b2',
                'date_from': 'not-a-date',
                'date_to': '',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertFalse(response.context['drilldown']['has_data'])

    def test_drilldown_hides_data_of_other_users(self) -> None:
        outsider = self.create_user('drilldown-view-outsider')
        outsider_category = self.create_category(outsider, 'Чужая категория')
        self.create_receipt(
            outsider,
            self.create_account(outsider, name='Чужой счёт'),
            products=[
                self.create_product(
                    outsider,
                    name='Чужой хлеб',
                    amount=Decimal('9000.00'),
                    category=outsider_category,
                ),
            ],
        )

        response = self.client.get(
            self.url,
            {'category': str(outsider_category.pk)},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertFalse(response.context['drilldown']['has_data'])
        self.assertNotContains(response, 'Чужой хлеб')
        self.assertNotContains(response, '9 000.00')

    def test_drilldown_follows_the_requested_read_scope(self) -> None:
        group = Group.objects.create(name='Семья')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        member = self.create_user('drilldown-view-member')
        FamilyGroupMembership.objects.create(
            group=group,
            user=member,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        self.create_receipt(
            member,
            self.create_account(member, name='Счёт члена'),
            products=[
                self.create_product(
                    member,
                    name='Рыба',
                    amount=Decimal('400.00'),
                    category=self.create_category(member, 'Продукты'),
                ),
            ],
        )
        foreign_group = Group.objects.create(name='Чужая группа')

        own = self.client.get(
            self.url,
            {'category': str(self.food.pk), 'group_id': 'my'},
        )
        self.assertEqual(own.status_code, constants.SUCCESS_CODE)
        self.assertContains(own, 'Молоко')
        self.assertNotContains(own, 'Рыба')
        self.assertEqual(
            own.context['drilldown']['total'],
            Decimal('150.00'),
        )

        family = self.client.get(
            self.url,
            {'category': str(self.food.pk), 'group_id': str(group.pk)},
        )
        self.assertEqual(family.status_code, constants.SUCCESS_CODE)
        self.assertContains(family, 'Рыба')
        self.assertEqual(
            family.context['drilldown']['total'],
            Decimal('550.00'),
        )

        foreign = self.client.get(
            self.url,
            {'category': str(self.food.pk), 'group_id': str(foreign_group.pk)},
        )
        self.assertEqual(foreign.status_code, constants.SUCCESS_CODE)
        self.assertFalse(foreign.context['drilldown']['has_data'])
        self.assertNotContains(foreign, 'Рыба')
        self.assertNotContains(foreign, 'Молоко')

    def test_drilldown_requires_login(self) -> None:
        self.client.logout()

        response = self.client.get(self.url, {'category': self.food.pk})

        self.assertEqual(response.status_code, constants.REDIRECTS)

    def test_ranking_rows_and_donut_open_the_drilldown(self) -> None:
        response = self.client.get(reverse('receipts:analytics'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'id="receipt-analytics-drilldown"')
        html = unescape(response.content.decode())
        drilldown_links = re.findall(
            r'hx-get="([^"]*analytics/category/[^"]*)"',
            html,
        )
        self.assertTrue(drilldown_links)
        self.assertTrue(
            any(f'category={self.food.pk}' in link for link in drilldown_links),
        )
        self.assertIn('hx-sync="#receipt-analytics-drilldown:replace"', html)
        self.assertIn('aria-expanded="false"', html)
        self.assertIn('"keys"', html)

    def test_uncategorized_row_opens_its_drilldown(self) -> None:
        response = self.client.get(
            self.url,
            {'category': UNCATEGORIZED_KEY},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            response.context['drilldown']['name'],
            'Без категории',
        )
        self.assertContains(response, 'Салфетки')

    def test_query_count_does_not_grow_with_products(self) -> None:
        with CaptureQueriesContext(connection) as few_products:
            self.client.get(self.url, {'category': self.food.pk})
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name=f'Товар {index}',
                    amount=Decimal('10.00'),
                    category=self.food,
                )
                for index in range(8)
            ],
            seller=self.shop,
        )

        with CaptureQueriesContext(connection) as many_products:
            response = self.client.get(self.url, {'category': self.food.pk})

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            len(response.context['drilldown']['products']),
            9,
        )
        self.assertEqual(len(many_products), len(few_products))


class ReceiptAnalyticsTopBlocksTest(
    ReceiptAnalyticsFixtureMixin,
    TestCase,
):
    """Top shops, top products and the frequent-purchase ranking."""

    user: ClassVar[User]
    account: ClassVar[Account]
    shop: ClassVar[Seller]
    market: ClassVar[Seller]
    food: ClassVar[ProductCategory]
    today: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cls.create_user('top-blocks-owner')
        cls.account = cls.create_account(cls.user)
        cls.shop = cls.create_seller(cls.user, 'Пятёрочка')
        cls.market = cls.create_seller(cls.user, 'Магнит')
        cls.food = cls.create_category(cls.user, 'Продукты')
        cls.today = timezone.localdate()
        cls._create_shop_purchase()
        cls._create_shop_return()
        cls._create_market_purchase()
        cls._create_uncategorized_purchase()
        cls._create_sale()

    def setUp(self) -> None:
        self.service = (
            ApplicationContainer().receipts.receipt_analytics_service()
        )

    @classmethod
    def _create_shop_purchase(cls) -> None:
        milk = cls.create_product(
            cls.user,
            name='Молоко',
            amount=Decimal('200.00'),
            category=cls.food,
            quantity=Decimal('2.00'),
        )
        bread = cls.create_product(
            cls.user,
            name='Хлеб',
            amount=Decimal('100.00'),
            category=cls.food,
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[milk, bread],
            seller=cls.shop,
        )

    @classmethod
    def _create_shop_return(cls) -> None:
        milk = cls.create_product(
            cls.user,
            name='Молоко',
            amount=Decimal('50.00'),
            category=cls.food,
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[milk],
            operation_type=OPERATION_RETURN,
            seller=cls.shop,
        )

    @classmethod
    def _create_market_purchase(cls) -> None:
        cheese = cls.create_product(
            cls.user,
            name='Сыр',
            amount=Decimal('600.00'),
            category=cls.food,
            quantity=Decimal('2.00'),
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[cheese],
            seller=cls.market,
        )

    @classmethod
    def _create_uncategorized_purchase(cls) -> None:
        napkins = cls.create_product(
            cls.user,
            name='Салфетки',
            amount=Decimal('300.00'),
        )
        cls.create_receipt(cls.user, cls.account, products=[napkins])

    @classmethod
    def _create_sale(cls) -> None:
        television = cls.create_product(
            cls.user,
            name='Телевизор',
            amount=Decimal('5000.00'),
            category=cls.food,
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[television],
            operation_type=3,
            seller=cls.market,
        )

    def _filters(self, **overrides: object) -> ReceiptAnalyticsFilters:
        values: dict[str, object] = {
            'period': constants.SIX,
            'currency': 'RUB',
            'group_id': 'my',
        }
        values.update(overrides)
        return ReceiptAnalyticsFilters(**values)  # type: ignore[arg-type]

    def _overview(self, **overrides: object) -> ReceiptAnalyticsOverviewDict:
        return cast(
            'ReceiptAnalyticsOverviewDict',
            self.service.get_overview(
                user=self.user,
                filters=self._filters(**overrides),
            ),
        )

    def test_top_sellers_rank_net_spend_and_receipts(self) -> None:
        overview = self._overview()

        self.assertEqual(
            [
                (
                    row['seller_name'],
                    row['total'],
                    row['receipts_count'],
                )
                for row in overview['top_sellers']
            ],
            [
                ('Магнит', Decimal('600.00'), 1),
                ('Без продавца', Decimal('300.00'), 1),
                ('Пятёрочка', Decimal('250.00'), 2),
            ],
        )

    def test_top_products_rank_net_spend(self) -> None:
        overview = self._overview()

        self.assertEqual(
            [
                (row['product_name'], row['total'], row['quantity'])
                for row in overview['top_products']
            ],
            [
                ('Сыр', Decimal('600.00'), Decimal('2.00')),
                ('Салфетки', Decimal('300.00'), Decimal('1.00')),
                ('Молоко', Decimal('150.00'), Decimal('1.00')),
                ('Хлеб', Decimal('100.00'), Decimal('1.00')),
            ],
        )

    def test_frequent_products_rank_by_distinct_receipts(self) -> None:
        overview = self._overview()

        self.assertEqual(
            [
                (
                    row['product_name'],
                    row['receipts_count'],
                    row['total'],
                )
                for row in overview['frequent_products']
            ],
            [
                ('Молоко', 2, Decimal('150.00')),
                ('Сыр', 1, Decimal('600.00')),
                ('Салфетки', 1, Decimal('300.00')),
                ('Хлеб', 1, Decimal('100.00')),
            ],
        )

    def test_blocks_ignore_sales_and_winnings(self) -> None:
        overview = self._overview()

        self.assertNotIn(
            'Телевизор',
            [row['seller_name'] for row in overview['top_sellers']],
        )
        self.assertNotIn(
            'Телевизор',
            [row['product_name'] for row in overview['top_products']],
        )
        self.assertNotIn(
            'Телевизор',
            [row['product_name'] for row in overview['frequent_products']],
        )

    def test_blocks_respect_the_category_filter(self) -> None:
        overview = self._overview(category_key=str(self.food.pk))

        self.assertEqual(
            [
                (row['seller_name'], row['total'])
                for row in overview['top_sellers']
            ],
            [
                ('Магнит', Decimal('600.00')),
                ('Пятёрочка', Decimal('250.00')),
            ],
        )
        self.assertEqual(
            [row['product_name'] for row in overview['top_products']],
            ['Сыр', 'Молоко', 'Хлеб'],
        )
        self.assertEqual(
            [row['product_name'] for row in overview['frequent_products']],
            ['Молоко', 'Сыр', 'Хлеб'],
        )

    def test_blocks_respect_account_and_currency(self) -> None:
        second_account = self.create_account(self.user, name='Второй')
        self.create_receipt(
            self.user,
            second_account,
            products=[
                self.create_product(
                    self.user,
                    name='Кефир',
                    amount=Decimal('120.00'),
                    category=self.food,
                ),
            ],
        )
        foreign_account = self.create_account(
            self.user,
            name='Долларовый',
            currency='USD',
        )
        self.create_receipt(
            self.user,
            foreign_account,
            products=[
                self.create_product(
                    self.user,
                    name='Доллар',
                    amount=Decimal('9.00'),
                    category=self.food,
                ),
            ],
        )

        by_account = self._overview(account_id=second_account.pk)

        self.assertEqual(
            [row['product_name'] for row in by_account['top_products']],
            ['Кефир'],
        )
        self.assertEqual(
            [row['product_name'] for row in by_account['frequent_products']],
            ['Кефир'],
        )
        self.assertNotIn(
            'Доллар',
            [row['product_name'] for row in self._overview()['top_products']],
        )

    def test_top_sellers_count_receipts_without_product_lines(self) -> None:
        self.create_receipt(self.user, self.account, seller=self.shop)

        overview = self._overview()

        shop_row = next(
            row
            for row in overview['top_sellers']
            if row['seller_name'] == 'Пятёрочка'
        )
        self.assertEqual(shop_row['receipts_count'], 3)
        self.assertEqual(shop_row['total'], Decimal('250.00'))

    def test_top_sellers_keep_a_seller_without_product_lines(self) -> None:
        empty_shop = self.create_seller(self.user, 'Киоск')
        self.create_receipt(self.user, self.account, seller=empty_shop)
        self.create_receipt(self.user, self.account, seller=empty_shop)

        overview = self._overview()
        only_empty_shop = self._overview(seller_id=empty_shop.pk)

        rows = [
            row
            for row in overview['top_sellers']
            if row['seller_name'] == 'Киоск'
        ]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['total'], Decimal(0))
        self.assertEqual(rows[0]['receipts_count'], 2)
        self.assertEqual(
            [
                (
                    row['seller_name'],
                    row['total'],
                    row['receipts_count'],
                    row['share_percent'],
                )
                for row in only_empty_shop['top_sellers']
            ],
            [('Киоск', Decimal(0), 2, None)],
        )
        self.assertFalse(only_empty_shop['has_data'])

    def test_top_sellers_count_only_receipts_with_the_category_products(
        self,
    ) -> None:
        self.create_receipt(self.user, self.account, seller=self.shop)

        overview = self._overview(category_key=str(self.food.pk))

        shop_row = next(
            row
            for row in overview['top_sellers']
            if row['seller_name'] == 'Пятёрочка'
        )
        self.assertEqual(shop_row['receipts_count'], 2)

    def test_blocks_keep_the_top_ten(self) -> None:
        limit = constants.RECEIPT_ANALYTICS_TOP_LIMIT
        for index in range(limit + constants.TWO):
            self.create_receipt(
                self.user,
                self.account,
                products=[
                    self.create_product(
                        self.user,
                        name=f'Товар {index}',
                        amount=Decimal('1000.00') + Decimal(index),
                        category=self.food,
                    ),
                ],
                seller=self.create_seller(self.user, f'Магазин {index}'),
            )

        overview = self._overview()

        self.assertEqual(len(overview['top_products']), limit)
        self.assertEqual(len(overview['frequent_products']), limit)
        self.assertEqual(len(overview['top_sellers']), limit)


class ReceiptAnalyticsProductDrilldownTest(
    ReceiptAnalyticsFixtureMixin,
    TestCase,
):
    """Individual purchases of one product behind «Часто покупаемое»."""

    user: ClassVar[User]
    account: ClassVar[Account]
    shop: ClassVar[Seller]
    market: ClassVar[Seller]
    food: ClassVar[ProductCategory]
    today: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cls.create_user('product-drilldown-owner')
        cls.account = cls.create_account(cls.user)
        cls.shop = cls.create_seller(cls.user, 'Пятёрочка')
        cls.market = cls.create_seller(cls.user, 'Магнит')
        cls.food = cls.create_category(cls.user, 'Продукты')
        cls.today = timezone.localdate()
        cls._create_purchase()
        cls._create_return()
        cls._create_other_purchase()

    def setUp(self) -> None:
        self.service = (
            ApplicationContainer().receipts.receipt_analytics_service()
        )

    @classmethod
    def _create_purchase(cls) -> None:
        milk = cls.create_product(
            cls.user,
            name='Молоко',
            amount=Decimal('120.00'),
            category=cls.food,
            quantity=Decimal('2.00'),
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[milk],
            seller=cls.shop,
            date=timezone.now() - timedelta(days=10),
        )

    @classmethod
    def _create_return(cls) -> None:
        milk = cls.create_product(
            cls.user,
            name='Молоко',
            amount=Decimal('60.00'),
            category=cls.food,
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[milk],
            operation_type=OPERATION_RETURN,
            seller=cls.market,
            date=timezone.now() - timedelta(days=2),
        )

    @classmethod
    def _create_other_purchase(cls) -> None:
        bread = cls.create_product(
            cls.user,
            name='Хлеб',
            amount=Decimal('40.00'),
            category=cls.food,
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[bread],
            seller=cls.shop,
            date=timezone.now() - timedelta(days=5),
        )

    def _filters(self, **overrides: object) -> ReceiptAnalyticsFilters:
        values: dict[str, object] = {
            'period': constants.SIX,
            'currency': 'RUB',
            'group_id': 'my',
        }
        values.update(overrides)
        return ReceiptAnalyticsFilters(**values)  # type: ignore[arg-type]

    def _overview(self, **overrides: object) -> ReceiptAnalyticsOverviewDict:
        return cast(
            'ReceiptAnalyticsOverviewDict',
            self.service.get_overview(
                user=self.user,
                filters=self._filters(**overrides),
            ),
        )

    def _purchases(
        self,
        product_name: str = 'Молоко',
        *,
        page: int = constants.ONE,
        **overrides: object,
    ) -> ReceiptAnalyticsProductPurchasesDict:
        return cast(
            'ReceiptAnalyticsProductPurchasesDict',
            self.service.get_product_purchases(
                user=self.user,
                filters=self._filters(**overrides),
                product_name=product_name,
                page=page,
            ),
        )

    def test_purchases_are_listed_newest_first_with_their_sign(self) -> None:
        result = self._purchases()

        self.assertTrue(result['has_data'])
        self.assertEqual(result['product_name'], 'Молоко')
        self.assertEqual(
            [
                (
                    row['seller_name'],
                    row['price'],
                    row['quantity'],
                    row['total'],
                )
                for row in result['purchases']
            ],
            [
                (
                    'Магнит',
                    Decimal('60.00'),
                    Decimal('-1.00'),
                    Decimal('-60.00'),
                ),
                (
                    'Пятёрочка',
                    Decimal('120.00'),
                    Decimal('2.00'),
                    Decimal('120.00'),
                ),
            ],
        )

    def test_purchases_carry_the_receipt_date(self) -> None:
        purchases = self._purchases()['purchases']

        self.assertEqual(
            [
                timezone.localtime(row['purchased_at']).date()
                for row in purchases
            ],
            [self.today - timedelta(days=2), self.today - timedelta(days=10)],
        )

    def test_purchases_outside_the_period_are_hidden(self) -> None:
        old = self.create_product(
            self.user,
            name='Молоко',
            amount=Decimal('80.00'),
            category=self.food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[old],
            seller=self.shop,
            date=timezone.now() - timedelta(days=400),
        )

        self.assertEqual(len(self._purchases()['purchases']), 2)
        self.assertEqual(
            len(self._purchases(period=PERIOD_ALL)['purchases']),
            3,
        )

    def test_purchases_respect_account_seller_and_category_filters(
        self,
    ) -> None:
        other_account = self.create_account(self.user, name='Второй')

        self.assertEqual(
            [
                row['seller_name']
                for row in self._purchases(
                    seller_id=self.market.pk,
                )['purchases']
            ],
            ['Магнит'],
        )
        self.assertEqual(
            self._purchases(account_id=other_account.pk)['purchases'],
            [],
        )
        self.assertEqual(
            self._purchases(category_key=UNCATEGORIZED_KEY)['purchases'],
            [],
        )

    def test_unknown_or_empty_product_yields_nothing(self) -> None:
        for product_name in ('', '   ', 'Нет такого товара'):
            with self.subTest(product_name=product_name):
                self.assertFalse(self._purchases(product_name)['has_data'])

    def test_category_outside_the_scope_yields_nothing(self) -> None:
        outsider = self.create_user('product-drilldown-outsider')
        foreign_category = self.create_category(outsider, 'Чужая категория')

        self.assertEqual(
            self._purchases(
                category_key=str(foreign_category.pk),
            )['purchases'],
            [],
        )

    def test_purchases_are_paged_with_the_earlier_lines_kept(self) -> None:
        page_size = constants.RECEIPT_ANALYTICS_PURCHASES_LIMIT
        extra = constants.FIVE
        for index in range(page_size + extra):
            milk = self.create_product(
                self.user,
                name='Кефир',
                amount=Decimal('10.00') + Decimal(index),
                category=self.food,
            )
            self.create_receipt(
                self.user,
                self.account,
                products=[milk],
                seller=self.shop,
                date=timezone.now() - timedelta(days=index + constants.TWENTY),
            )
        returned = self.create_product(
            self.user,
            name='Кефир',
            amount=Decimal('5.00'),
            category=self.food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[returned],
            operation_type=OPERATION_RETURN,
            seller=self.market,
            date=timezone.now() - timedelta(days=page_size + constants.THIRTY),
        )

        first = self._purchases('Кефир')
        second = self._purchases('Кефир', page=2)

        self.assertEqual(first['total'], page_size + extra + constants.ONE)
        self.assertEqual(len(first['purchases']), page_size)
        self.assertEqual(
            (first['range_start'], first['range_end']),
            (constants.ONE, page_size),
        )
        self.assertIsNone(first['previous_page'])
        self.assertEqual(first['next_page'], 2)
        self.assertEqual(second['page'], 2)
        self.assertEqual(
            (second['range_start'], second['range_end']),
            (
                page_size + constants.ONE,
                page_size + extra + constants.ONE,
            ),
        )
        self.assertEqual(second['previous_page'], constants.ONE)
        self.assertIsNone(second['next_page'])
        self.assertEqual(len(second['purchases']), extra + constants.ONE)
        self.assertEqual(
            {row['purchased_at'] for row in first['purchases']}
            & {row['purchased_at'] for row in second['purchases']},
            set(),
        )
        self.assertEqual(
            second['purchases'][-1]['total'],
            Decimal('-5.00'),
        )

    def test_page_beyond_the_last_one_returns_the_last_page(self) -> None:
        result = self._purchases('Молоко', page=99)

        self.assertEqual(result['page'], constants.ONE)
        self.assertEqual(len(result['purchases']), 2)

    def test_names_with_surrounding_spaces_keep_their_own_history(self) -> None:
        spaced = self.create_product(
            self.user,
            name=' Сыр ',
            amount=Decimal('300.00'),
            category=self.food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[spaced],
            seller=self.shop,
        )
        plain = self.create_product(
            self.user,
            name='Сыр',
            amount=Decimal('100.00'),
            category=self.food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[plain],
            seller=self.market,
        )

        self.assertIn(
            ' Сыр ',
            [
                row['product_name']
                for row in self._overview()['frequent_products']
            ],
        )
        self.assertEqual(
            [row['total'] for row in self._purchases(' Сыр ')['purchases']],
            [Decimal('300.00')],
        )
        self.assertEqual(
            [row['total'] for row in self._purchases('Сыр')['purchases']],
            [Decimal('100.00')],
        )

    def test_purchases_of_other_users_are_hidden(self) -> None:
        outsider = self.create_user('product-drilldown-hidden')
        outsider_account = self.create_account(outsider, name='Чужой')
        self.create_receipt(
            outsider,
            outsider_account,
            products=[
                self.create_product(
                    outsider,
                    name='Молоко',
                    amount=Decimal('500.00'),
                    category=self.create_category(outsider, 'Продукты'),
                ),
            ],
        )

        self.assertEqual(len(self._purchases()['purchases']), 2)


class ReceiptAnalyticsProductDrilldownViewTest(
    ReceiptAnalyticsFixtureMixin,
    TestCase,
):
    """HTTP behaviour of the HTMX frequently-bought drill-down fragment."""

    user: ClassVar[User]
    account: ClassVar[Account]
    shop: ClassVar[Seller]
    food: ClassVar[ProductCategory]
    today: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cls.create_user('product-view-owner')
        cls.account = cls.create_account(cls.user)
        cls.shop = cls.create_seller(cls.user, 'Пятёрочка')
        cls.food = cls.create_category(cls.user, 'Продукты')
        cls.today = timezone.localdate()
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[
                cls.create_product(
                    cls.user,
                    name='Молоко',
                    amount=Decimal('120.00'),
                    category=cls.food,
                    quantity=Decimal('2.00'),
                ),
            ],
            seller=cls.shop,
            date=timezone.now() - timedelta(days=10),
        )
        cls.create_receipt(
            cls.user,
            cls.account,
            products=[
                cls.create_product(
                    cls.user,
                    name='Молоко',
                    amount=Decimal('60.00'),
                    category=cls.food,
                ),
            ],
            operation_type=OPERATION_RETURN,
            seller=cls.shop,
            date=timezone.now() - timedelta(days=3),
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.url = reverse('receipts:analytics_product')

    def test_drilldown_lists_individual_purchases(self) -> None:
        response = self.client.get(self.url, {'product': 'Молоко'})

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            len(response.context['purchases']['purchases']),
            2,
        )
        self.assertContains(response, 'Пятёрочка')
        self.assertContains(response, 'Молоко')
        self.assertContains(response, 'hx-history="false"')
        self.assertNotContains(response, '<html')

    def test_drilldown_applies_the_active_screen_filters(self) -> None:
        other_account = self.create_account(self.user, name='Второй')
        self.create_receipt(
            self.user,
            other_account,
            products=[
                self.create_product(
                    self.user,
                    name='Молоко',
                    amount=Decimal('300.00'),
                    category=self.food,
                ),
            ],
            seller=self.shop,
        )

        response = self.client.get(
            self.url,
            {
                'product': 'Молоко',
                'account': str(other_account.pk),
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            len(response.context['purchases']['purchases']),
            1,
        )
        self.assertContains(response, '300.00')
        self.assertNotContains(response, '120.00')

    def test_drilldown_with_invalid_parameters_does_not_fail(self) -> None:
        response = self.client.get(
            self.url,
            {
                'product': '\u00b2',
                'account': '\u00b2',
                'seller': '\u00b2',
                'period': '\u00b2',
                'group_id': '\u00b2',
                'category': '\u00b2',
                'date_from': 'not-a-date',
                'date_to': '',
            },
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertFalse(response.context['purchases']['has_data'])

    def test_drilldown_hides_data_of_other_users(self) -> None:
        outsider = self.create_user('product-view-outsider')
        self.create_receipt(
            outsider,
            self.create_account(outsider, name='Чужой'),
            products=[
                self.create_product(
                    outsider,
                    name='Чужой товар',
                    amount=Decimal('900.00'),
                    category=self.create_category(outsider, 'Продукты'),
                ),
            ],
        )

        response = self.client.get(self.url, {'product': 'Чужой товар'})

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertFalse(response.context['purchases']['has_data'])
        self.assertNotContains(response, '900.00')

    def test_drilldown_follows_the_requested_read_scope(self) -> None:
        member = self.create_user('product-view-member')
        group = Group.objects.create(name='Семья продуктов')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=group,
            user=member,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        self.create_receipt(
            member,
            self.create_account(member, name='Семейный'),
            products=[
                self.create_product(
                    member,
                    name='Молоко',
                    amount=Decimal('500.00'),
                    category=self.create_category(member, 'Продукты'),
                ),
            ],
            seller=self.create_seller(member, 'Магнит'),
        )

        own = self.client.get(self.url, {'product': 'Молоко'})
        family = self.client.get(
            self.url,
            {'product': 'Молоко', 'group_id': str(group.pk)},
        )

        self.assertEqual(len(own.context['purchases']['purchases']), 2)
        self.assertEqual(len(family.context['purchases']['purchases']), 3)

    def test_drilldown_pages_through_the_purchases(self) -> None:
        for index in range(constants.RECEIPT_ANALYTICS_PURCHASES_LIMIT):
            product = self.create_product(
                self.user,
                name='Молоко',
                amount=Decimal('10.00'),
                category=self.food,
            )
            self.create_receipt(
                self.user,
                self.account,
                products=[product],
                seller=self.shop,
                date=timezone.now() - timedelta(days=index + constants.THIRTY),
            )

        first = self.client.get(self.url, {'product': 'Молоко'})
        second = self.client.get(
            self.url,
            {'product': 'Молоко', 'page': '2'},
        )

        self.assertEqual(first.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            len(first.context['purchases']['purchases']),
            constants.RECEIPT_ANALYTICS_PURCHASES_LIMIT,
        )
        self.assertEqual(first.context['purchases']['next_page'], 2)
        self.assertContains(first, 'Дальше')
        self.assertContains(first, 'Показано')
        self.assertEqual(second.status_code, constants.SUCCESS_CODE)
        self.assertEqual(len(second.context['purchases']['purchases']), 2)
        self.assertEqual(second.context['purchases']['previous_page'], 1)
        self.assertContains(second, 'Раньше')
        self.assertNotContains(second, 'Дальше')

    def test_page_beyond_the_last_one_is_clamped(self) -> None:
        response = self.client.get(
            self.url,
            {'product': 'Молоко', 'page': '999'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['purchases']['page'], 1)

    def test_invalid_page_parameter_does_not_fail(self) -> None:
        response = self.client.get(
            self.url,
            {'product': 'Молоко', 'page': '\u00b2'},
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(response.context['purchases']['page'], 1)

    def test_product_name_with_spaces_keeps_its_own_history(self) -> None:
        spaced = self.create_product(
            self.user,
            name=' Сыр ',
            amount=Decimal('300.00'),
            category=self.food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[spaced],
            seller=self.shop,
        )

        spaced_response = self.client.get(
            self.url,
            {'product': ' Сыр '},
        )
        plain_response = self.client.get(self.url, {'product': 'Сыр'})

        self.assertEqual(
            len(spaced_response.context['purchases']['purchases']),
            1,
        )
        self.assertContains(spaced_response, '300.00')
        self.assertFalse(plain_response.context['purchases']['has_data'])

    def test_drilldown_requires_login(self) -> None:
        self.client.logout()

        response = self.client.get(self.url, {'product': 'Молоко'})

        self.assertEqual(response.status_code, constants.REDIRECTS)

    def test_query_count_does_not_grow_with_purchases(self) -> None:
        with CaptureQueriesContext(connection) as few_purchases:
            self.client.get(self.url, {'product': 'Молоко'})
        self.create_receipt(
            self.user,
            self.account,
            products=[
                self.create_product(
                    self.user,
                    name='Молоко',
                    amount=Decimal('10.00'),
                    category=self.food,
                )
                for _ in range(8)
            ],
            seller=self.shop,
        )

        with CaptureQueriesContext(connection) as many_purchases:
            response = self.client.get(self.url, {'product': 'Молоко'})

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            len(response.context['purchases']['purchases']),
            10,
        )
        self.assertEqual(len(many_purchases), len(few_purchases))

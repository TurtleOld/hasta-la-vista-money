"""Tests for the receipt analytics screen (issue #1243).

The service seam is exercised through the DI container and the HTTP seam
through the receipts analytics route, both on real PostgreSQL.
"""

import re
from datetime import datetime, timedelta
from decimal import Decimal
from html import unescape

from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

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
    ReceiptAnalyticsFilters,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User

OPERATION_PURCHASE = constants.RECEIPT_OPERATION_PURCHASE
OPERATION_RETURN = constants.RECEIPT_OPERATION_RETURN


class ReceiptAnalyticsFixtureMixin:
    """Build receipts, products, accounts and sellers for analytics tests."""

    def create_user(self, username: str) -> User:
        user = User.objects.create_user(
            username=username,
            password='test-pass-123',  # nosec B106: test-only password
        )
        ProductCategory.objects.filter(user=user).delete()
        return user

    def create_account(
        self,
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

    def create_seller(self, user: User, name: str = 'Магазин') -> Seller:
        return Seller.objects.create(user=user, name_seller=name)

    def create_category(self, user: User, name: str) -> ProductCategory:
        return ProductCategory.objects.create(
            user=user,
            name=name,
            normalized_name=name.lower(),
        )

    def create_product(
        self,
        user: User,
        *,
        name: str,
        amount: Decimal,
        category: ProductCategory | None = None,
    ) -> Product:
        return Product.objects.create(
            user=user,
            product_name=name,
            category=category,
            price=amount,
            quantity=Decimal('1.00'),
            amount=amount,
        )

    def create_receipt(
        self,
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

    def setUp(self) -> None:
        self.user = self.create_user('analytics-owner')
        self.account = self.create_account(self.user)
        self.seller = self.create_seller(self.user)
        self.service = (
            ApplicationContainer().receipts.receipt_analytics_service()
        )
        self.today = timezone.localdate()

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


class ReceiptAnalyticsViewTest(
    ReceiptAnalyticsFixtureMixin,
    TestCase,
):
    """HTTP behaviour of the analytics screen and its HTMX partial."""

    def setUp(self) -> None:
        self.user = self.create_user('analytics-view-owner')
        self.account = self.create_account(self.user)
        self.seller = self.create_seller(self.user)
        ProductCategory.objects.filter(user=self.user).delete()
        self.food = self.create_category(self.user, 'Продукты')
        self.client.force_login(self.user)
        self.url = reverse('receipts:analytics')
        self.today = timezone.localdate()
        self._create_purchase()
        self._create_return()
        self._create_sale()

    def _create_purchase(self) -> None:
        product = self.create_product(
            self.user,
            name='Хлеб',
            amount=Decimal('1000.00'),
            category=self.food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[product],
            seller=self.seller,
        )

    def _create_return(self) -> None:
        product = self.create_product(
            self.user,
            name='Хлеб',
            amount=Decimal('200.00'),
            category=self.food,
        )
        self.create_receipt(
            self.user,
            self.account,
            products=[product],
            operation_type=OPERATION_RETURN,
        )

    def _create_sale(self) -> None:
        product = self.create_product(
            self.user,
            name='Телевизор',
            amount=Decimal('5000.00'),
            category=self.food,
        )
        self.create_receipt(
            self.user,
            self.account,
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
        self.assertNotContains(response, '<html')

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

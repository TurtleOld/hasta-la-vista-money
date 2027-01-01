import json
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from typing import TYPE_CHECKING, Any, ClassVar, cast
from unittest.mock import MagicMock, Mock, patch

from dependency_injector import providers
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse_lazy
from django.utils import timezone
from PIL import Image
from rest_framework import status
from rest_framework.test import APITestCase

from config.containers import ApplicationContainer
from config.middleware import CoreMiddleware
from core.protocols.services import AccountServiceProtocol
from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.receipts.forms import (
    ProductForm,
    ProductFormSet,
    ReceiptFilter,
    ReceiptForm,
    SellerForm,
    UploadImageForm,
)
from hasta_la_vista_money.receipts.models import (
    Product,
    ProductCategory,
    Receipt,
    ReceiptProcessingLog,
    Seller,
)
from hasta_la_vista_money.receipts.repositories import ProductCategoryRepository
from hasta_la_vista_money.receipts.services.receipt_creator import (
    ReceiptCreatorService,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.core.types import RequestWithContainer
    from hasta_la_vista_money.users.models import User as UserType
else:
    UserType = get_user_model()


# The legacy review-test class is removed from the suite below; aliases keep
# its retained historical source inert until the surrounding test module is
# split in a dedicated cleanup.
PendingReceipt = Any
PendingReceiptStatus = Any


def _seed_starter_product_categories(user: UserType) -> None:
    ProductCategoryRepository().seed_starter_categories(user)


def _image_bytes(image_format: str) -> bytes:
    image_bytes = BytesIO()
    Image.new('RGB', (1, 1), 'white').save(
        image_bytes,
        format=image_format,
    )
    return image_bytes.getvalue()


JPEG_BYTES = _image_bytes('JPEG')
PNG_BYTES = _image_bytes('PNG')


class TestReceipt(TestCase):
    user: ClassVar[UserType]
    user2: ClassVar[UserType]
    receipt: ClassVar[Receipt]
    seller: ClassVar[Seller]

    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'finance_account.yaml',
        'receipt_receipt.yaml',
        'receipt_seller.yaml',
        'receipt_product.yaml',
    ]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserType.objects.get(pk=1)
        cls.user2 = UserType.objects.get(pk=2)
        _seed_starter_product_categories(cls.user)
        _seed_starter_product_categories(cls.user2)
        cls.receipt = Receipt.objects.get(pk=1)
        cls.seller = Seller.objects.get(pk=1)

    def setUp(self) -> None:
        self.account = Account.objects.get(pk=1)
        self.product = Product.objects.get(pk=1)

    def test_receipt_list(self) -> None:
        self.client.force_login(self.user)
        response = self.client.get(reverse_lazy('receipts:list'))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

    def test_receipt_detail_shows_product_category(self) -> None:
        category = ProductCategory.objects.get(
            user=self.user,
            name='Овощи и фрукты',
        )
        self.product.category = category
        self.product.save(update_fields=['category'])
        self.client.force_login(self.user)

        response = self.client.get(
            reverse_lazy('receipts:view', kwargs={'pk': self.receipt.pk}),
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Категория')
        self.assertContains(response, category.name)

    def test_receipt_list_htmx_returns_block_template(self) -> None:
        self.client.force_login(self.user)
        response = self.client.get(
            reverse_lazy('receipts:list'),
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertTemplateUsed(response, 'receipts/partials/_results.html')

    def test_receipt_list_context_has_group_query_params(self) -> None:
        self.client.force_login(self.user)
        response = self.client.get(
            reverse_lazy('receipts:list'),
            {
                'group_id': 'my',
                'receipts': '2',
            },
        )
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertIn('pagination_querystring', response.context)
        self.assertIn('group_querystring', response.context)

    def test_receipt_create(self) -> None:
        self.client.force_login(self.user)
        url = reverse_lazy('receipts:create')

        new_seller_data = {
            'user': self.user,
            'name_seller': 'ООО Рога и Копыта',
        }
        new_seller = Seller.objects.create(**new_seller_data)
        category = ProductCategory.objects.get(user=self.user, name='Прочее')

        form_data = {
            'seller': new_seller.pk,
            'account': self.account.pk,
            'receipt_date': '2023-06-28 21:24',
            'number_receipt': 111,
            'operation_type': 1,
            'total_sum': 10,
            'form-TOTAL_FORMS': 1,
            'form-INITIAL_FORMS': 0,
            'form-MIN_NUM_FORMS': 0,
            'form-MAX_NUM_FORMS': 1000,
            'form-0-product_name': 'Яблоко',
            'form-0-category': category.pk,
            'form-0-price': 10,
            'form-0-quantity': 1,
            'form-0-amount': 10,
            'form-0-nds_type': 1,
            'form-0-nds_sum': 1.3,
        }

        response = self.client.post(url, data=form_data)
        self.assertEqual(response.status_code, constants.REDIRECTS)

    def test_receipt_update_preserves_product_category(self) -> None:
        self.client.force_login(self.user)
        receipt = Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=self.seller,
            receipt_date=timezone.now(),
            number_receipt=987654,
            operation_type=1,
            total_sum=Decimal('10.00'),
        )
        category = ProductCategory.objects.get(
            user=self.user,
            name='Овощи и фрукты',
        )
        product = Product.objects.create(
            user=self.user,
            product_name='Яблоко',
            category=category,
            price=Decimal('10.00'),
            quantity=Decimal('1.00'),
            amount=Decimal('10.00'),
        )
        receipt.product.add(product)
        url = reverse_lazy('receipts:update', kwargs={'pk': receipt.pk})

        response = self.client.get(url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        product_formset = response.context['product_formset']
        self.assertEqual(
            product_formset.forms[0].initial['category'],
            category.pk,
        )

        data = {
            'seller': self.seller.pk,
            'account': self.account.pk,
            'receipt_date': '2023-06-28T21:24',
            'number_receipt': '987654',
            'operation_type': '1',
            'total_sum': '10.00',
            'nds10': '',
            'nds20': '',
            'form-TOTAL_FORMS': '1',
            'form-INITIAL_FORMS': '0',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-product_name': 'Яблоко',
            'form-0-category': str(category.pk),
            'form-0-price': '10.00',
            'form-0-quantity': '1',
            'form-0-amount': '10.00',
        }

        response = self.client.post(url, data=data)

        self.assertEqual(response.status_code, constants.REDIRECTS)
        receipt.refresh_from_db()
        updated_product = receipt.product.first()
        self.assertIsNotNone(updated_product)
        if updated_product is not None:
            self.assertEqual(updated_product.category, category)

    def test_receipt_delete(self) -> None:
        self.client.force_login(self.user)
        initial_balance = self.account.balance
        receipt_total_sum = self.receipt.total_sum
        url = reverse_lazy('receipts:delete', kwargs={'pk': self.receipt.pk})
        response = self.client.post(url)
        self.assertEqual(response.status_code, constants.REDIRECTS)
        self.assertFalse(Receipt.objects.filter(pk=self.receipt.pk).exists())

        self.account.refresh_from_db()
        self.assertEqual(
            self.account.balance,
            initial_balance + receipt_total_sum,
        )

    def test_receipt_delete_get_redirects_to_detail(self) -> None:
        self.client.force_login(self.user)
        delete_url = reverse_lazy(
            'receipts:delete',
            kwargs={'pk': self.receipt.pk},
        )

        response = self.client.get(delete_url)

        self.assertRedirects(
            response,
            str(reverse_lazy('receipts:view', kwargs={'pk': self.receipt.pk})),
        )
        self.assertTrue(Receipt.objects.filter(pk=self.receipt.pk).exists())

    def test_receipt_list_unauthorized(self) -> None:
        response = self.client.get(reverse_lazy('receipts:list'))
        self.assertRedirects(response, '/login/?next=/receipts/')

    def test_receipt_create_form_excludes_deposit_accounts(self) -> None:
        deposit_account = Account.objects.create_deposit(
            user=self.user,
            name_account='Вклад',
            bank=self.account.bank,
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        self.client.force_login(self.user)
        response = self.client.get(reverse_lazy('receipts:create'))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        account_queryset = response.context['form'].fields['account'].queryset
        self.assertNotIn(deposit_account, account_queryset)
        self.assertIn(self.account, account_queryset)

    def test_receipt_create_unauthorized(self) -> None:
        response = self.client.get(reverse_lazy('receipts:create'))
        self.assertRedirects(response, '/login/?next=/receipts/create/')

    def test_receipt_delete_unauthorized(self) -> None:
        response = self.client.get(
            reverse_lazy('receipts:delete', kwargs={'pk': self.receipt.pk}),
        )
        self.assertRedirects(response, '/login/?next=/receipts/1/')


class TestSeller(TestCase):
    user: ClassVar[UserType]

    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'receipt_seller.yaml',
    ]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserType.objects.get(pk=1)
        _seed_starter_product_categories(cls.user)

    def test_seller_creation(self) -> None:
        seller_data = {
            'name_seller': 'Тестовый магазин',
            'retail_place_address': 'ул. Тестовая, 1',
            'retail_place': 'Магазин "Тест"',
        }
        seller = Seller.objects.create(user=self.user, **seller_data)
        self.assertEqual(seller.name_seller, 'Тестовый магазин')
        self.assertEqual(seller.user, self.user)

    def test_seller_str_representation(self) -> None:
        seller = Seller.objects.create(
            user=self.user,
            name_seller='Тестовый продавец',
        )
        self.assertEqual(str(seller), 'Тестовый продавец')

    def test_seller_create_view(self) -> None:
        self.client.force_login(self.user)
        url = reverse_lazy('receipts:create_seller')

        data = {
            'name_seller': 'Новый продавец',
            'retail_place_address': 'ул. Новая, 2',
            'retail_place': 'Магазин "Новый"',
        }

        response = self.client.post(
            url,
            data,
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(response.status_code, 200)

        seller = Seller.objects.filter(name_seller='Новый продавец').first()
        self.assertIsNotNone(seller)
        if seller:
            self.assertEqual(seller.user, self.user)


class TestProduct(TestCase):
    user: ClassVar[UserType]

    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'receipt_product.yaml',
    ]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserType.objects.get(pk=1)

    def test_product_creation(self) -> None:
        product_data = {
            'user': self.user,
            'product_name': 'Тестовый продукт',
            'category': ProductCategoryRepository().get_or_create_category(
                user=self.user,
                name='Тестовая категория',
            ),
            'price': Decimal('100.50'),
            'quantity': Decimal(2),
            'amount': Decimal('201.00'),
            'nds_type': 20,
            'nds_sum': Decimal('33.50'),
        }
        product = Product.objects.create(**product_data)
        self.assertEqual(product.product_name, 'Тестовый продукт')
        self.assertEqual(product.amount, Decimal('201.00'))

    def test_product_str_representation(self) -> None:
        product = Product.objects.create(
            user=self.user,
            product_name='Тестовый продукт',
        )
        self.assertEqual(str(product), 'Тестовый продукт')

    def test_product_with_zero_quantity(self) -> None:
        product_data = {
            'user': self.user,
            'product_name': 'Продукт с нулевым количеством',
            'quantity': Decimal(0),
            'price': Decimal('10.00'),
            'amount': Decimal('0.00'),
        }
        product = Product.objects.create(**product_data)
        self.assertEqual(product.quantity, Decimal(0))

    def test_product_form_rejects_inconsistent_amount(self) -> None:
        form = ProductForm(
            data={
                'product_name': 'Яблоко',
                'price': '100.00',
                'quantity': '2.00',
                'amount': '1.00',
            },
        )

        self.assertFalse(form.is_valid())
        self.assertIn('amount', form.errors)


class TestReceiptModel(TestCase):
    user: ClassVar[UserType]
    account: ClassVar[Account]
    seller: ClassVar[Seller]

    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'finance_account.yaml',
        'receipt_seller.yaml',
        'receipt_product.yaml',
    ]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserType.objects.get(pk=1)
        _seed_starter_product_categories(cls.user)
        cls.account = Account.objects.get(pk=1)
        cls.seller = Seller.objects.get(pk=1)

    def test_receipt_creation(self) -> None:
        receipt_data = {
            'user': self.user,
            'account': self.account,
            'seller': self.seller,
            'receipt_date': timezone.now(),
            'number_receipt': 12345,
            'operation_type': 1,
            'total_sum': Decimal('500.00'),
            'nds10': Decimal('45.45'),
            'nds20': Decimal('0.00'),
            'manual': True,
        }
        receipt = Receipt.objects.create(**receipt_data)
        self.assertEqual(receipt.number_receipt, 12345)
        self.assertEqual(receipt.total_sum, Decimal('500.00'))

    def test_receipt_ordering(self) -> None:
        receipt2 = Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=self.seller,
            receipt_date=timezone.now() + timedelta(hours=1),
            total_sum=Decimal('200.00'),
        )

        receipts = Receipt.objects.all()
        self.assertEqual(receipts[0], receipt2)

    def test_receipt_with_products(self) -> None:
        receipt = Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=self.seller,
            receipt_date=timezone.now(),
            total_sum=Decimal('100.00'),
        )

        product1 = Product.objects.create(
            user=self.user,
            product_name='Продукт 1',
            price=Decimal('50.00'),
            quantity=Decimal(1),
            amount=Decimal('50.00'),
        )
        product2 = Product.objects.create(
            user=self.user,
            product_name='Продукт 2',
            price=Decimal('50.00'),
            quantity=Decimal(1),
            amount=Decimal('50.00'),
        )

        receipt.product.add(product1, product2)
        self.assertEqual(receipt.product.count(), 2)


class TestForms(TestCase):
    user: ClassVar[UserType]
    account: ClassVar[Account]
    seller: ClassVar[Seller]

    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'finance_account.yaml',
        'receipt_seller.yaml',
    ]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserType.objects.get(pk=1)
        cls.account = Account.objects.get(pk=1)
        cls.seller = Seller.objects.get(pk=1)

    def test_seller_form_valid(self) -> None:
        form_data = {
            'name_seller': 'Тестовый продавец',
            'retail_place_address': 'ул. Тестовая, 1',
            'retail_place': 'Магазин "Тест"',
        }
        form = SellerForm(data=form_data)
        self.assertTrue(form.is_valid())

    def test_seller_form_empty_fields(self) -> None:
        form_data = {
            'name_seller': 'Тестовый продавец',
            'retail_place_address': '',
            'retail_place': '',
        }
        form = SellerForm(data=form_data)
        self.assertTrue(form.is_valid())

    def test_product_form_valid(self) -> None:
        form_data = {
            'product_name': 'Тестовый продукт',
            'category': ProductCategory.objects.get(
                user=self.user,
                name='Прочее',
            ).pk,
            'price': '100.50',
            'quantity': '2',
            'amount': '201.00',
        }
        form = ProductForm(data=form_data, user=self.user)
        self.assertTrue(form.is_valid())

    def test_product_form_invalid_quantity(self) -> None:
        form_data = {
            'product_name': 'Тестовый продукт',
            'price': '100.50',
            'quantity': '0',
            'amount': '0.00',
        }
        form = ProductForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn('quantity', form.errors)

    def test_product_form_negative_quantity(self) -> None:
        form_data = {
            'product_name': 'Тестовый продукт',
            'price': '100.50',
            'quantity': '-1',
            'amount': '-100.50',
        }
        form = ProductForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn('quantity', form.errors)

    def test_receipt_form_valid(self) -> None:
        form_data = {
            'seller': self.seller.pk,
            'account': self.account.pk,
            'receipt_date': '2023-06-28 21:24',
            'number_receipt': '12345',
            'operation_type': '1',
            'total_sum': '500.00',
            'nds10': '45.45',
            'nds20': '0.00',
        }
        form = ReceiptForm(data=form_data)
        form.fields['account'].queryset = Account.objects.filter(user=self.user)  # type: ignore[attr-defined]
        form.fields['seller'].queryset = Seller.objects.filter(user=self.user)  # type: ignore[attr-defined]  # type: ignore[attr-defined]
        self.assertTrue(form.is_valid())

    def test_receipt_form_missing_required_fields(self) -> None:
        form_data = {
            'seller': self.seller.pk,
            'receipt_date': '2023-06-28 21:24',
            'number_receipt': '12345',
            'operation_type': '1',
            'total_sum': '500.00',
        }
        form = ReceiptForm(data=form_data)
        form.fields['seller'].queryset = Seller.objects.filter(user=self.user)  # type: ignore[attr-defined]
        self.assertFalse(form.is_valid())
        self.assertIn('account', form.errors)

    def test_product_formset_valid(self) -> None:
        formset_data = {
            'form-TOTAL_FORMS': '2',
            'form-INITIAL_FORMS': '0',
            'form-MAX_NUM_FORMS': '10',
            'form-0-product_name': 'Продукт 1',
            'form-0-category': ProductCategory.objects.get(
                user=self.user,
                name='Прочее',
            ).pk,
            'form-0-price': '100.00',
            'form-0-quantity': '1',
            'form-0-amount': '100.00',
            'form-1-product_name': 'Продукт 2',
            'form-1-category': ProductCategory.objects.get(
                user=self.user,
                name='Прочее',
            ).pk,
            'form-1-price': '200.00',
            'form-1-quantity': '2',
            'form-1-amount': '400.00',
        }
        formset = ProductFormSet(
            data=formset_data,
            form_kwargs={'user': self.user},
        )
        self.assertTrue(formset.is_valid())

    def test_upload_image_form_valid(self) -> None:
        test_file = SimpleUploadedFile(
            'test.jpg',
            JPEG_BYTES,
            content_type='image/jpeg',
        )

        form_data = {
            'account': self.account.pk,
        }

        form = UploadImageForm(
            user=self.user,
            data=form_data,
            files={'file': test_file},
        )

        self.assertTrue(form.is_valid())

    def test_upload_image_form_excludes_deposit_accounts(self) -> None:
        deposit_account = Account.objects.create_deposit(
            user=self.user,
            name_account='Вклад',
            bank=self.account.bank,
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        form = UploadImageForm(user=self.user, data={})
        queryset = form.fields['account'].queryset  # type: ignore[attr-defined]
        self.assertNotIn(deposit_account, queryset)
        self.assertIn(self.account, queryset)

    def test_upload_image_form_rejects_corrupt_jpeg(self) -> None:
        test_file = SimpleUploadedFile(
            'test.jpg',
            b'\xff\xd8\xff\xe0fake-image-content',
            content_type='image/jpeg',
        )

        form = UploadImageForm(
            user=self.user,
            data={'account': self.account.pk},
            files={'file': test_file},
        )

        self.assertFalse(form.is_valid())
        self.assertIn('file', form.errors)

    def test_upload_image_form_rejects_extension_signature_mismatch(
        self,
    ) -> None:
        test_file = SimpleUploadedFile(
            'test.jpg',
            PNG_BYTES,
            content_type='image/jpeg',
        )

        form = UploadImageForm(
            user=self.user,
            data={'account': self.account.pk},
            files={'file': test_file},
        )

        self.assertFalse(form.is_valid())
        self.assertIn('file', form.errors)


class TestReceiptFilter(TestCase):
    user: ClassVar[UserType]
    account: ClassVar[Account]
    seller: ClassVar[Seller]

    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'finance_account.yaml',
        'receipt_seller.yaml',
        'receipt_product.yaml',
        'receipt_receipt.yaml',
    ]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserType.objects.get(pk=1)
        _seed_starter_product_categories(cls.user)
        cls.account = Account.objects.get(pk=1)
        cls.seller = Seller.objects.get(pk=1)

    def _filtered_ids(
        self,
        search: str,
        queryset: Any | None = None,
    ) -> set[int]:
        if queryset is None:
            queryset = Receipt.objects.all()
        receipt_filter = ReceiptFilter(
            data={'search': search},
            queryset=queryset,
            user=self.user,
        )
        return set(receipt_filter.qs.values_list('id', flat=True))

    def _create_receipt(
        self,
        *,
        product_name: str,
        category: str = '',
        seller_name: str = 'Тестовый продавец поиска',
    ) -> Receipt:
        seller = Seller.objects.create(
            user=self.user,
            name_seller=seller_name,
        )
        category_object = None
        if category:
            category_object = (
                ProductCategoryRepository().get_or_create_category(
                    user=self.user,
                    name=category,
                )
            )
        product = Product.objects.create(
            user=self.user,
            product_name=product_name,
            category=category_object,
            price=Decimal('10.00'),
            quantity=Decimal('1.00'),
            amount=Decimal('10.00'),
        )
        receipt = Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=seller,
            receipt_date=timezone.now(),
            number_receipt=123456,
            operation_type=1,
            total_sum=Decimal('10.00'),
        )
        receipt.product.add(product)
        return receipt

    def test_filter_by_seller(self) -> None:
        filter_data = {'name_seller': self.seller.pk}
        receipt_filter = ReceiptFilter(
            data=filter_data,
            queryset=Receipt.objects.all(),
            user=self.user,
        )
        filtered_qs = receipt_filter.qs
        self.assertTrue(
            all(receipt.seller == self.seller for receipt in filtered_qs),
        )

    def test_filter_by_account(self) -> None:
        filter_data = {'account': self.account.pk}
        receipt_filter = ReceiptFilter(
            data=filter_data,
            queryset=Receipt.objects.all(),
            user=self.user,
        )
        filtered_qs = receipt_filter.qs
        self.assertTrue(
            all(receipt.account == self.account for receipt in filtered_qs),
        )

    def test_filter_by_date_range(self) -> None:
        filter_data = {
            'receipt_date_after': '2023-01-01',
            'receipt_date_before': '2023-12-31',
        }
        receipt_filter = ReceiptFilter(
            data=filter_data,
            queryset=Receipt.objects.all(),
            user=self.user,
        )
        filtered_qs = receipt_filter.qs
        for receipt in filtered_qs:
            self.assertGreaterEqual(receipt.receipt_date.year, 2023)
            self.assertLessEqual(receipt.receipt_date.year, 2023)

    def test_search_filters_by_product_name(self) -> None:
        receipt = self._create_receipt(product_name='Гречневый хлеб')

        self.assertIn(receipt.id, self._filtered_ids('гречневый'))

    def test_search_filters_by_product_category(self) -> None:
        receipt = self._create_receipt(
            product_name='Йогурт питьевой',
            category='Молочные продукты',
        )

        self.assertIn(receipt.id, self._filtered_ids('молочные'))

    def test_search_filters_by_seller_name(self) -> None:
        receipt = self._create_receipt(
            product_name='Пакет',
            seller_name='Фермерская лавка',
        )

        self.assertIn(receipt.id, self._filtered_ids('фермерская'))

    def test_search_keeps_base_queryset_scope(self) -> None:
        receipt = self._create_receipt(product_name='Матча латте')

        filtered_ids = self._filtered_ids(
            'матча',
            queryset=Receipt.objects.exclude(pk=receipt.pk),
        )

        self.assertNotIn(receipt.id, filtered_ids)


class TestReceiptAPIs(APITestCase):
    user: ClassVar[UserType]
    account: ClassVar[Account]
    seller: ClassVar[Seller]
    receipt: ClassVar[Receipt]

    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'finance_account.yaml',
        'receipt_seller.yaml',
        'receipt_receipt.yaml',
        'receipt_product.yaml',
    ]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserType.objects.get(pk=1)
        cls.account = Account.objects.get(pk=1)
        cls.seller = Seller.objects.get(pk=1)
        cls.receipt = Receipt.objects.get(pk=1)

    def setUp(self) -> None:
        self.client.force_authenticate(user=self.user)

    def test_receipt_list_api(self) -> None:
        url = reverse_lazy('receipts:api_list')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.json()
        self.assertIn('results', data)
        self.assertIn('count', data)
        self.assertIsInstance(data['results'], list)

    def test_receipt_list_api_unauthorized(self) -> None:
        self.client.force_authenticate(user=None)
        url = reverse_lazy('receipts:api_list')
        response = self.client.get(url)
        self.assertIn(
            response.status_code,
            [status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN],
        )

    def test_seller_detail_api(self) -> None:
        url = reverse_lazy('receipts:seller', kwargs={'id': self.seller.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.json()['name_seller'],
            self.seller.name_seller,
        )

    def test_seller_create_api(self) -> None:
        url = reverse_lazy('receipts:seller_create_api')
        data = {
            'name_seller': 'Новый продавец через API',
            'retail_place_address': 'ул. API, 1',
            'retail_place': 'Магазин API',
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(
            response.json()['name_seller'],
            'Новый продавец через API',
        )

    def test_data_url_api(self) -> None:
        url = reverse_lazy('receipts:receipt_image')
        data = {
            'data_url': 'data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD',
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('message', response.json())

    def test_data_url_api_invalid_data(self) -> None:
        url = reverse_lazy('receipts:receipt_image')
        data: dict[str, Any] = {}
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_receipt_create_api(self) -> None:
        url = reverse_lazy('receipts:receipt_api_create')
        data: dict[str, Any] = {
            'user': self.user.pk,
            'finance_account': self.account.pk,
            'receipt_date': '2023-06-28T21:24:00Z',
            'total_sum': '500.00',
            'number_receipt': '12345',
            'operation_type': 1,
            'nds10': '45.45',
            'nds20': '0.00',
            'seller': {
                'name_seller': 'Продавец через API',
                'retail_place_address': 'ул. API, 1',
                'retail_place': 'Магазин API',
            },
            'product': [
                {
                    'product_name': 'Продукт 1',
                    'price': '100.00',
                    'quantity': '1',
                    'amount': '100.00',
                },
                {
                    'product_name': 'Продукт 2',
                    'price': '200.00',
                    'quantity': '2',
                    'amount': '400.00',
                },
            ],
        }
        response = self.client.post(
            url,
            json.dumps(data),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_receipt_create_api_rejects_deposit_account(self) -> None:
        deposit = Account.objects.create_deposit(
            user=self.user,
            name_account='Вклад через API',
            bank=self.account.bank,
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        url = reverse_lazy('receipts:receipt_api_create')
        data: dict[str, Any] = {
            'user': self.user.pk,
            'finance_account': deposit.pk,
            'receipt_date': '2023-06-29T21:24:00Z',
            'total_sum': '500.00',
            'number_receipt': '99999',
            'operation_type': 1,
            'seller': {
                'name_seller': 'Продавец вклада',
                'retail_place_address': 'ул. Вклада, 1',
                'retail_place': 'Магазин Вклада',
            },
            'product': [
                {
                    'product_name': 'Продукт вклада',
                    'price': '500.00',
                    'quantity': '1',
                    'amount': '500.00',
                },
            ],
        }
        response = self.client.post(
            url,
            json.dumps(data),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        deposit.refresh_from_db()
        self.assertEqual(deposit.balance, Decimal('1000.00'))
        self.assertFalse(
            Receipt.objects.filter(number_receipt='99999').exists(),
        )

    def test_receipt_create_api_duplicate(self) -> None:
        url = reverse_lazy('receipts:receipt_api_create')
        data = {
            'user': self.user.pk,
            'finance_account': self.account.pk,
            'receipt_date': self.receipt.receipt_date.isoformat(),
            'total_sum': str(self.receipt.total_sum),
            'number_receipt': str(self.receipt.number_receipt),
            'operation_type': self.receipt.operation_type,
            'seller': {
                'name_seller': 'Дублирующий продавец',
                'retail_place_address': 'ул. Дублирующая, 1',
                'retail_place': 'Магазин Дублирующий',
            },
            'product': [
                {
                    'product_name': 'Дублирующий продукт',
                    'price': '100.00',
                    'quantity': '1',
                    'amount': '100.00',
                },
            ],
        }
        response = self.client.post(
            url,
            json.dumps(data),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_receipt_create_api_hides_internal_exception_details(
        self,
    ) -> None:
        url = reverse_lazy('receipts:receipt_api_create')
        data: dict[str, Any] = {
            'user': self.user.pk,
            'finance_account': self.account.pk,
            'receipt_date': '2023-06-28T21:24:00Z',
            'total_sum': '500.00',
            'number_receipt': '12345',
            'operation_type': 1,
            'seller': {
                'name_seller': 'Продавец через API',
                'retail_place_address': 'ул. API, 1',
                'retail_place': 'Магазин API',
            },
            'product': [
                {
                    'product_name': 'Продукт 1',
                    'price': '100.00',
                    'quantity': '1',
                    'amount': '100.00',
                },
            ],
        }

        with patch(
            'hasta_la_vista_money.receipts.apis.'
            'ReceiptCreateAPIView._handle_receipt_creation',
            side_effect=ValueError('db_password=super_secret'),
        ):
            response = self.client.post(
                url,
                json.dumps(data),
                content_type='application/json',
            )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json()['detail'],
            'Некорректные значения в данных чека',
        )


class TestUploadImageView(TestCase):
    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'finance_account.yaml',
    ]

    user: ClassVar[UserType]
    account: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserType.objects.get(pk=1)
        cls.account = Account.objects.get(pk=1)

    def setUp(self) -> None:
        self.mock_account_service = MagicMock(spec=AccountServiceProtocol)
        self.mock_account_service.apply_receipt_spend.return_value = (
            self.account
        )
        self.container = ApplicationContainer()
        self.container.core.account_service.override(
            providers.Object(self.mock_account_service),
        )

        mock_account_repository = MagicMock()
        mock_account_repository.get_by_id.return_value = self.account
        self.container.finance_account.account_repository.override(
            providers.Object(mock_account_repository),
        )

        self.container.receipts.receipt_creator_service.override(
            providers.Factory(
                ReceiptCreatorService,
                account_service=providers.Object(self.mock_account_service),
                account_repository=providers.Object(mock_account_repository),
                product_category_repository=(
                    self.container.receipts.product_category_repository
                ),
                product_repository=self.container.receipts.product_repository,
                receipt_repository=self.container.receipts.receipt_repository,
                seller_repository=self.container.receipts.seller_repository,
            ),
        )

        original_init = CoreMiddleware.__init__

        def patched_init(
            self_instance: CoreMiddleware,
            get_response: Any,
        ) -> None:
            original_init(self_instance, get_response)
            self_instance.container = self.container

        def patched_call(
            self_instance: CoreMiddleware,
            request: Any,
        ) -> Any:
            request_with_container = cast('RequestWithContainer', request)
            request_with_container.container = self_instance.container
            return self_instance.get_response(request_with_container)

        self.middleware_init_patcher = patch.object(
            CoreMiddleware,
            '__init__',
            patched_init,
        )
        self.middleware_init_patcher.start()

        self.middleware_patcher = patch.object(
            CoreMiddleware,
            '__call__',
            patched_call,
        )
        self.middleware_patcher.start()

    def tearDown(self) -> None:
        self.container.core.account_service.reset_override()
        self.container.finance_account.account_repository.reset_override()
        self.container.receipts.receipt_creator_service.reset_override()
        self.middleware_patcher.stop()
        self.middleware_init_patcher.stop()

    def test_upload_image_view_get(self) -> None:
        self.client.force_login(self.user)
        url = reverse_lazy('receipts:upload')
        response = self.client.get(url)
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotContains(response, 'is-scan-mode')
        self.assertNotContains(response, 'data-initial-tab')

    def test_upload_image_view_scan_mode(self) -> None:
        self.client.force_login(self.user)
        url = reverse_lazy('receipts:upload')
        response = self.client.get(url, {'mode': 'scan'})
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'is-scan-mode')
        self.assertContains(response, 'data-initial-tab="scan"')
        self.assertContains(
            response,
            f'href="{reverse_lazy("receipts:list")}" '
            'class="receipts-button receipts-button-primary '
            'receipts-scan-done"',
        )

    def test_upload_image_view_unauthorized(self) -> None:
        url = reverse_lazy('receipts:upload')
        response = self.client.get(url)
        self.assertRedirects(response, '/login/?next=/receipts/upload/')

    @patch(
        'hasta_la_vista_money.receipts.views.process_receipt_processing_log',
    )
    def test_upload_image_view_post(
        self,
        mock_task: Mock,
    ) -> None:
        Receipt.objects.filter(
            user=self.user,
            number_receipt=12345,
        ).delete()
        ReceiptProcessingLog.objects.filter(user=self.user).delete()

        self.client.force_login(self.user)
        url = reverse_lazy('receipts:upload')

        test_file = SimpleUploadedFile(
            'receipt.jpg',
            JPEG_BYTES,
            content_type='image/jpeg',
        )

        data = {
            'account': self.account.pk,
            'file': test_file,
        }

        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)

        self.mock_account_service.apply_receipt_spend.assert_not_called()

        processing_log = ReceiptProcessingLog.objects.filter(
            user=self.user,
        ).first()
        self.assertIsNotNone(processing_log)
        if processing_log is not None:
            self.assertEqual(processing_log.account.pk, self.account.pk)
            self.assertEqual(processing_log.status, 'processing')
            self.assertTrue(processing_log.task_id)
            mock_task.apply_async.assert_called_once_with(
                args=[processing_log.pk],
                task_id=processing_log.task_id,
            )

        redirect_location = response.get('Location', '')
        self.assertEqual(redirect_location, '/receipts/')


class TestReviewPendingReceiptView(TestCase):
    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'finance_account.yaml',
    ]

    def setUp(self) -> None:
        self.user = UserType.objects.get(pk=1)
        self.user2 = (
            UserType.objects.get(pk=2)
            if UserType.objects.filter(pk=2).exists()
            else None
        )
        self.account = Account.objects.get(pk=1)
        self.mock_account_service = MagicMock(spec=AccountServiceProtocol)
        self.mock_account_service.apply_receipt_spend.return_value = (
            self.account
        )
        self.container = ApplicationContainer()
        self.container.core.account_service.override(
            providers.Object(self.mock_account_service),
        )

        mock_account_repository = MagicMock()
        mock_account_repository.get_by_id.return_value = self.account
        self.container.finance_account.account_repository.override(
            providers.Object(mock_account_repository),
        )

        self.container.receipts.receipt_creator_service.override(
            providers.Factory(
                ReceiptCreatorService,
                account_service=providers.Object(self.mock_account_service),
                account_repository=providers.Object(mock_account_repository),
                product_category_repository=(
                    self.container.receipts.product_category_repository
                ),
                product_repository=self.container.receipts.product_repository,
                receipt_repository=self.container.receipts.receipt_repository,
                seller_repository=self.container.receipts.seller_repository,
            ),
        )

        original_init = CoreMiddleware.__init__

        def patched_init(
            self_instance: CoreMiddleware,
            get_response: Any,
        ) -> None:
            original_init(self_instance, get_response)
            self_instance.container = self.container

        def patched_call(
            self_instance: CoreMiddleware,
            request: Any,
        ) -> Any:
            request_with_container = cast('RequestWithContainer', request)
            request_with_container.container = self_instance.container
            return self_instance.get_response(request_with_container)

        self.middleware_init_patcher = patch.object(
            CoreMiddleware,
            '__init__',
            patched_init,
        )
        self.middleware_init_patcher.start()

        self.middleware_patcher = patch.object(
            CoreMiddleware,
            '__call__',
            patched_call,
        )
        self.middleware_patcher.start()

        self.receipt_data = {
            'name_seller': 'Тестовый продавец',
            'total_sum': '150.00',
            'number_receipt': '54321',
            'receipt_date': '20.05.2023 14:30',
            'nds10': None,
            'nds20': None,
            'operation_type': 1,
            'items': [
                {
                    'product_name': 'Товар 1',
                    'price': '50.00',
                    'quantity': '2',
                    'amount': '100.00',
                    'category': 'Продукты',
                    'nds_type': None,
                    'nds_sum': 0,
                },
                {
                    'product_name': 'Товар 2',
                    'price': '50.00',
                    'quantity': '1',
                    'amount': '50.00',
                    'category': 'Напитки',
                    'nds_type': None,
                    'nds_sum': 0,
                },
            ],
        }

        self.pending_receipt = PendingReceipt.objects.create(
            user=self.user,
            account=self.account,
            receipt_data=self.receipt_data,
            expires_at=timezone.now() + timedelta(hours=24),
            status='ready',
        )

    def tearDown(self) -> None:
        self.container.core.account_service.reset_override()
        self.container.finance_account.account_repository.reset_override()
        self.container.receipts.receipt_creator_service.reset_override()
        self.middleware_patcher.stop()
        self.middleware_init_patcher.stop()
        PendingReceipt.objects.all().delete()
        Receipt.objects.filter(user=self.user, number_receipt=54321).delete()

    def test_review_pending_receipt_view_get(self) -> None:
        self.client.force_login(self.user)
        url = reverse_lazy(
            'receipts:review',
            kwargs={'pk': self.pending_receipt.pk},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertIn('pending_receipt', response.context)
        self.assertIn('product_formset', response.context)
        self.assertEqual(
            response.context['pending_receipt'].pk,
            self.pending_receipt.pk,
        )

    def test_review_pending_receipt_view_shows_total_warning(self) -> None:
        self.pending_receipt.status = PendingReceiptStatus.READY_WITH_WARNING
        self.pending_receipt.receipt_data = {
            **self.receipt_data,
            'total_sum': '180.00',
        }
        self.pending_receipt.save(update_fields=['status', 'receipt_data'])
        self.client.force_login(self.user)
        url = reverse_lazy(
            'receipts:review',
            kwargs={'pk': self.pending_receipt.pk},
        )

        response = self.client.get(url)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertTrue(response.context['total_sum_warning'])
        self.assertContains(
            response,
            'Сумма позиций отличается от итога чека больше чем на 5%',
        )

    def test_review_pending_receipt_view_unauthorized(self) -> None:
        url = reverse_lazy(
            'receipts:review',
            kwargs={'pk': self.pending_receipt.pk},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

    def test_review_pending_receipt_view_wrong_user(self) -> None:
        if self.user2 is None:
            self.skipTest('Второй пользователь не найден в фикстурах')
        self.client.force_login(self.user2)
        url = reverse_lazy(
            'receipts:review',
            kwargs={'pk': self.pending_receipt.pk},
        )
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)

    def test_review_pending_receipt_view_expired(self) -> None:
        expired_receipt = PendingReceipt.objects.create(
            user=self.user,
            account=self.account,
            receipt_data=self.receipt_data,
            expires_at=timezone.now() - timedelta(hours=1),
            status='ready',
        )
        self.client.force_login(self.user)
        url = reverse_lazy(
            'receipts:review',
            kwargs={'pk': expired_receipt.pk},
        )
        response = self.client.get(url)
        self.assertRedirects(response, '/receipts/upload/')
        self.assertFalse(
            PendingReceipt.objects.filter(pk=expired_receipt.pk).exists(),
        )

    def test_review_pending_receipt_view_post_save(self) -> None:
        self.client.force_login(self.user)
        url = reverse_lazy(
            'receipts:review',
            kwargs={'pk': self.pending_receipt.pk},
        )

        data = {
            'account': str(self.account.pk),
            'receipt_date': '2023-05-20T14:30',
            'name_seller': 'Обновленный продавец',
            'retail_place': 'Магазин',
            'retail_place_address': 'Адрес магазина',
            'number_receipt': '54321',
            'total_sum': '150.00',
            'nds10': '',
            'nds20': '',
            'operation_type': '1',
            'form-TOTAL_FORMS': '2',
            'form-INITIAL_FORMS': '0',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-product_name': 'Товар 1',
            'form-0-category': 'Продукты',
            'form-0-price': '50.00',
            'form-0-quantity': '2',
            'form-0-amount': '100.00',
            'form-0-nds_type': '',
            'form-0-nds_sum': '',
            'form-1-product_name': 'Товар 2',
            'form-1-category': 'Напитки',
            'form-1-price': '50.00',
            'form-1-quantity': '1',
            'form-1-amount': '50.00',
            'form-1-nds_type': '',
            'form-1-nds_sum': '',
            'save': 'Сохранить',
        }

        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, '/receipts/')

        self.mock_account_service.apply_account_deltas.assert_called_once_with(
            {self.account.pk: Decimal('-150.00')},
        )

        self.pending_receipt.refresh_from_db()
        self.assertEqual(
            self.pending_receipt.status,
            PendingReceiptStatus.CONVERTED,
        )
        self.assertIsNotNone(self.pending_receipt.converted_receipt_id)

        receipt = Receipt.objects.filter(
            user=self.user,
            number_receipt=54321,
        ).first()
        self.assertIsNotNone(receipt)
        if receipt is not None:
            self.assertEqual(receipt.total_sum, Decimal('150.00'))
            self.assertEqual(receipt.account.pk, self.account.pk)

    def test_review_pending_receipt_view_post_update(self) -> None:
        self.client.force_login(self.user)
        url = reverse_lazy(
            'receipts:review',
            kwargs={'pk': self.pending_receipt.pk},
        )

        data = {
            'account': str(self.account.pk),
            'receipt_date': '2023-05-20T14:30',
            'name_seller': 'Обновленный продавец',
            'retail_place': 'Магазин',
            'retail_place_address': 'Адрес магазина',
            'number_receipt': '54321',
            'total_sum': '200.00',
            'nds10': '',
            'nds20': '',
            'operation_type': '1',
            'form-TOTAL_FORMS': '2',
            'form-INITIAL_FORMS': '0',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-product_name': 'Товар 1',
            'form-0-category': 'Продукты',
            'form-0-price': '50.00',
            'form-0-quantity': '2',
            'form-0-amount': '100.00',
            'form-0-nds_type': '',
            'form-0-nds_sum': '',
            'form-1-product_name': 'Товар 2',
            'form-1-category': 'Напитки',
            'form-1-price': '100.00',
            'form-1-quantity': '1',
            'form-1-amount': '100.00',
            'form-1-nds_type': '',
            'form-1-nds_sum': '',
        }

        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)

        redirect_location = response.get('Location', '')
        self.assertIn('/receipts/review/', redirect_location)

        self.mock_account_service.apply_receipt_spend.assert_not_called()

        updated_pending_receipt = PendingReceipt.objects.get(
            pk=self.pending_receipt.pk,
        )
        receipt_data = cast(
            'dict[str, Any]',
            updated_pending_receipt.receipt_data,
        )
        self.assertEqual(receipt_data['total_sum'], '200.00')
        self.assertEqual(
            receipt_data['name_seller'],
            'Обновленный продавец',
        )

    def test_review_pending_receipt_view_post_invalid_form(self) -> None:
        self.client.force_login(self.user)
        url = reverse_lazy(
            'receipts:review',
            kwargs={'pk': self.pending_receipt.pk},
        )

        data = {
            'receipt_date': '',
            'name_seller': '',
            'total_sum': '',
        }

        response = self.client.post(url, data)
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        form = response.context['form']
        self.assertFalse(form.is_valid())
        self.assertIn('receipt_date', form.errors)

    def test_review_pending_receipt_view_insufficient_funds(self) -> None:
        self.client.force_login(self.user)
        self.mock_account_service.apply_account_deltas.side_effect = (
            ValidationError('Недостаточно средств на счете')
        )
        url = reverse_lazy(
            'receipts:review',
            kwargs={'pk': self.pending_receipt.pk},
        )

        data = {
            'account': str(self.account.pk),
            'receipt_date': '2023-05-20T14:30',
            'name_seller': 'Обновленный продавец',
            'retail_place': 'Магазин',
            'retail_place_address': 'Адрес магазина',
            'number_receipt': '54321',
            'total_sum': '150.00',
            'nds10': '',
            'nds20': '',
            'operation_type': '1',
            'form-TOTAL_FORMS': '2',
            'form-INITIAL_FORMS': '0',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-product_name': 'Товар 1',
            'form-0-category': 'Продукты',
            'form-0-price': '50.00',
            'form-0-quantity': '2',
            'form-0-amount': '100.00',
            'form-0-nds_type': '',
            'form-0-nds_sum': '',
            'form-1-product_name': 'Товар 2',
            'form-1-category': 'Напитки',
            'form-1-price': '50.00',
            'form-1-quantity': '1',
            'form-1-amount': '50.00',
            'form-1-nds_type': '',
            'form-1-nds_sum': '',
            'save': 'Сохранить',
        }

        response = self.client.post(url, data)

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'Недостаточно средств на счете')
        self.assertTrue(
            PendingReceipt.objects.filter(pk=self.pending_receipt.pk).exists(),
        )
        self.assertFalse(
            Receipt.objects.filter(
                user=self.user,
                number_receipt=54321,
            ).exists(),
        )


# The receipt review endpoint was removed; its replacement is covered by
# test_processing_log_flow.py through the automatic processing public seams.
del TestReviewPendingReceiptView


class TestProductByMonthRedirect(TestCase):
    """Старая страница часто покупаемых товаров ведёт в Аналитику чеков."""

    def test_old_products_page_redirects_permanently(self) -> None:
        for url in (
            reverse_lazy('receipts:products'),
            f'{reverse_lazy("receipts:products")}/',
        ):
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertEqual(response.status_code, 301)
                self.assertEqual(
                    response['Location'],
                    reverse_lazy('receipts:analytics'),
                )


class TestModelValidation(TestCase):
    user: ClassVar[UserType]
    account: ClassVar[Account]

    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'finance_account.yaml',
    ]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserType.objects.get(pk=1)
        cls.account = Account.objects.get(pk=1)

    def test_receipt_negative_total_sum(self) -> None:
        seller = Seller.objects.create(
            user=self.user,
            name_seller='Тестовый продавец',
        )

        receipt = Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=seller,
            receipt_date=timezone.now(),
            total_sum=Decimal('-100.00'),
        )

        self.assertEqual(receipt.total_sum, Decimal('-100.00'))

    def test_product_zero_price(self) -> None:
        product = Product.objects.create(
            user=self.user,
            product_name='Бесплатный продукт',
            price=Decimal('0.00'),
            quantity=Decimal(1),
            amount=Decimal('0.00'),
        )

        self.assertEqual(product.price, Decimal('0.00'))
        self.assertEqual(product.amount, Decimal('0.00'))

    def test_seller_empty_name(self) -> None:
        seller = Seller.objects.create(
            user=self.user,
            name_seller='',
        )

        self.assertEqual(seller.name_seller, '')

    def test_receipt_kept_when_seller_deleted(self) -> None:
        seller = Seller.objects.create(
            user=self.user,
            name_seller='Удаляемый продавец',
        )
        receipt = Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=seller,
            receipt_date=timezone.now(),
            total_sum=Decimal('100.00'),
        )

        seller.delete()
        receipt.refresh_from_db()

        self.assertIsNone(receipt.seller)


class TestReceiptOperations(TestCase):
    user: ClassVar[UserType]
    account: ClassVar[Account]
    seller: ClassVar[Seller]

    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'finance_account.yaml',
    ]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserType.objects.get(pk=1)
        cls.account = Account.objects.get(pk=1)
        cls.seller = Seller.objects.create(
            user=cls.user,
            name_seller='Тестовый продавец',
        )

    def test_receipt_operation_types(self) -> None:
        operation_types = [1, 2, 3, 4]

        for op_type in operation_types:
            receipt = Receipt.objects.create(
                user=self.user,
                account=self.account,
                seller=self.seller,
                receipt_date=timezone.now(),
                operation_type=op_type,
                total_sum=Decimal('100.00'),
            )
            self.assertEqual(receipt.operation_type, op_type)

    def test_receipt_manual_flag(self) -> None:
        receipt = Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=self.seller,
            receipt_date=timezone.now(),
            total_sum=Decimal('100.00'),
            manual=True,
        )

        self.assertTrue(receipt.manual)

    def test_receipt_nds_calculation(self) -> None:
        receipt = Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=self.seller,
            receipt_date=timezone.now(),
            total_sum=Decimal('120.00'),
            nds10=Decimal('10.91'),
            nds20=Decimal('0.00'),
        )

        self.assertEqual(receipt.nds10, Decimal('10.91'))
        self.assertEqual(receipt.nds20, Decimal('0.00'))


class TestReceiptPermissions(TestCase):
    user1: ClassVar[UserType]
    user2: ClassVar[UserType]
    account1: ClassVar[Account]
    account2: ClassVar[Account]
    seller1: ClassVar[Seller]
    seller2: ClassVar[Seller]

    fixtures: ClassVar[list[str]] = [  # type: ignore[misc]
        'users.yaml',
        'finance_account.yaml',
    ]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user1 = UserType.objects.get(pk=1)
        cls.user2 = UserType.objects.create_user(
            username='testuser2',
            email='test2@example.com',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.account1 = Account.objects.get(pk=1)
        cls.account2 = Account.objects.create(
            user=cls.user2,
            name_account='Счет пользователя 2',
            balance=Decimal('1000.00'),
        )
        cls.seller1 = Seller.objects.create(
            user=cls.user1,
            name_seller='Продавец пользователя 1',
        )
        cls.seller2 = Seller.objects.create(
            user=cls.user2,
            name_seller='Продавец пользователя 2',
        )

    def test_user_can_only_see_own_receipts(self) -> None:
        receipt1 = Receipt.objects.create(
            user=self.user1,
            account=self.account1,
            seller=self.seller1,
            receipt_date=timezone.now(),
            total_sum=Decimal('100.00'),
        )
        self.client.force_login(self.user1)
        response = self.client.get(reverse_lazy('receipts:list'))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

        receipts = response.context['receipts']
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0], receipt1)

    def test_user_can_only_see_own_sellers(self) -> None:
        self.client.force_login(self.user1)
        response = self.client.get(reverse_lazy('receipts:list'))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)

        seller_form = response.context['receipt_form'].fields['seller']
        seller_queryset = seller_form.queryset
        self.assertEqual(len(seller_queryset), 1)
        self.assertEqual(seller_queryset[0], self.seller1)

    def test_user_can_only_see_own_accounts(self) -> None:
        self.client.force_login(self.user1)
        response = self.client.get(reverse_lazy('receipts:list'))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        account_form = response.context['receipt_form'].fields['account']
        account_queryset = account_form.queryset
        self.assertEqual(len(account_queryset), 2)
        for account in account_queryset:
            self.assertEqual(account.user, self.user1)
        self.assertNotIn(self.account2, account_queryset)

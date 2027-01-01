from decimal import Decimal
from typing import ClassVar

from django.test import Client, TestCase
from django.urls import reverse

from hasta_la_vista_money.constants import RECEIPT_OPERATION_PURCHASE
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.receipts.models import Product, Receipt, Seller
from hasta_la_vista_money.receipts.services.receipt_creator import (
    receipt_balance_delta,
)
from hasta_la_vista_money.users.models import User


class ReceiptBalanceDeltaTest(TestCase):
    def test_all_fns_operation_directions(self) -> None:
        cases = (
            (1, Decimal('-100.00')),
            (2, Decimal('100.00')),
            (3, Decimal('100.00')),
            (4, Decimal('-100.00')),
        )
        for operation_type, expected in cases:
            with self.subTest(operation_type=operation_type):
                self.assertEqual(
                    receipt_balance_delta(
                        operation_type,
                        Decimal('100.00'),
                    ),
                    expected,
                )

    def test_unknown_operation_type_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            receipt_balance_delta(None, Decimal('100.00'))


class ReceiptUpdateViewTest(TestCase):
    """Test cases for receipt update functionality.

    Tests receipt update with account balance verification.
    """

    user: ClassVar[User]
    seller: ClassVar[Seller]
    product1: ClassVar[Product]
    product2: ClassVar[Product]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='testuser',
            email='test@example.com',
            password='testpass123',  # nosec B106: test-only password
            is_active=True,
            is_superuser=True,
        )
        cls.seller = Seller.objects.create(
            user=cls.user,
            name_seller='Тестовый магазин',
        )
        cls.product1 = Product.objects.create(
            user=cls.user,
            product_name='Товар 1',
            price=Decimal('100.00'),
            quantity=Decimal('2.00'),
            amount=Decimal('200.00'),
        )
        cls.product2 = Product.objects.create(
            user=cls.user,
            product_name='Товар 2',
            price=Decimal('150.00'),
            quantity=Decimal('1.00'),
            amount=Decimal('150.00'),
        )

    def setUp(self) -> None:
        """Set up test data."""
        self.account1 = Account.objects.create(
            user=self.user,
            name_account='Основной счёт',
            balance=Decimal('10000.00'),
            type_account='Debit',
            currency='RUB',
        )

        self.account2 = Account.objects.create(
            user=self.user,
            name_account='Дополнительный счёт',
            balance=Decimal('5000.00'),
            type_account='Debit',
            currency='RUB',
        )

        self.receipt = Receipt.objects.create(
            user=self.user,
            seller=self.seller,
            account=self.account1,
            receipt_date='2024-01-15 12:00:00',
            number_receipt=12345,
            operation_type=RECEIPT_OPERATION_PURCHASE,
            total_sum=Decimal('350.00'),
            manual=True,
        )

        self.receipt.product.add(self.product1, self.product2)

        self.account1.balance -= self.receipt.total_sum
        self.account1.save()

        self.initial_balance = self.account1.balance

        self.client = Client()
        self.client.force_login(self.user)

    def tearDown(self) -> None:
        pass

    def test_receipt_update_increase_amount_same_account(self) -> None:
        """Test receipt amount increase on the same account."""
        initial_balance = self.initial_balance

        update_data = {
            'seller': self.seller.pk,
            'account': self.account1.pk,
            'receipt_date': '2024-01-15 12:00:00',
            'number_receipt': 12345,
            'operation_type': 1,
            'nds10': '0.00',
            'nds20': '0.00',
            'total_sum': '500.00',
            'form-TOTAL_FORMS': '2',
            'form-INITIAL_FORMS': '0',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-product_name': 'Товар 1',
            'form-0-price': '100.00',
            'form-0-quantity': '3.00',
            'form-0-amount': '300.00',
            'form-1-product_name': 'Товар 2',
            'form-1-price': '200.00',
            'form-1-quantity': '1.00',
            'form-1-amount': '200.00',
        }

        url = reverse('receipts:update', kwargs={'pk': self.receipt.pk})
        response = self.client.post(url, data=update_data, follow=True)

        self.assertEqual(response.status_code, 200)

        self.account1.refresh_from_db()
        self.receipt.refresh_from_db()

        expected_balance = initial_balance - Decimal('150.00')
        self.assertEqual(self.account1.balance, expected_balance)

        self.assertEqual(self.receipt.total_sum, Decimal('500.00'))

    def test_receipt_update_decrease_amount_same_account(self) -> None:
        """Test receipt amount decrease on the same account."""
        initial_balance = self.initial_balance

        update_data = {
            'seller': self.seller.pk,
            'account': self.account1.pk,
            'receipt_date': '2024-01-15 12:00:00',
            'number_receipt': 12345,
            'operation_type': 1,
            'total_sum': '200.00',
            'form-TOTAL_FORMS': '1',
            'form-INITIAL_FORMS': '0',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-product_name': 'Товар 1',
            'form-0-price': '100.00',
            'form-0-quantity': '2.00',
            'form-0-amount': '200.00',
        }

        response = self.client.post(
            reverse('receipts:update', kwargs={'pk': self.receipt.pk}),
            data=update_data,
            follow=True,
        )

        self.assertEqual(response.status_code, 200)

        self.account1.refresh_from_db()
        self.receipt.refresh_from_db()

        expected_balance = initial_balance + Decimal('150.00')
        self.assertEqual(self.account1.balance, expected_balance)

        self.assertEqual(self.receipt.total_sum, Decimal('200.00'))

    def test_receipt_update_change_account(self) -> None:
        """Test receipt account change."""
        initial_balance1 = self.initial_balance
        initial_balance2 = self.account2.balance

        update_data = {
            'seller': self.seller.pk,
            'account': self.account2.pk,
            'receipt_date': '2024-01-15 12:00:00',
            'number_receipt': 12345,
            'operation_type': 1,
            'total_sum': '350.00',
            'form-TOTAL_FORMS': '2',
            'form-INITIAL_FORMS': '0',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-product_name': 'Товар 1',
            'form-0-price': '100.00',
            'form-0-quantity': '2.00',
            'form-0-amount': '200.00',
            'form-1-product_name': 'Товар 2',
            'form-1-price': '150.00',
            'form-1-quantity': '1.00',
            'form-1-amount': '150.00',
        }

        response = self.client.post(
            reverse('receipts:update', kwargs={'pk': self.receipt.pk}),
            data=update_data,
            follow=True,
        )

        self.assertEqual(response.status_code, 200)

        self.account1.refresh_from_db()
        self.account2.refresh_from_db()
        self.receipt.refresh_from_db()

        expected_balance1 = initial_balance1 + Decimal('350.00')
        self.assertEqual(self.account1.balance, expected_balance1)

        expected_balance2 = initial_balance2 - Decimal('350.00')
        self.assertEqual(self.account2.balance, expected_balance2)

        self.assertEqual(self.receipt.account, self.account2)

    def test_receipt_update_change_account_and_amount(self) -> None:
        """Test receipt account and amount change simultaneously."""
        initial_balance1 = self.initial_balance
        initial_balance2 = self.account2.balance

        update_data = {
            'seller': self.seller.pk,
            'account': self.account2.pk,
            'receipt_date': '2024-01-15 12:00:00',
            'number_receipt': 12345,
            'operation_type': 1,
            'total_sum': '500.00',
            'form-TOTAL_FORMS': '2',
            'form-INITIAL_FORMS': '0',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-product_name': 'Товар 1',
            'form-0-price': '100.00',
            'form-0-quantity': '3.00',
            'form-0-amount': '300.00',
            'form-1-product_name': 'Товар 2',
            'form-1-price': '200.00',
            'form-1-quantity': '1.00',
            'form-1-amount': '200.00',
        }

        response = self.client.post(
            reverse('receipts:update', kwargs={'pk': self.receipt.pk}),
            data=update_data,
            follow=True,
        )

        self.assertEqual(response.status_code, 200)

        self.account1.refresh_from_db()
        self.account2.refresh_from_db()
        self.receipt.refresh_from_db()

        expected_balance1 = initial_balance1 + Decimal('350.00')
        self.assertEqual(self.account1.balance, expected_balance1)

        expected_balance2 = initial_balance2 - Decimal('500.00')
        self.assertEqual(self.account2.balance, expected_balance2)

        self.assertEqual(self.receipt.account, self.account2)
        self.assertEqual(self.receipt.total_sum, Decimal('500.00'))

    def test_receipt_update_no_changes(self) -> None:
        """Test receipt update without changes."""
        initial_balance = self.initial_balance

        update_data = {
            'seller': self.seller.pk,
            'account': self.account1.pk,
            'receipt_date': '2024-01-15 12:00:00',
            'number_receipt': 12345,
            'operation_type': 1,
            'total_sum': '350.00',
            'form-TOTAL_FORMS': '2',
            'form-INITIAL_FORMS': '0',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-product_name': 'Товар 1',
            'form-0-price': '100.00',
            'form-0-quantity': '2.00',
            'form-0-amount': '200.00',
            'form-1-product_name': 'Товар 2',
            'form-1-price': '150.00',
            'form-1-quantity': '1.00',
            'form-1-amount': '150.00',
        }

        response = self.client.post(
            reverse('receipts:update', kwargs={'pk': self.receipt.pk}),
            data=update_data,
            follow=True,
        )

        self.assertEqual(response.status_code, 200)

        self.account1.refresh_from_db()

        self.assertEqual(self.account1.balance, initial_balance)

    def test_receipt_update_unauthorized_user(self) -> None:
        """Test receipt update attempt by unauthorized user."""
        other_user = User.objects.create_user(
            username='otheruser',
            email='other@example.com',
            password='otherpass123',  # nosec B106: test-only password
        )

        other_receipt = Receipt.objects.create(
            user=other_user,
            seller=self.seller,
            account=self.account1,
            receipt_date='2024-01-15 12:00:00',
            number_receipt=54321,
            operation_type=RECEIPT_OPERATION_PURCHASE,
            total_sum=Decimal('100.00'),
            manual=True,
        )

        response = self.client.get(
            reverse('receipts:update', kwargs={'pk': other_receipt.pk}),
        )

        self.assertEqual(response.status_code, 404)

    def test_receipt_update_form_excludes_deposit_accounts(self) -> None:
        """Deposit accounts must not be selectable on receipt update."""
        deposit_account = Account.objects.create_deposit(
            user=self.user,
            name_account='Вклад',
            bank=self.account1.bank,
            currency='RUB',
            balance=Decimal('1000.00'),
        )

        response = self.client.get(
            reverse('receipts:update', kwargs={'pk': self.receipt.pk}),
        )

        account_queryset = response.context['form'].fields['account'].queryset
        self.assertNotIn(deposit_account, account_queryset)
        self.assertIn(self.account1, account_queryset)

    def test_receipt_update_invalid_form(self) -> None:
        """Test receipt update with invalid data."""
        initial_balance = self.initial_balance

        update_data = {
            'seller': self.seller.pk,
            'account': self.account1.pk,
            'receipt_date': '2024-01-15 12:00:00',
            'number_receipt': 12345,
            'operation_type': 1,
            'total_sum': '100.00',
            'form-TOTAL_FORMS': '1',
            'form-INITIAL_FORMS': '0',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-product_name': 'Товар 1',
            'form-0-price': 'invalid_price',
            'form-0-quantity': '1.00',
            'form-0-amount': '100.00',
        }

        response = self.client.post(
            reverse('receipts:update', kwargs={'pk': self.receipt.pk}),
            data=update_data,
            follow=True,
        )

        self.assertEqual(response.status_code, 200)

        self.account1.refresh_from_db()

        self.assertEqual(self.account1.balance, initial_balance)

    def test_receipt_update_decimal_quantities(self) -> None:
        """Test receipt update with decimal quantities."""
        initial_balance = self.initial_balance

        update_data = {
            'seller': self.seller.pk,
            'account': self.account1.pk,
            'receipt_date': '2024-01-15 12:00:00',
            'number_receipt': 12345,
            'operation_type': 1,
            'total_sum': '175.00',
            'form-TOTAL_FORMS': '2',
            'form-INITIAL_FORMS': '0',
            'form-MIN_NUM_FORMS': '0',
            'form-MAX_NUM_FORMS': '1000',
            'form-0-product_name': 'Товар 1',
            'form-0-price': '100.00',
            'form-0-quantity': '0.70',
            'form-0-amount': '70.00',
            'form-1-product_name': 'Товар 2',
            'form-1-price': '150.00',
            'form-1-quantity': '0.70',
            'form-1-amount': '105.00',
        }

        response = self.client.post(
            reverse('receipts:update', kwargs={'pk': self.receipt.pk}),
            data=update_data,
            follow=True,
        )

        self.assertEqual(response.status_code, 200)

        self.account1.refresh_from_db()
        self.receipt.refresh_from_db()

        expected_balance = initial_balance + Decimal('175.00')
        self.assertEqual(self.account1.balance, expected_balance)

        self.assertEqual(self.receipt.total_sum, Decimal('175.00'))

        products = self.receipt.product.all()
        self.assertEqual(len(products), 2)

        product1 = products.filter(product_name='Товар 1').first()
        self.assertIsNotNone(product1)
        if product1 is None:
            msg = 'product1 should not be None'
            raise ValueError(msg)
        self.assertEqual(product1.quantity, Decimal('0.70'))
        self.assertEqual(product1.amount, Decimal('70.00'))

        product2 = products.filter(product_name='Товар 2').first()
        self.assertIsNotNone(product2)
        if product2 is None:
            msg = 'product2 should not be None'
            raise ValueError(msg)
        self.assertEqual(product2.quantity, Decimal('0.70'))
        self.assertEqual(product2.amount, Decimal('105.00'))

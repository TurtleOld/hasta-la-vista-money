"""Tests for finance account APIs."""

from decimal import Decimal
from typing import ClassVar

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User


class TestAccountAPI(TestCase):
    """Test cases for Account API endpoints."""

    user: ClassVar[User]
    bank: ClassVar[Bank]
    account: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='testuser',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.bank = Bank.objects.get(code='SBERBANK')
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Test Account',
            balance=Decimal('1000.00'),
            currency='RUB',
            bank=cls.bank,
        )

    def setUp(self) -> None:
        """Set up test data."""
        self.client = APIClient()
        self.refresh = RefreshToken.for_user(self.user)
        self.access_token = str(self.refresh.access_token)

    def test_account_api_list_authenticated(self) -> None:
        """Test account API list endpoint for authenticated user."""
        url = reverse('finance_account:api_list')
        self.client.force_authenticate(user=self.user)  # type: ignore[attr-defined]
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('results', data)
        self.assertIn('count', data)
        self.assertIsInstance(data['results'], list)

    def test_account_api_list_unauthenticated(self) -> None:
        """Test account API list endpoint for unauthenticated user."""
        url = reverse('finance_account:api_list')
        response = self.client.get(url)

        self.assertIn(response.status_code, [401, 403])

    def test_account_api_create_authenticated(self) -> None:
        """Test account API create endpoint for authenticated user."""
        url = reverse('finance_account:api_list')

        data = {
            'name_account': 'New Account',
            'balance': Decimal('500.00'),
            'currency': 'USD',
            'bank': self.bank.pk,
        }

        self.client.force_authenticate(user=self.user)  # type: ignore[attr-defined]
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, 201)

        response_data = response.json()
        self.assertEqual(response_data['name_account'], 'New Account')
        self.assertEqual(response_data['balance'], '500.00')
        self.assertEqual(response_data['currency'], 'USD')

    def test_account_api_create_unauthenticated(self) -> None:
        """Test account API create endpoint for unauthenticated user."""
        url = reverse('finance_account:api_list')

        data = {
            'name_account': 'New Account',
            'balance': Decimal('500.00'),
            'currency': 'USD',
            'type_account': 'Debit',
        }

        response = self.client.post(url, data, format='json')
        self.assertIn(response.status_code, [401, 403])

    def test_account_api_create_invalid_data(self) -> None:
        """Test account API create with invalid data."""
        url = reverse('finance_account:api_list')

        data = {
            'name_account': '',
            'balance': Decimal('500.00'),
        }

        self.client.force_authenticate(user=self.user)  # type: ignore[attr-defined]
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, 400)

    def test_account_api_create_credit_account(self) -> None:
        """Test account API create credit account."""
        url = reverse('finance_account:api_list')

        data = {
            'name_account': 'Credit Card',
            'type_account': 'Credit',
            'bank': self.bank.pk,
            'limit_credit': Decimal('10000.00'),
            'payment_due_date': '2024-12-31',
            'grace_period_days': 30,
            'balance': Decimal('0.00'),
            'currency': 'RUB',
        }

        self.client.force_authenticate(user=self.user)  # type: ignore[attr-defined]
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, 201)

        response_data = response.json()
        self.assertEqual(response_data['name_account'], 'Credit Card')
        self.assertEqual(response_data['type_account'], 'Credit')

    def test_account_api_rejects_deposit_creation(self) -> None:
        url = reverse('finance_account:api_list')
        self.client.force_authenticate(user=self.user)  # type: ignore[attr-defined]

        response = self.client.post(
            url,
            {
                'name_account': 'Deposit bypass',
                'type_account': 'Deposit',
                'bank': self.bank.pk,
                'balance': '1000.00',
                'currency': 'RUB',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(
            Account.objects.filter(name_account='Deposit bypass').exists(),
        )

    def test_account_api_patch_currency_without_movements(self) -> None:
        url = reverse(
            'finance_account:api_detail',
            kwargs={'pk': self.account.pk},
        )
        self.client.force_authenticate(user=self.user)  # type: ignore[attr-defined]

        response = self.client.patch(url, {'currency': 'USD'}, format='json')

        self.assertEqual(response.status_code, 200)
        self.account.refresh_from_db()
        self.assertEqual(self.account.currency, 'USD')

    def test_account_api_patch_currency_with_movements_is_rejected(
        self,
    ) -> None:
        Transaction.objects.create(
            type=TransactionType.EXPENSE,
            user=self.user,
            account=self.account,
            category=Category.objects.create(
                user=self.user,
                name='Food',
                type=TransactionType.EXPENSE,
            ),
            amount=Decimal('10.00'),
            date=timezone.now(),
        )
        url = reverse(
            'finance_account:api_detail',
            kwargs={'pk': self.account.pk},
        )
        self.client.force_authenticate(user=self.user)  # type: ignore[attr-defined]

        response = self.client.patch(url, {'currency': 'USD'}, format='json')

        self.assertEqual(response.status_code, 400)
        self.account.refresh_from_db()
        self.assertEqual(self.account.currency, 'RUB')

    def test_account_api_patch_balance_does_not_change_balance(self) -> None:
        """PATCH must not rewrite the balance via the account API."""
        url = reverse(
            'finance_account:api_detail',
            kwargs={'pk': self.account.pk},
        )
        self.client.force_authenticate(user=self.user)  # type: ignore[attr-defined]

        response = self.client.patch(
            url,
            {'balance': '999999.00'},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.00'))

    def test_account_api_filter_by_user(self) -> None:
        """Test account API filtering by user."""
        other_user = User.objects.create_user(
            username='otheruser',
            password='testpass123',  # nosec B106: test-only password
        )
        Account.objects.create(
            user=other_user,
            name_account='Other Account',
            balance=Decimal('500.00'),
            currency='RUB',
        )

        url = reverse('finance_account:api_list')
        self.client.force_authenticate(user=self.user)  # type: ignore[attr-defined]
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('results', data)
        results = data['results']
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['name_account'], 'Test Account')

    def test_account_api_multiple_accounts(self) -> None:
        """Test account API with multiple accounts."""
        Account.objects.create(
            user=self.user,
            name_account='Second Account',
            balance=Decimal('2000.00'),
            currency='USD',
        )

        url = reverse('finance_account:api_list')
        self.client.force_authenticate(user=self.user)  # type: ignore[attr-defined]
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('results', data)
        results = data['results']
        self.assertEqual(len(results), 2)

    def test_account_api_content_type(self) -> None:
        """Test account API content type."""
        url = reverse('finance_account:api_list')
        self.client.force_authenticate(user=self.user)  # type: ignore[attr-defined]
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/json')

    def test_account_api_throttling(self) -> None:
        """Test account API throttling."""
        url = reverse('finance_account:api_list')
        self.client.force_authenticate(user=self.user)  # type: ignore[attr-defined]

        # Make multiple requests to test throttling
        for _ in range(5):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)

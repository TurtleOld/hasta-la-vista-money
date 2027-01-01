"""Tests for finance account serializers."""

from decimal import Decimal
from typing import ClassVar

from django.contrib.auth.models import AnonymousUser
from django.test import TestCase
from django.test.client import RequestFactory
from rest_framework import serializers as drf_serializers

from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.finance_account.serializers import AccountSerializer
from hasta_la_vista_money.users.models import User


class TestAccountSerializer(TestCase):
    """Test cases for AccountSerializer."""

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
            balance=Decimal('1000.50'),
            currency='RUB',
            type_account='Debit',
            bank=cls.bank,
        )

    def setUp(self) -> None:
        """Set up test data."""
        self.request_factory = RequestFactory()

    def test_account_serializer_fields(self) -> None:
        """Test AccountSerializer field structure."""
        serializer = AccountSerializer(self.account)
        data = serializer.data

        expected_fields = {
            'id',
            'name_account',
            'balance',
            'currency',
            'type_account',
            'type_account_display',
            'bank',
            'limit_credit',
            'payment_due_date',
            'grace_period_days',
            'user_username',
            'url',
            'delete_url',
            'is_foreign',
        }

        self.assertEqual(set(data.keys()), expected_fields)

    def test_account_serializer_data_values(self) -> None:
        """Test AccountSerializer data values."""
        serializer = AccountSerializer(self.account)
        data = serializer.data

        self.assertEqual(data['id'], self.account.pk)
        self.assertEqual(data['name_account'], 'Test Account')
        self.assertEqual(data['balance'], '1000.50')
        self.assertEqual(data['currency'], 'RUB')
        self.assertEqual(data['type_account'], 'Debit')

    def test_is_foreign_requires_request_context_or_defaults_safe(self) -> None:
        serializer_without_context = AccountSerializer(self.account)
        self.assertFalse(serializer_without_context.data['is_foreign'])

        request = self.request_factory.get('/api/v1/finance-account/')
        request.user = self.user
        serializer_with_context = AccountSerializer(
            self.account,
            context={'request': request},
        )
        self.assertFalse(serializer_with_context.data['is_foreign'])

        unauth_request = self.request_factory.get('/api/v1/finance-account/')
        unauth_request.user = AnonymousUser()
        serializer_with_unauth_context = AccountSerializer(
            self.account,
            context={'request': unauth_request},
        )
        self.assertFalse(serializer_with_unauth_context.data['is_foreign'])

    def test_create_requires_request_context(self) -> None:
        data = {
            'name_account': 'New Account',
            'balance': '10.00',
            'currency': 'RUB',
            'type_account': 'Debit',
            'bank': self.bank.pk,
        }
        serializer = AccountSerializer(data=data)
        self.assertTrue(serializer.is_valid(), serializer.errors)

        with self.assertRaises(drf_serializers.ValidationError):
            serializer.save()

    def test_account_serializer_with_credit_account(self) -> None:
        """Test AccountSerializer with credit account."""
        credit_account = Account.objects.create(
            user=self.user,
            name_account='Credit Card',
            balance=Decimal('-500.00'),
            currency='USD',
            type_account='CREDIT',
            bank=self.bank,
            limit_credit=Decimal('5000.00'),
        )

        serializer = AccountSerializer(credit_account)
        data = serializer.data

        self.assertEqual(data['name_account'], 'Credit Card')
        self.assertEqual(data['balance'], '-500.00')
        self.assertEqual(data['currency'], 'USD')
        self.assertEqual(data['type_account'], 'CREDIT')

    def test_account_serializer_with_zero_balance(self) -> None:
        """Test AccountSerializer with zero balance."""
        zero_account = Account.objects.create(
            user=self.user,
            name_account='Zero Account',
            balance=Decimal('0.00'),
            currency='EUR',
            type_account='Debit',
        )

        serializer = AccountSerializer(zero_account)
        data = serializer.data

        self.assertEqual(data['balance'], '0.00')
        self.assertEqual(data['currency'], 'EUR')

    def test_account_serializer_read_only_fields(self) -> None:
        """Test that AccountSerializer fields are not read-only."""
        serializer = AccountSerializer()

        writable_fields = ['name_account', 'balance', 'currency']
        for field_name in writable_fields:
            field = serializer.fields[field_name]
            self.assertFalse(
                field.read_only,
                f'Field {field_name} should be writable',
            )

    def test_balance_read_only_currency_writable_when_empty(self) -> None:
        """Balance is read-only; currency is writable on an empty account."""
        serializer = AccountSerializer(
            self.account,
            data={'balance': '999999.00', 'currency': 'USD'},
            partial=True,
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

        serializer.save()

        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.50'))
        self.assertEqual(self.account.currency, 'USD')

    def test_account_serializer_multiple_accounts(self) -> None:
        """Test AccountSerializer with multiple accounts."""
        account2 = Account.objects.create(
            user=self.user,
            name_account='Second Account',
            balance=Decimal('2500.75'),
            currency='USD',
            type_account='Debit',
        )

        serializer1 = AccountSerializer(self.account)
        serializer2 = AccountSerializer(account2)

        data1 = serializer1.data
        data2 = serializer2.data

        self.assertNotEqual(data1['id'], data2['id'])
        self.assertNotEqual(data1['name_account'], data2['name_account'])
        self.assertNotEqual(data1['balance'], data2['balance'])
        self.assertNotEqual(data1['currency'], data2['currency'])

    def test_account_serializer_created_at_format(self) -> None:
        """Test AccountSerializer doesn't include created_at field."""
        serializer = AccountSerializer(self.account)
        data = serializer.data

        self.assertNotIn('created_at', data)

    def test_account_serializer_invalid_input_parametrized(self) -> None:
        """Test parametrized validation with invalid and boundary data.

        Tests various invalid and boundary values for create/update.
        """
        testcases: list[tuple[dict[str, object], list[str]]] = [
            (
                {},
                [
                    'name_account',
                    'balance',
                    'currency',
                    'type_account',
                    'bank',
                ],
            ),
            (
                {
                    'balance': '100.00',
                    'currency': 'RUB',
                    'type_account': 'Debit',
                    'bank': self.bank.pk,
                },
                ['name_account'],
            ),
            (
                {
                    'name_account': 'Test',
                    'currency': 'RUB',
                    'type_account': 'Debit',
                    'bank': self.bank.pk,
                },
                ['balance'],
            ),
            (
                {
                    'name_account': 'Test',
                    'balance': '10.00',
                    'type_account': 'Debit',
                    'bank': self.bank.pk,
                },
                ['currency'],
            ),
            (
                {
                    'name_account': 'Test',
                    'currency': 'RUB',
                    'type_account': 'Debit',
                    'balance': 'oops',
                    'bank': self.bank.pk,
                },
                ['balance'],
            ),
            (
                {
                    'name_account': 'Test',
                    'currency': 'SOMETHING',
                    'type_account': 'Debit',
                    'balance': '10.00',
                    'bank': self.bank.pk,
                },
                ['currency'],
            ),
            (
                {
                    'name_account': 'Test',
                    'currency': 'USD',
                    'type_account': 'BADTYPE',
                    'balance': '10.00',
                    'bank': self.bank.pk,
                },
                ['type_account'],
            ),
            (
                {
                    'name_account': 'Test',
                    'currency': 'USD',
                    'type_account': 'Debit',
                    'balance': '-5.00',
                    'bank': self.bank.pk,
                },
                [],
            ),
        ]
        for data, fields in testcases:
            with self.subTest(data=data):
                serializer = AccountSerializer(data=data)
                valid = serializer.is_valid()
                if not valid:
                    for f in fields:
                        self.assertIn(f, serializer.errors)
                else:
                    # Если ошибок не ожидается, всё должно быть валидно
                    self.assertTrue(valid)

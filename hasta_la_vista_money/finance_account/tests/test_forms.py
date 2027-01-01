"""Tests for finance account forms."""

from decimal import Decimal
from typing import ClassVar

from django.db import models
from django.forms import ChoiceField, ModelChoiceField
from django.test import TestCase
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.constants import (
    ACCOUNT_TYPE_CREDIT,
    ACCOUNT_TYPE_CREDIT_CARD,
    ACCOUNT_TYPE_DEBIT_CARD,
    ACCOUNT_TYPE_DEPOSIT,
)
from hasta_la_vista_money.finance_account.forms import (
    AddAccountForm,
    TransferMoneyAccountForm,
)
from hasta_la_vista_money.finance_account.models import (
    Account,
    Bank,
    TransferMoneyLog,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User


class TestAddAccountForm(TestCase):
    """Test cases for AddAccountForm."""

    user: ClassVar[User]
    sberbank: ClassVar[Bank]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='testuser',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.sberbank = Bank.objects.get(code='SBERBANK')

    def setUp(self) -> None:
        """Set up test data."""

    def test_form_initialization(self) -> None:
        """Test form initialization with default values."""
        form = AddAccountForm()

        self.assertEqual(
            form.fields['type_account'].initial,
            Account.TYPE_ACCOUNT_LIST[1][0],
        )
        self.assertIsInstance(
            Account._meta.get_field('bank'),
            models.ForeignKey,
        )
        type_field = form.fields['type_account']
        if not isinstance(type_field, ChoiceField):
            self.fail('type_account must be a ChoiceField')
        self.assertFalse(type_field.valid_value(ACCOUNT_TYPE_DEPOSIT))

        for field in form.fields.values():
            if hasattr(field.widget, 'attrs'):
                self.assertIn(
                    'rounded-xl',
                    field.widget.attrs.get('class', ''),
                )

    def test_form_validation_valid_data(self) -> None:
        """Test form validation with valid data."""
        form_data = {
            'name_account': 'Test Account',
            'type_account': 'Debit',
            'balance': Decimal('1000.00'),
            'currency': 'RUB',
        }
        form = AddAccountForm(data=form_data)
        self.assertTrue(form.is_valid())

    def test_form_validation_credit_account_valid(self) -> None:
        """Test form validation for credit account with all required fields."""
        form_data = {
            'name_account': 'Credit Card',
            'type_account': ACCOUNT_TYPE_CREDIT,
            'bank': self.sberbank.pk,
            'limit_credit': Decimal('10000.00'),
            'payment_due_date': timezone.now().date(),
            'grace_period_days': 30,
            'balance': Decimal('0.00'),
            'currency': 'RUB',
        }
        form = AddAccountForm(data=form_data)
        self.assertTrue(form.is_valid())

    def test_form_validation_credit_account_missing_fields(self) -> None:
        """Test form validation for credit account with missing fields."""
        form_data = {
            'name_account': 'Credit Card',
            'type_account': ACCOUNT_TYPE_CREDIT,
            'balance': Decimal('0.00'),
            'currency': 'RUB',
        }
        form = AddAccountForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn('__all__', form.errors)

    def test_form_validation_missing_required_fields(self) -> None:
        """Test form validation with missing required fields."""
        form_data = {
            'name_account': 'Test Account',
            'balance': Decimal('1000.00'),
        }
        form = AddAccountForm(data=form_data)
        self.assertFalse(form.is_valid())

    def test_form_validation_invalid_currency(self) -> None:
        """Test form validation with invalid currency."""
        form_data = {
            'name_account': 'Test Account',
            'type_account': 'Debit',
            'balance': Decimal('1000.00'),
            'currency': 'INVALID',
        }
        form = AddAccountForm(data=form_data)
        self.assertFalse(form.is_valid())

    def test_form_validation_negative_balance(self) -> None:
        """Test form validation with negative balance."""
        form_data = {
            'name_account': 'Test Account',
            'type_account': 'Debit',
            'balance': Decimal('-1000.00'),
            'currency': 'RUB',
        }
        form = AddAccountForm(data=form_data)
        self.assertFalse(form.is_valid())

    def test_form_save(self) -> None:
        """Test form save functionality."""
        form_data = {
            'name_account': 'Test Account',
            'type_account': 'Debit',
            'balance': Decimal('1000.00'),
            'currency': 'RUB',
        }
        form = AddAccountForm(data=form_data)
        self.assertTrue(form.is_valid())

        account = form.save(commit=False)
        account.user = self.user
        account.save()

        self.assertEqual(account.name_account, 'Test Account')
        self.assertEqual(account.balance, Decimal('1000.00'))
        self.assertEqual(account.currency, 'RUB')

    def test_form_save_with_commit(self) -> None:
        """Test form save with commit=True."""
        form_data = {
            'name_account': 'Test Account',
            'type_account': 'Debit',
            'balance': Decimal('1000.00'),
            'currency': 'RUB',
        }
        form = AddAccountForm(data=form_data)
        self.assertTrue(form.is_valid())

        account = form.save(commit=True)
        self.assertIsInstance(account, Account)
        self.assertEqual(account.name_account, 'Test Account')

    def _credit_data(self, **overrides: object) -> dict[str, object]:
        data: dict[str, object] = {
            'name_account': 'Карта',
            'type_account': ACCOUNT_TYPE_CREDIT_CARD,
            'bank': self.sberbank.pk,
            'limit_credit': Decimal('100000.00'),
            'payment_due_date': '2026-12-31',
            'grace_period_days': 120,
            'balance': Decimal('1000.00'),
            'currency': 'RUB',
        }
        data.update(overrides)
        return data

    def test_switch_to_credit_rejected_when_account_has_income(self) -> None:
        account = Account.objects.create(
            user=self.user,
            name_account='Дебет',
            type_account=ACCOUNT_TYPE_DEBIT_CARD,
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        category = Category.objects.create(
            user=self.user,
            name='Доход',
            type=TransactionType.INCOME,
        )
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=category,
            type=TransactionType.INCOME,
            amount=Decimal('100.00'),
            date=timezone.now(),
        )
        form = AddAccountForm(
            data=self._credit_data(),
            instance=account,
            user=self.user,
        )
        self.assertFalse(form.is_valid())
        self.assertIn('type_account', form.errors)

    def test_switch_to_credit_allowed_without_income(self) -> None:
        account = Account.objects.create(
            user=self.user,
            name_account='Дебет',
            type_account=ACCOUNT_TYPE_DEBIT_CARD,
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        form = AddAccountForm(
            data=self._credit_data(),
            instance=account,
            user=self.user,
        )
        self.assertTrue(form.is_valid(), msg=form.errors)
        saved = form.save(commit=False)
        self.assertEqual(saved.type_account, ACCOUNT_TYPE_CREDIT_CARD)

    def test_switch_credit_to_debit_allowed(self) -> None:
        account = Account.objects.create(
            user=self.user,
            name_account='Кредитка',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        form = AddAccountForm(
            data={
                'name_account': 'Кредитка',
                'type_account': ACCOUNT_TYPE_DEBIT_CARD,
                'balance': Decimal('1000.00'),
                'currency': 'RUB',
            },
            instance=account,
            user=self.user,
        )
        self.assertTrue(form.is_valid(), msg=form.errors)

    def _debit_data(self, account_number: str) -> dict[str, object]:
        return {
            'name_account': 'Дебетовая',
            'type_account': 'Debit',
            'balance': Decimal('0.00'),
            'currency': 'RUB',
            'account_number': account_number,
        }

    def test_account_number_saved(self) -> None:
        form = AddAccountForm(
            data=self._debit_data('40817810000000000001'),
            user=self.user,
        )
        self.assertTrue(form.is_valid(), msg=form.errors)
        account = form.save()
        self.assertEqual(account.account_number, '40817810000000000001')

    def test_blank_account_number_stored_as_null(self) -> None:
        form = AddAccountForm(data=self._debit_data(''), user=self.user)
        self.assertTrue(form.is_valid(), msg=form.errors)
        self.assertIsNone(form.save().account_number)

    def test_account_number_must_be_twenty_digits(self) -> None:
        for value in ('4081781000000000000A', '408178100'):
            form = AddAccountForm(
                data=self._debit_data(value),
                user=self.user,
            )
            self.assertFalse(form.is_valid(), msg=value)
            self.assertIn('account_number', form.errors)

    def test_account_number_taken_by_another_user(self) -> None:
        other = User.objects.create_user(username='other')
        Account.objects.create(
            user=other,
            name_account='Чужой',
            account_number='40817810000000000001',
        )
        form = AddAccountForm(
            data=self._debit_data('40817810000000000001'),
            user=self.user,
        )
        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors['account_number'],
            ['Номер счёта уже используется'],
        )

    def test_edit_keeps_own_account_number(self) -> None:
        account = Account.objects.create(
            user=self.user,
            name_account='Дебетовая',
            account_number='40817810000000000001',
        )
        form = AddAccountForm(
            data=self._debit_data('40817810000000000001'),
            instance=account,
            user=self.user,
        )
        self.assertTrue(form.is_valid(), msg=form.errors)


class TestTransferMoneyAccountForm(TestCase):
    """Test cases for TransferMoneyAccountForm."""

    user: ClassVar[User]
    account1: ClassVar[Account]
    account2: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='testuser',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.account1 = Account.objects.create(
            user=cls.user,
            name_account='Test Account 1',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        cls.account2 = Account.objects.create(
            user=cls.user,
            name_account='Test Account 2',
            balance=Decimal('500.00'),
            currency='RUB',
        )

    def setUp(self) -> None:
        """Set up test data."""
        self.container = ApplicationContainer()
        self.transfer_service = (
            self.container.finance_account.transfer_service()
        )
        self.account_repository = (
            self.container.finance_account.account_repository()
        )

    def test_form_initialization(self) -> None:
        """Test form initialization with user accounts."""
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
        )

        from_account_field = form.fields['from_account']
        if not isinstance(from_account_field, ModelChoiceField):
            self.fail('Expected a model choice field')
        from_account_queryset = from_account_field.queryset
        if from_account_queryset is None:
            self.fail('Expected a queryset')
        self.assertEqual(
            from_account_queryset.count(),
            2,
        )
        self.assertIn('amount', form.fields)
        self.assertIn('notes', form.fields)

        for field_name, field in form.fields.items():
            if hasattr(field.widget, 'attrs'):
                widget_class = field.widget.attrs.get('class', '')
                self.assertIn(
                    'rounded-xl',
                    widget_class,
                    f'Field {field_name} missing Tailwind control class',
                )

    def test_form_initialization_with_initial_data(self) -> None:
        """Test form initialization with initial data."""
        initial_data = {
            'from_account': self.account1,
            'to_account': self.account2,
        }
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
            initial=initial_data,
        )

        self.assertEqual(form.initial['from_account'], self.account1)
        self.assertEqual(form.initial['to_account'], self.account2)

    def test_form_initialization_remembers_last_transfer_accounts(self) -> None:
        """The latest successful transfer pair should be selected by default."""
        self.transfer_service.transfer_money(
            from_account=self.account1,
            to_account=self.account2,
            amount=Decimal('10.00'),
            user=self.user,
            exchange_date=timezone.now(),
        )

        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
        )

        self.assertEqual(form.fields['from_account'].initial, self.account1)
        self.assertEqual(form.fields['to_account'].initial, self.account2)

    def test_form_initialization_prefers_latest_debit_and_credit_accounts(
        self,
    ) -> None:
        """Test defaults prefer the latest debit and credit accounts."""
        credit_account = Account.objects.create(
            user=self.user,
            name_account='Credit Account',
            type_account=ACCOUNT_TYPE_CREDIT,
            balance=Decimal('100.00'),
            currency='RUB',
        )
        debit_card = Account.objects.create(
            user=self.user,
            name_account='Debit Card',
            type_account=ACCOUNT_TYPE_DEBIT_CARD,
            balance=Decimal('700.00'),
            currency='RUB',
        )
        credit_card = Account.objects.create(
            user=self.user,
            name_account='Credit Card',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance=Decimal('50.00'),
            currency='RUB',
        )

        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
        )

        self.assertEqual(form.fields['from_account'].initial, debit_card)
        self.assertEqual(form.fields['to_account'].initial, credit_card)
        self.assertNotEqual(form.fields['from_account'].initial, credit_account)

    def test_form_initialization_falls_back_to_latest_distinct_accounts(
        self,
    ) -> None:
        """Test defaults fall back when no debit accounts are available."""
        self.account1.type_account = ACCOUNT_TYPE_CREDIT
        self.account1.save(update_fields=['type_account'])
        self.account2.type_account = ACCOUNT_TYPE_CREDIT
        self.account2.save(update_fields=['type_account'])

        older_credit = Account.objects.create(
            user=self.user,
            name_account='Older Credit',
            type_account=ACCOUNT_TYPE_CREDIT,
            balance=Decimal('200.00'),
            currency='RUB',
        )
        newer_credit = Account.objects.create(
            user=self.user,
            name_account='Newest Credit',
            type_account=ACCOUNT_TYPE_CREDIT,
            balance=Decimal('100.00'),
            currency='RUB',
        )

        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
        )

        self.assertEqual(form.fields['from_account'].initial, newer_credit)
        self.assertEqual(form.fields['to_account'].initial, older_credit)

    def test_form_initialization_with_single_account_sets_only_from_account(
        self,
    ) -> None:
        """Test single account user gets only source account by default."""
        self.account2.delete()

        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
        )

        self.assertEqual(form.fields['from_account'].initial, self.account1)
        self.assertIsNone(form.fields['to_account'].initial)

    def test_form_validation_valid_data(self) -> None:
        """Test form validation with valid data."""
        form_data = {
            'from_account': self.account1.pk,
            'to_account': self.account2.pk,
            'amount': Decimal('100.00'),
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Test transfer',
        }
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
            data=form_data,
        )
        self.assertTrue(form.is_valid())

    def test_form_validation_same_accounts(self) -> None:
        """Test form validation with same source and destination accounts."""
        form_data = {
            'from_account': self.account1.pk,
            'to_account': self.account1.pk,
            'amount': Decimal('100.00'),
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Test transfer',
        }
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
            data=form_data,
        )
        self.assertFalse(form.is_valid())
        self.assertIn('to_account', form.errors)

    def test_form_validation_insufficient_funds(self) -> None:
        """Test form validation with insufficient funds."""
        form_data = {
            'from_account': self.account1.pk,
            'to_account': self.account2.pk,
            'amount': Decimal('1500.00'),
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Test transfer',
        }
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
            data=form_data,
        )
        self.assertFalse(form.is_valid())
        self.assertIn('from_account', form.errors)

    def test_form_validation_negative_amount(self) -> None:
        """Test form validation with negative amount."""
        form_data = {
            'from_account': self.account1.pk,
            'to_account': self.account2.pk,
            'amount': Decimal('-100.00'),
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Test transfer',
        }
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
            data=form_data,
        )
        self.assertFalse(form.is_valid())
        self.assertIn('amount', form.errors)

    def test_form_validation_zero_amount(self) -> None:
        """Test form validation with zero amount."""
        form_data = {
            'from_account': self.account1.pk,
            'to_account': self.account2.pk,
            'amount': Decimal('0.00'),
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Test transfer',
        }
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
            data=form_data,
        )
        self.assertFalse(form.is_valid())
        self.assertIn('amount', form.errors)

    def test_form_validation_missing_required_fields(self) -> None:
        """Test form validation with missing required fields."""
        form_data = {
            'from_account': self.account1.pk,
            'amount': Decimal('100.00'),
        }
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
            data=form_data,
        )
        self.assertFalse(form.is_valid())

    def test_form_validation_invalid_account(self) -> None:
        """Test form validation with invalid account."""
        other_user = User.objects.create_user(
            username='otheruser',
            password='testpass123',  # nosec B106: test-only password
        )
        other_account = Account.objects.create(
            user=other_user,
            name_account='Other Account',
            balance=Decimal('1000.00'),
            currency='RUB',
        )

        form_data = {
            'from_account': other_account.pk,
            'to_account': self.account2.pk,
            'amount': Decimal('100.00'),
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Test transfer',
        }
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
            data=form_data,
        )
        self.assertFalse(form.is_valid())

    def test_form_save(self) -> None:
        """Test transfer via TransferService using form's cleaned data."""
        form_data = {
            'from_account': self.account1.pk,
            'to_account': self.account2.pk,
            'amount': Decimal('100.00'),
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Test transfer',
        }
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
            data=form_data,
        )
        self.assertTrue(form.is_valid())

        cd = form.cleaned_data
        transfer_log = self.transfer_service.transfer_money(
            from_account=cd['from_account'],
            to_account=cd['to_account'],
            amount=cd['amount'],
            user=cd['from_account'].user,
            exchange_date=cd.get('exchange_date'),
            notes=cd.get('notes'),
        )

        self.assertIsInstance(transfer_log, TransferMoneyLog)
        self.assertEqual(transfer_log.from_account, self.account1)
        self.assertEqual(transfer_log.to_account, self.account2)
        self.assertEqual(transfer_log.amount, Decimal('100.00'))
        self.assertEqual(transfer_log.user, self.user)

        self.account1.refresh_from_db()
        self.account2.refresh_from_db()
        self.assertEqual(self.account1.balance, Decimal('900.00'))
        self.assertEqual(self.account2.balance, Decimal('600.00'))

    def test_form_save_without_commit(self) -> None:
        """Test that form validates correctly without calling save."""
        form_data = {
            'from_account': self.account1.pk,
            'to_account': self.account2.pk,
            'amount': Decimal('100.00'),
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Test transfer',
        }
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
            data=form_data,
        )
        self.assertTrue(form.is_valid())
        # Business logic is now in the view's form_valid(); form only validates
        self.assertIn('from_account', form.cleaned_data)
        self.assertIn('to_account', form.cleaned_data)

    def test_form_clean_method(self) -> None:
        """Test form clean method validation."""
        form_data = {
            'from_account': self.account1.pk,
            'to_account': self.account1.pk,
            'amount': self.account1.balance + Decimal('1000.00'),
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Test transfer',
        }
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
            data=form_data,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('to_account', form.errors)
        self.assertIn('from_account', form.errors)

    def test_form_rejects_different_currencies(self) -> None:
        """Form rejects transfers between accounts of different currencies."""
        usd_account = Account.objects.create(
            user=self.user,
            name_account='USD Account',
            balance=Decimal('500.00'),
            currency='USD',
        )
        form_data = {
            'from_account': self.account1.pk,
            'to_account': usd_account.pk,
            'amount': Decimal('100.00'),
            'exchange_date': timezone.now().strftime(
                constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            ),
            'notes': 'Cross-currency',
        }
        form = TransferMoneyAccountForm(
            user=self.user,
            transfer_service=self.transfer_service,
            account_repository=self.account_repository,
            data=form_data,
        )

        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors['to_account'],
            ['Нельзя переводить деньги между счетами в разных валютах.'],
        )

from decimal import Decimal
from typing import Any, ClassVar

from django.test import TestCase
from django.urls import reverse

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.forms import AddAccountForm
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.users.factories import UserFactory


class AccountLowBalanceThresholdFormTest(TestCase):
    user: ClassVar[Any]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()

    def _create_data(self, **overrides: str) -> dict[str, str]:
        data: dict[str, str] = {
            'name_account': 'Основная карта',
            'type_account': constants.ACCOUNT_TYPE_DEBIT,
            'balance': '1000.00',
            'currency': 'RUB',
        }
        data.update(overrides)
        return data

    def test_form_has_low_balance_threshold_field(self) -> None:
        form = AddAccountForm(user=self.user)

        self.assertIn('low_balance_threshold', form.fields)

    def test_form_saves_threshold(self) -> None:
        form = AddAccountForm(
            data=self._create_data(low_balance_threshold='500.00'),
            user=self.user,
        )

        self.assertTrue(form.is_valid(), form.errors)
        account = form.save()
        account.refresh_from_db()
        self.assertEqual(account.low_balance_threshold, Decimal('500.00'))

    def test_form_can_clear_threshold(self) -> None:
        account = Account.objects.create(
            user=self.user,
            name_account='Основная карта',
            balance=Decimal('1000.00'),
            currency='RUB',
            low_balance_threshold=Decimal('500.00'),
        )
        form = AddAccountForm(
            data=self._create_data(low_balance_threshold=''),
            instance=account,
            user=self.user,
        )

        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        saved.refresh_from_db()
        self.assertIsNone(saved.low_balance_threshold)

    def test_form_rejects_negative_threshold(self) -> None:
        form = AddAccountForm(
            data=self._create_data(low_balance_threshold='-10.00'),
            user=self.user,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('low_balance_threshold', form.errors)

    def test_deposit_instance_hides_threshold_field(self) -> None:
        deposit = Account.objects.create_deposit(
            user=self.user,
            name_account='Вклад',
            bank=Bank.objects.get(code='SBERBANK'),
            currency='RUB',
            balance=Decimal('1000.00'),
        )

        form = AddAccountForm(instance=deposit, user=self.user)

        self.assertNotIn('low_balance_threshold', form.fields)

    def test_create_view_saves_threshold(self) -> None:
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('finance_account:create'),
            self._create_data(low_balance_threshold='350.00'),
        )

        self.assertEqual(response.status_code, 302)
        account = Account.objects.get(user=self.user)
        self.assertEqual(account.low_balance_threshold, Decimal('350.00'))

    def test_change_view_clears_threshold(self) -> None:
        account = Account.objects.create(
            user=self.user,
            name_account='Основная карта',
            balance=Decimal('1000.00'),
            currency='RUB',
            low_balance_threshold=Decimal('500.00'),
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('finance_account:change', args=[account.pk]),
            self._create_data(low_balance_threshold=''),
        )

        self.assertEqual(response.status_code, 302)
        account.refresh_from_db()
        self.assertIsNone(account.low_balance_threshold)

    def test_create_and_change_pages_show_threshold_field(self) -> None:
        account = Account.objects.create(
            user=self.user,
            name_account='Основная карта',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        self.client.force_login(self.user)

        create_response = self.client.get(reverse('finance_account:create'))
        change_response = self.client.get(
            reverse('finance_account:change', args=[account.pk]),
        )

        self.assertContains(create_response, 'name="low_balance_threshold"')
        self.assertContains(change_response, 'name="low_balance_threshold"')

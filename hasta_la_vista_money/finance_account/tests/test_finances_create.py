"""The new-operation composer shows balances, currency, and transfers."""

from decimal import Decimal
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit

from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import (
    Account,
    TransferMoneyLog,
)
from hasta_la_vista_money.system.models import AuditLog, AuditOperationKind
from hasta_la_vista_money.users.models import User


class FinancesCreateComposerTest(TestCase):
    """Transfer tab and account presentation of the composer."""

    user: ClassVar[User]
    account: ClassVar[Account]
    savings: ClassVar[Account]
    dollar: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username='composer-user')
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Основной',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        cls.savings = Account.objects.create(
            user=cls.user,
            name_account='Накопления',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
            balance=Decimal('500.00'),
            currency='RUB',
        )
        cls.dollar = Account.objects.create(
            user=cls.user,
            name_account='Долларовый',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
            balance=Decimal('250.00'),
            currency='USD',
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def payload(self, **overrides: object) -> dict[str, object]:
        data: dict[str, object] = {
            'operation_type': 'transfer',
            'from_account': self.account.pk,
            'to_account': self.savings.pk,
            'amount': '150.00',
            'date': '2026-12-14T10:30',
            'description': 'Пополнить накопления',
        }
        data.update(overrides)
        return data

    @staticmethod
    def messages(response: Any) -> list[str]:
        return [str(item) for item in get_messages(response.wsgi_request)]

    def test_accounts_show_balance_and_currency(self) -> None:
        response = self.client.get(reverse('finances_create'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, '1 000.00 RUB')
        self.assertContains(response, '500.00 RUB')
        self.assertContains(response, '250.00 USD')
        self.assertContains(response, 'data-account-currency="RUB"')
        self.assertContains(response, 'data-account-currency="USD"')
        self.assertContains(response, 'x-text="previewCurrency"')
        self.assertNotContains(response, '<span class="cur">₽</span>')
        self.assertContains(response, 'data-label-transfer="Перевод"')
        self.assertNotContains(response, 'window.LABEL_TRANSFER')

    def test_account_names_are_html_escaped(self) -> None:
        self.account.name_account = "O'Brien"
        self.account.save(update_fields=['name_account'])

        response = self.client.get(reverse('finances_create'))

        self.assertContains(response, 'data-account-name="O&#x27;Brien"')
        self.assertNotContains(response, '\\u0027')

    def test_transfer_creates_log_updates_balances_and_audit(self) -> None:
        response = self.client.post(
            reverse('finances_create'),
            self.payload(),
        )

        self.assertRedirects(
            response,
            reverse('finances'),
            fetch_redirect_response=False,
        )
        self.account.refresh_from_db()
        self.savings.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('850.00'))
        self.assertEqual(self.savings.balance, Decimal('650.00'))
        transfer = TransferMoneyLog.objects.get(user=self.user)
        self.assertEqual(transfer.amount, Decimal('150.00'))
        self.assertEqual(transfer.notes, 'Пополнить накопления')
        self.assertEqual(
            timezone.localtime(transfer.exchange_date).strftime('%H:%M'),
            '10:30',
        )
        self.assertTrue(
            AuditLog.objects.filter(
                kind=AuditOperationKind.TRANSFER,
                model_name='finance_account.TransferMoneyLog',
                object_pk=str(transfer.pk),
            ).exists(),
        )
        self.assertIn(
            str(constants.SUCCESS_MESSAGE_TRANSFER_MONEY),
            self.messages(response),
        )

    def test_transfer_save_and_add_returns_to_transfer_tab(self) -> None:
        response = self.client.post(
            reverse('finances_create'),
            self.payload(action='save_and_add'),
        )

        self.assertEqual(response.status_code, 302)
        target = urlsplit(response['Location'])
        self.assertEqual(target.path, reverse('finances_create'))
        params = parse_qs(target.query)
        self.assertEqual(params['type'], ['transfer'])
        self.assertEqual(params['from_account'], [str(self.account.pk)])
        self.assertEqual(params['to_account'], [str(self.savings.pk)])
        self.assertEqual(params['date'], ['2026-12-14'])
        self.assertEqual(params['time'], ['10:30'])
        self.assertEqual(TransferMoneyLog.objects.count(), 1)

    def test_transfer_rejects_same_account(self) -> None:
        response = self.client.post(
            reverse('finances_create'),
            self.payload(to_account=self.account.pk),
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response['Location'],
            f'{reverse("finances_create")}?type=transfer',
        )
        self.assertIn(
            'Нельзя переводить деньги на тот же счет',
            self.messages(response),
        )
        self.assertFalse(TransferMoneyLog.objects.exists())

    def test_transfer_rejects_different_currencies(self) -> None:
        response = self.client.post(
            reverse('finances_create'),
            self.payload(to_account=self.dollar.pk),
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response['Location'],
            f'{reverse("finances_create")}?type=transfer',
        )
        self.assertIn(
            'Нельзя переводить деньги между счетами в разных валютах.',
            self.messages(response),
        )
        self.assertFalse(TransferMoneyLog.objects.exists())
        self.dollar.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(self.dollar.balance, Decimal('250.00'))

    def test_transfer_rejects_deposit_account(self) -> None:
        deposit = Account.objects.create_deposit(
            user=self.user,
            name_account='Вклад',
            bank=self.account.bank,
            balance=Decimal('3000.00'),
            currency='RUB',
        )

        response = self.client.post(
            reverse('finances_create'),
            self.payload(to_account=deposit.pk),
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn(
            'Перевод со вклада или на вклад доступен только через '
            'сервис вкладов.',
            self.messages(response),
        )
        self.assertFalse(TransferMoneyLog.objects.exists())

    def test_transfer_rejects_archived_account(self) -> None:
        archived = Account.objects.create(
            user=self.user,
            name_account='Архивный',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
            balance=Decimal('700.00'),
            currency='RUB',
            archived_at=timezone.now(),
        )

        response = self.client.post(
            reverse('finances_create'),
            self.payload(from_account=archived.pk),
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn(
            'Архивный счёт недоступен для новых операций.',
            self.messages(response),
        )
        self.assertFalse(TransferMoneyLog.objects.exists())

    def test_get_hides_deposit_and_archived_accounts(self) -> None:
        archived = Account.objects.create(
            user=self.user,
            name_account='Скрытый архивный',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
            balance=Decimal('700.00'),
            currency='RUB',
            archived_at=timezone.now(),
        )
        deposit = Account.objects.create_deposit(
            user=self.user,
            name_account='Скрытый вклад',
            bank=self.account.bank,
            balance=Decimal('3000.00'),
            currency='RUB',
        )

        response = self.client.get(reverse('finances_create'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotContains(response, archived.name_account)
        self.assertNotContains(response, deposit.name_account)

    def test_transfer_rejects_insufficient_funds(self) -> None:
        response = self.client.post(
            reverse('finances_create'),
            self.payload(amount='1500.00'),
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn(
            'Недостаточно средств на счете',
            self.messages(response),
        )
        self.assertFalse(TransferMoneyLog.objects.exists())

    def test_transfer_rejects_foreign_account(self) -> None:
        stranger = User.objects.create_user(username='stranger-user')
        foreign = Account.objects.create(
            user=stranger,
            name_account='Чужой',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
            balance=Decimal('500.00'),
            currency='RUB',
        )

        response = self.client.post(
            reverse('finances_create'),
            self.payload(to_account=foreign.pk),
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn(
            'Счёт не найден или недоступен.',
            self.messages(response),
        )
        self.assertFalse(TransferMoneyLog.objects.exists())

    def test_quick_add_drawer_shows_account_currency(self) -> None:
        response = self.client.get(reverse('finance_account:list'))

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'data-currency="RUB"')
        self.assertContains(response, 'data-currency="USD"')
        self.assertContains(response, 'data-qa-currency')
        self.assertNotContains(
            response,
            '<span class="cur">₽</span>',
        )

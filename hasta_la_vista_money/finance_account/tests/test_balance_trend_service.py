"""Balance trend: daily sums of reconstructed balances in one currency."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, cast

from django.db.models import F
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.constants import ACCOUNT_TYPE_CREDIT
from hasta_la_vista_money.deposits.commands import (
    FundDepositCommand,
    TopUpDepositCommand,
)
from hasta_la_vista_money.deposits.models import DepositTerm
from hasta_la_vista_money.finance_account.models import (
    Account,
    Bank,
    TransferMoneyLog,
)
from hasta_la_vista_money.receipts.models import Receipt, Seller
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from hasta_la_vista_money.finance_account.services import (
        BalanceTrendData,
    )


def _noon(day: date) -> datetime:
    return timezone.make_aware(datetime.combine(day, time(12)))


def _end_of_day(day: date) -> datetime:
    return timezone.make_aware(datetime.combine(day, time.max))


def _points(trend: 'BalanceTrendData') -> dict[str, Decimal]:
    return {
        point['date']: Decimal(str(point['balance']))
        for point in trend['series']
    }


class BalanceTrendServiceTests(TestCase):
    user: ClassVar[User]
    wallet: ClassVar[Account]
    usd: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        cls.wallet = Account.objects.create(
            user=cls.user,
            name_account='Wallet',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        cls.usd = Account.objects.create(
            user=cls.user,
            name_account='Dollars',
            currency='USD',
            balance=Decimal('999.00'),
        )

    def setUp(self) -> None:
        self.today = timezone.localdate()
        container = ApplicationContainer()
        self.trend_service = container.finance_account.balance_trend_service()
        self.history = container.finance_account.balance_history_service()
        self.deposit_service = container.deposits.deposit_service()

    def _days_ago(self, days: int) -> date:
        return self.today - timedelta(days=days)

    def _fund_and_top_up_deposit(self) -> None:
        bank, _ = Bank.objects.get_or_create(
            code='SBERBANK',
            defaults={'name': 'Сбербанк', 'is_system': True},
        )
        deposit = self.deposit_service.create_funded_term_deposit(
            FundDepositCommand(
                user=self.user,
                name='Вклад',
                bank=bank,
                currency='RUB',
                amount=Decimal('500.00'),
                source_account_id=self.wallet.pk,
                opened_on=self._days_ago(20),
                matures_on=self._days_ago(-365),
                annual_rate=Decimal('10.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        self.deposit_service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=self.user,
                deposit_id=deposit.pk,
                source_account_id=self.wallet.pk,
                amount=Decimal('100.00'),
                effective_on=self._days_ago(10),
                exception_reason='тест',
            ),
        )

    def _spend_by_receipt(self, amount: Decimal, day: date) -> None:
        seller = Seller.objects.create(user=self.user, name_seller='Shop')
        Receipt.objects.create(
            user=self.user,
            account=self.wallet,
            seller=seller,
            receipt_date=_noon(day),
            operation_type=1,
            total_sum=amount,
        )
        Account.objects.filter(pk=self.wallet.pk).update(
            balance=F('balance') - amount,
        )

    def _transfer_to_other_user(self, amount: Decimal, day: date) -> None:
        stranger = Account.objects.create(
            user=cast('User', UserFactory()),
            name_account='Stranger',
            currency='RUB',
            balance=amount,
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.wallet,
            to_account=stranger,
            amount=amount,
            exchange_date=_noon(day),
        )
        Account.objects.filter(pk=self.wallet.pk).update(
            balance=F('balance') - amount,
        )

    def _rub_accounts(self) -> list[Account]:
        return list(Account.objects.filter(user=self.user, currency='RUB'))

    def test_points_follow_receipts_transfers_and_deposit_events(
        self,
    ) -> None:
        self._fund_and_top_up_deposit()
        self._spend_by_receipt(Decimal('150.00'), self._days_ago(5))
        self._transfer_to_other_user(Decimal('50.00'), self._days_ago(3))

        trend = self.trend_service.get_balance_trend(
            Account.objects.filter(user=self.user),
            'RUB',
            '30d',
        )

        self.assertEqual(trend['current_balance'], 800.0)
        expected = {
            25: Decimal('1000.00'),
            15: Decimal('1000.00'),
            6: Decimal('1000.00'),
            5: Decimal('850.00'),
            4: Decimal('850.00'),
            3: Decimal('800.00'),
            0: Decimal('800.00'),
        }
        points = _points(trend)
        for days, balance in expected.items():
            day = self._days_ago(days)
            self.assertEqual(points[day.isoformat()], balance, msg=str(day))
            self.assertEqual(
                sum(
                    self.history.balance_at(account, _end_of_day(day))
                    for account in self._rub_accounts()
                ),
                balance,
                msg=f'balance_at sum on {day}',
            )
        self.assertEqual(trend['delta_absolute'], -200.0)

    def test_other_currency_does_not_affect_trend(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        Transaction.objects.create(
            user=self.user,
            account=self.usd,
            category=category,
            type=TransactionType.INCOME,
            amount=Decimal('999.00'),
            date=_noon(self._days_ago(3)),
        )

        trend = self.trend_service.get_balance_trend(
            Account.objects.filter(user=self.user),
            'RUB',
            '30d',
        )

        self.assertEqual(trend['current_balance'], 1000.0)
        self.assertEqual(
            {point['balance'] for point in trend['series']},
            {1000.0},
        )

    def test_query_count_does_not_depend_on_period_length(self) -> None:
        self._fund_and_top_up_deposit()
        self._spend_by_receipt(Decimal('150.00'), self._days_ago(5))
        accounts = Account.objects.filter(user=self.user)

        with self.assertNumQueries(7):
            year = self.trend_service.get_balance_trend(accounts, 'RUB', '12m')
        with self.assertNumQueries(7):
            self.trend_service.get_balance_trend(accounts, 'RUB', '7d')

        self.assertEqual(len(year['series']), 366)

    def test_query_count_does_not_depend_on_number_of_accounts(self) -> None:
        self._fund_and_top_up_deposit()
        accounts = Account.objects.filter(user=self.user)
        with self.assertNumQueries(7):
            self.trend_service.get_balance_trend(accounts, 'RUB', '30d')

        Account.objects.filter(pk=self.wallet.pk).update(
            balance=Decimal('5000.00'),
        )
        self._fund_and_top_up_deposit()
        for index in range(3):
            Account.objects.create(
                user=self.user,
                name_account=f'Extra {index}',
                currency='RUB',
                balance=Decimal('10.00'),
            )

        with self.assertNumQueries(7):
            self.trend_service.get_balance_trend(accounts, 'RUB', '30d')


class AccountListBalanceTrendCurrencyTests(TestCase):
    def test_page_explains_balance_change_after_period_switch(self) -> None:
        user = cast('User', UserFactory())
        wallet = Account.objects.create(
            user=user,
            name_account='Дебетовый счёт',
            currency='RUB',
            balance=Decimal('55139.55'),
        )
        Account.objects.create(
            user=user,
            name_account='Кредитный счёт',
            type_account=ACCOUNT_TYPE_CREDIT,
            currency='RUB',
            balance=Decimal('300000.00'),
        )
        Account.objects.create_deposit(
            user=user,
            name_account='Вклад',
            bank=wallet.bank,
            currency='RUB',
            balance=Decimal('300000.00'),
        )
        category = Category.objects.create(
            user=user,
            name='Покупки',
            type=TransactionType.EXPENSE,
        )
        today = timezone.localdate()
        Transaction.objects.create(
            user=user,
            account=wallet,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal('86852.19'),
            date=_noon(today - timedelta(days=10)),
        )
        self.client.force_login(user)

        for period, days, start_balance, delta, headers in (
            ('30d', 30, 741991.74, -86852.19, {}),
            ('7d', 7, 655139.55, 0.0, {'HX-Request': 'true'}),
        ):
            with self.subTest(period=period):
                response = self.client.get(
                    reverse('finance_account:list'),
                    {'balance_trend_period': period, 'currency': 'RUB'},
                    headers=headers,
                )

                self.assertContains(response, 'На начало периода')
                self.assertContains(response, 'Сейчас')
                self.assertContains(
                    response,
                    (today - timedelta(days=days)).strftime('%d.%m.%Y'),
                )
                self.assertContains(response, today.strftime('%d.%m.%Y'))
                self.assertContains(
                    response,
                    'Учитываются дебетовые счета, дебетовые карты и наличные',
                )
                self.assertEqual(
                    response.context['balance_trend_start_balance'],
                    start_balance,
                )
                self.assertEqual(
                    response.context['balance_trend']['current_balance'],
                    655139.55,
                )
                self.assertEqual(
                    response.context['balance_trend']['delta_absolute'],
                    delta,
                )

    def test_trend_uses_selected_analytics_currency(self) -> None:
        user = cast('User', UserFactory())
        for currency, balance in (('RUB', '1000.00'), ('USD', '50.00')):
            Account.objects.create(
                user=user,
                name_account=currency,
                currency=currency,
                balance=Decimal(balance),
            )
        self.client.force_login(user)

        response = self.client.get(
            reverse('finance_account:list'),
            {'currency': 'USD'},
        )

        self.assertEqual(response.context['analytics_currency'].currency, 'USD')
        self.assertEqual(
            response.context['balance_trend']['current_balance'],
            50.0,
        )


class AccountListBalanceTrendKindTests(TestCase):
    """Widget kind selector filters only the sidebar balance trend."""

    user: ClassVar[User]
    debit: ClassVar[Account]
    credit: ClassVar[Account]
    deposit: ClassVar[Account]
    usd_debit: ClassVar[Account]
    usd_deposit: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        cls.debit = Account.objects.create(
            user=cls.user,
            name_account='Дебетовый счёт',
            currency='RUB',
            balance=Decimal('20000.00'),
        )
        cls.credit = Account.objects.create(
            user=cls.user,
            name_account='Кредитная карта',
            type_account=ACCOUNT_TYPE_CREDIT,
            currency='RUB',
            balance=Decimal('100000.00'),
        )
        cls.deposit = Account.objects.create_deposit(
            user=cls.user,
            name_account='Вклад',
            bank=cls.debit.bank,
            currency='RUB',
            balance=Decimal('40000.00'),
        )
        cls.usd_debit = Account.objects.create(
            user=cls.user,
            name_account='Доллары',
            currency='USD',
            balance=Decimal('500.00'),
        )
        cls.usd_deposit = Account.objects.create_deposit(
            user=cls.user,
            name_account='Долларовый вклад',
            bank=cls.debit.bank,
            currency='USD',
            balance=Decimal('700.00'),
        )

    def setUp(self) -> None:
        self.today = timezone.localdate()
        self.client.force_login(self.user)

    def _get(self, **params: str) -> Any:
        return self.client.get(
            reverse('finance_account:list'),
            params,
        )

    def _category(self, transaction_type: str) -> Category:
        return Category.objects.create(
            user=self.user,
            name=f'Категория {transaction_type}',
            type=transaction_type,
        )

    def test_widget_defaults_to_debit_and_hero_stays_mixed(self) -> None:
        for params in (
            {'currency': 'RUB'},
            {'currency': 'RUB', 'balance_trend_kind': 'bogus'},
        ):
            with self.subTest(params=params):
                response = self._get(**params)

                self.assertEqual(
                    response.context['balance_trend_kind'],
                    'debit',
                )
                self.assertEqual(
                    response.context['balance_trend_widget']['current_balance'],
                    20000.0,
                )
                self.assertEqual(
                    response.context['balance_trend']['current_balance'],
                    160000.0,
                )
                self.assertEqual(
                    len(response.context['accounts']),
                    Account.objects.filter(user=self.user).count(),
                )
                self.assertContains(response, self.credit.name_account)
                self.assertContains(response, self.deposit.name_account)

    def test_credit_kind_shows_available_balance_without_changing_hero(
        self,
    ) -> None:
        credit_requests = []
        for kind in ('debit', 'credit'):
            response = self._get(
                currency='RUB',
                balance_trend_kind=kind,
            )
            credit_requests.append(response)
            self.assertEqual(
                response.context['balance_trend']['current_balance'],
                160000.0,
            )
            self.assertEqual(
                response.context['sum_all_accounts_in_group'],
                {
                    'RUB': Decimal('20000.00'),
                    'USD': Decimal('500.00'),
                },
            )

        debit_page, credit_page = credit_requests
        self.assertEqual(
            credit_page.context['balance_trend_widget']['current_balance'],
            100000.0,
        )
        self.assertContains(credit_page, 'Доступно на кредитных счетах')
        self.assertNotContains(debit_page, 'Доступно на кредитных счетах')
        self.assertContains(
            credit_page,
            'currency=USD&amp;balance_trend_kind=credit',
        )

    def test_credit_purchase_lowers_and_repayment_raises_available(
        self,
    ) -> None:
        expense = Transaction.objects.create(
            user=self.user,
            account=self.credit,
            category=self._category(TransactionType.EXPENSE),
            type=TransactionType.EXPENSE,
            amount=Decimal('30000.00'),
            date=_noon(self.today - timedelta(days=10)),
        )
        income = Transaction.objects.create(
            user=self.user,
            account=self.credit,
            category=self._category(TransactionType.INCOME),
            type=TransactionType.INCOME,
            amount=Decimal('10000.00'),
            date=_noon(self.today - timedelta(days=5)),
        )
        self.assertEqual(
            [expense.type, income.type],
            [TransactionType.EXPENSE, TransactionType.INCOME],
        )
        Account.objects.filter(pk=self.credit.pk).update(
            balance=F('balance') - Decimal('30000.00'),
        )
        Account.objects.filter(pk=self.credit.pk).update(
            balance=F('balance') + Decimal('10000.00'),
        )

        response = self._get(currency='RUB', balance_trend_kind='credit')
        trend = response.context['balance_trend_widget']

        self.assertEqual(trend['current_balance'], 80000.0)
        self.assertEqual(trend['delta_absolute'], -20000.0)
        self.assertEqual(trend['series'][0]['balance'], 100000.0)

    def test_transfer_between_kinds_moves_each_trend_without_expense(
        self,
    ) -> None:
        container = ApplicationContainer()
        deposit_service = container.deposits.deposit_service()
        deposit_service.create_funded_term_deposit(
            FundDepositCommand(
                user=self.user,
                name='Новый вклад',
                bank=self.debit.bank,
                currency='RUB',
                amount=Decimal('10000.00'),
                source_account_id=self.debit.pk,
                opened_on=self.today - timedelta(days=10),
                matures_on=self.today + timedelta(days=365),
                annual_rate=Decimal('10.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        debit_trend = self._get(
            currency='RUB',
            balance_trend_kind='debit',
        ).context['balance_trend_widget']
        deposit_trend = self._get(
            currency='RUB',
            balance_trend_kind='deposit',
        ).context['balance_trend_widget']

        self.assertEqual(debit_trend['current_balance'], 10000.0)
        self.assertEqual(debit_trend['delta_absolute'], -10000.0)
        self.assertEqual(deposit_trend['current_balance'], 50000.0)
        self.assertEqual(deposit_trend['delta_absolute'], 10000.0)
        self.assertFalse(Transaction.objects.filter(user=self.user).exists())

    def test_kind_switch_keeps_period_currency_and_group(self) -> None:
        response = self.client.get(
            reverse('finance_account:list'),
            {
                'balance_trend_kind': 'deposit',
                'balance_trend_period': '7d',
                'currency': 'USD',
                'group_id': 'my',
            },
            HTTP_HX_REQUEST='true',
        )

        body = response.content.decode()
        # Kind buttons choose their own kind, period/currency/group survive.
        for kind in ('debit', 'credit', 'deposit'):
            self.assertIn(
                f'?balance_trend_kind={kind}&amp;balance_trend_period=7d'
                '&amp;currency=USD&amp;group_id=my',
                body,
            )
        # Period buttons and group chips keep the selected kind.
        for period in ('7d', '30d', '12m'):
            self.assertIn(
                '?balance_trend_kind=deposit'
                f'&amp;balance_trend_period={period}'
                '&amp;currency=USD&amp;group_id=my',
                body,
            )

        self.assertIn('id="group-accounts"', body)
        self.assertIn('hx-swap-oob="true"', body)
        self.assertEqual(
            response.context['balance_trend_widget']['current_balance'],
            700.0,
        )

    def test_empty_kind_shows_specific_message_without_chart(self) -> None:
        user = cast('User', UserFactory())
        Account.objects.create(
            user=user,
            name_account='Только дебет',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        self.client.force_login(user)

        response = self._get(currency='RUB', balance_trend_kind='deposit')

        self.assertFalse(
            response.context['balance_trend_widget']['has_data'],
        )
        self.assertContains(response, 'Нет вкладов в выбранной группе и валюте')
        self.assertNotContains(response, 'data-balance-trend-chart')
        self.assertNotContains(response, 'accounts-trend-stats')

    def test_zero_balance_account_shows_series_and_undefined_percent(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        bank = Bank.objects.get_or_create(
            code='SBERBANK',
            defaults={'name': 'Сбербанк', 'is_system': True},
        )[0]
        Account.objects.create_deposit(
            user=user,
            name_account='Пустой вклад',
            bank=bank,
            currency='RUB',
            balance=Decimal('0.00'),
        )
        self.client.force_login(user)

        response = self._get(currency='RUB', balance_trend_kind='deposit')
        trend = response.context['balance_trend_widget']

        self.assertTrue(trend['has_data'])
        self.assertEqual(trend['current_balance'], 0.0)
        self.assertTrue(trend['series'])
        self.assertEqual(
            {point['balance'] for point in trend['series']},
            {0.0},
        )
        self.assertContains(response, 'остаток был нулевым')

"""Account dashboard account groups, row details and layout order."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import ClassVar, cast
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositRatePeriod,
    DepositTerm,
)
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import (
    FamilyGroupMembership,
    User,
)


class AccountDashboardBase(TestCase):
    user: ClassVar[User]
    bank: ClassVar[Bank]
    category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        cls.bank = Bank.objects.get(code='SBERBANK')
        cls.category = Category.objects.create(
            user=cls.user,
            name='Покупки',
            type=TransactionType.EXPENSE,
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.url = reverse('finance_account:list')

    def _debit(
        self,
        name: str,
        *,
        balance: str = '10000.00',
        currency: str = 'RUB',
    ) -> Account:
        return Account.objects.create(
            user=self.user,
            name_account=name,
            balance=Decimal(balance),
            currency=currency,
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
            bank=self.bank,
        )

    def _credit_card(
        self,
        name: str,
        *,
        balance: str = '70000.00',
        limit: str = '100000.00',
        currency: str = 'RUB',
    ) -> Account:
        return Account.objects.create(
            user=self.user,
            name_account=name,
            balance=Decimal(balance),
            limit_credit=Decimal(limit),
            currency=currency,
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            bank=self.bank,
        )

    def _deposit(
        self,
        name: str,
        *,
        opened_on: date,
        matures_on: date,
        annual_rate: Decimal | None = Decimal('12.50'),
        balance: str = '50000.00',
        currency: str = 'RUB',
    ) -> Account:
        account = Account.objects.create_deposit(
            user=self.user,
            name_account=name,
            balance=Decimal(balance),
            currency=currency,
            bank=self.bank,
        )
        deposit = Deposit.objects.create(
            account=account,
            name=name,
            bank=self.bank,
        )
        term = DepositTerm.objects.create(
            deposit=deposit,
            opened_on=opened_on,
            matures_on=matures_on,
            is_current=True,
        )
        if annual_rate is not None:
            DepositRatePeriod.objects.create(
                term=term,
                starts_on=opened_on,
                ends_on=matures_on,
                annual_rate=annual_rate,
            )
        return account

    def _group_html(self, content: str, key: str) -> str:
        marker = f'data-account-group="{key}"'
        start = content.index(marker)
        end = content.find('data-account-group="', start + len(marker))
        if end == -1:
            end = content.find('accounts-archive', start)
        if end == -1:
            end = len(content)
        return content[start:end]

    def _row_html(self, content: str, account_name: str) -> str:
        name_at = content.index(account_name)
        start = content.rfind('<article', 0, name_at)
        end = content.index('</article>', name_at)
        return content[start:end]


class AccountGroupsViewTest(AccountDashboardBase):
    def test_active_accounts_are_grouped_without_money_subtotals(self) -> None:
        self._debit('Дебетовая карта')
        self._credit_card('Кредитная карта')
        today = timezone.localdate()
        self._deposit(
            'Срочный вклад',
            opened_on=today - timedelta(days=10),
            matures_on=today + timedelta(days=300),
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        headings = [
            'Дебетовые и наличные',
            'Кредитные карты и счета',
            'Вклады',
        ]
        liquid = self._group_html(content, 'liquid')
        credit = self._group_html(content, 'credit')
        deposit = self._group_html(content, 'deposit')
        self.assertLess(content.index(liquid), content.index(credit))
        self.assertLess(content.index(credit), content.index(deposit))
        for heading in headings:
            self.assertIn(heading, content)
        self.assertIn('Дебетовая карта', liquid)
        self.assertIn('Кредитная карта', credit)
        self.assertIn('Срочный вклад', deposit)
        for group in (liquid, credit, deposit):
            header = group.split('accounts-section-hd', 1)[1].split(
                'accounts-section-list',
                1,
            )[0]
            self.assertNotIn('RUB', header)
            self.assertNotIn('00', header)

    def test_empty_sections_are_not_rendered(self) -> None:
        self._debit('Только дебет')

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        self.assertIn('data-account-group="liquid"', content)
        self.assertNotIn('data-account-group="credit"', content)
        self.assertNotIn('data-account-group="deposit"', content)
        self.assertNotIn('Кредитные карты и счета', content)

    def test_credit_card_row_shows_debt_and_nearest_grace(self) -> None:
        card = self._credit_card('Кредитка с долгом')
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.category,
            type=TransactionType.EXPENSE,
            amount=Decimal('30000.00'),
            date=datetime(2026, 12, 20, 10, 0, tzinfo=UTC),
        )

        with patch(
            'django.utils.timezone.now',
            return_value=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        ):
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        row = self._row_html(
            response.content.decode('utf-8'),
            'Кредитка с долгом',
        )
        self.assertIn('accounts-row-debt', row)
        self.assertIn('Долг:', row)
        self.assertIn('30 000.00', row)
        self.assertIn('hide-target', row.split('accounts-row-debt', 1)[1])
        self.assertIn('Грейс до 31.03', row)

    def test_credit_card_without_debt_omits_debt_line(self) -> None:
        self._credit_card('Кредитка без долга', balance='100000.00')

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'accounts-row-debt')
        content = response.content.decode('utf-8')
        self.assertNotIn('Грейс до', content)

    def test_credit_card_prefers_active_grace_over_overdue(self) -> None:
        card = self._credit_card(
            'Кредитка с просрочкой',
            balance='92000.00',
            limit='100000.00',
        )
        for amount, when in (
            ('3000.00', datetime(2026, 8, 10, 10, 0, tzinfo=UTC)),
            ('5000.00', datetime(2026, 12, 10, 10, 0, tzinfo=UTC)),
        ):
            Transaction.objects.create(
                user=self.user,
                account=card,
                category=self.category,
                type=TransactionType.EXPENSE,
                amount=Decimal(amount),
                date=when,
            )

        with patch(
            'django.utils.timezone.now',
            return_value=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        ):
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        row = self._row_html(
            response.content.decode('utf-8'),
            'Кредитка с просрочкой',
        )
        self.assertIn('Грейс до 31.03', row)
        self.assertNotIn('30.11', row)

    def test_credit_card_with_only_overdue_grace_hides_grace_date(self) -> None:
        card = self._credit_card(
            'Кредитка только с просрочкой',
            balance='97000.00',
            limit='100000.00',
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.category,
            type=TransactionType.EXPENSE,
            amount=Decimal('3000.00'),
            date=datetime(2026, 8, 10, 10, 0, tzinfo=UTC),
        )

        with patch(
            'django.utils.timezone.now',
            return_value=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        ):
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        row = self._row_html(
            response.content.decode('utf-8'),
            'Кредитка только с просрочкой',
        )
        self.assertIn('accounts-row-debt', row)
        self.assertIn('Долг:', row)
        self.assertNotIn('Грейс до', row)

    def test_deposit_row_shows_rate_and_maturity(self) -> None:
        today = timezone.localdate()
        matures_on = today + timedelta(days=365)
        self._deposit(
            'Вклад под процент',
            opened_on=today - timedelta(days=10),
            matures_on=matures_on,
            annual_rate=Decimal('13.25'),
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        row = self._row_html(
            response.content.decode('utf-8'),
            'Вклад под процент',
        )
        self.assertIn('13,25%', row)
        self.assertIn(f'До {matures_on:%d.%m.%Y}', row)

    def test_deposit_row_without_rate_shows_only_maturity(self) -> None:
        today = timezone.localdate()
        matures_on = today + timedelta(days=100)
        self._deposit(
            'Вклад без ставки',
            opened_on=today - timedelta(days=1),
            matures_on=matures_on,
            annual_rate=None,
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        row = self._row_html(
            response.content.decode('utf-8'),
            'Вклад без ставки',
        )
        self.assertNotIn('%', row)
        self.assertIn(f'До {matures_on:%d.%m.%Y}', row)

    def test_deposit_row_ignores_future_and_expired_rate_periods(self) -> None:
        today = timezone.localdate()
        self._deposit(
            'Вклад с будущей ставкой',
            opened_on=today + timedelta(days=10),
            matures_on=today + timedelta(days=365),
            annual_rate=Decimal('15.00'),
        )
        self._deposit(
            'Вклад с истёкшей ставкой',
            opened_on=today - timedelta(days=365),
            matures_on=today - timedelta(days=10),
            annual_rate=Decimal('11.00'),
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        future_row = self._row_html(content, 'Вклад с будущей ставкой')
        expired_row = self._row_html(content, 'Вклад с истёкшей ставкой')
        for row in (future_row, expired_row):
            self.assertNotIn('accounts-row-rate', row)
            self.assertNotIn('%', row)
        self.assertNotIn('11,00%', content)
        self.assertNotIn('15,00%', content)

    def test_account_row_queries_do_not_grow_with_rows(self) -> None:
        today = timezone.localdate()
        self._debit('Дебет 0')
        card = self._credit_card('Кредитка 0')
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.category,
            type=TransactionType.EXPENSE,
            amount=Decimal('1000.00'),
            date=timezone.now(),
        )
        self._deposit(
            'Вклад 0',
            opened_on=today - timedelta(days=10),
            matures_on=today + timedelta(days=300),
        )
        with CaptureQueriesContext(connection) as baseline:
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

        for index in range(1, 4):
            self._debit(f'Дебет {index}')
            extra_card = self._credit_card(f'Кредитка {index}')
            Transaction.objects.create(
                user=self.user,
                account=extra_card,
                category=self.category,
                type=TransactionType.EXPENSE,
                amount=Decimal('1000.00'),
                date=timezone.now(),
            )
            self._deposit(
                f'Вклад {index}',
                opened_on=today - timedelta(days=10),
                matures_on=today + timedelta(days=300),
            )

        with self.assertNumQueries(len(baseline.captured_queries)):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)


class HeroAndSidebarLayoutTest(AccountDashboardBase):
    def test_hero_rows_use_same_currency_order(self) -> None:
        today = timezone.localdate()
        for code in ('RUB', 'USD', 'EUR'):
            self._debit(f'Дебет {code}', balance='1000.00', currency=code)
            self._credit_card(
                f'Кредитка {code}',
                balance='700.00',
                limit='1000.00',
                currency=code,
            )
            self._deposit(
                f'Вклад {code}',
                opened_on=today - timedelta(days=10),
                matures_on=today + timedelta(days=300),
                balance='500.00',
                currency=code,
            )

        response = self.client.get(self.url, {'currency': 'USD'})

        self.assertEqual(response.status_code, 200)
        expected = ['USD', 'EUR', 'RUB']
        self.assertEqual(
            list(response.context['sum_all_accounts_in_group']),
            expected,
        )
        self.assertEqual(
            list(response.context['credit_card_available_by_currency']),
            expected,
        )
        self.assertEqual(
            list(response.context['deposit_balances_in_group']),
            expected,
        )
        content = response.content.decode('utf-8')
        total = content.split('id="accounts-hero-amt-value"', 1)[1].split(
            'id="accounts-hero-credit"',
            1,
        )[0]
        credit = content.split('id="accounts-hero-credit"', 1)[1].split(
            'id="accounts-hero-deposits"',
            1,
        )[0]
        deposits = content.split('id="accounts-hero-deposits"', 1)[1].split(
            'id="accounts-month-pulse"',
            1,
        )[0]
        for block in (total, credit, deposits):
            self.assertLess(block.index('USD'), block.index('EUR'))
            self.assertLess(block.index('EUR'), block.index('RUB'))

    def test_hero_has_no_credit_debt_row(self) -> None:
        self._credit_card('Кредитка')

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'accounts-hero-credit-debt')
        self.assertNotContains(response, 'Долг по кредиткам:')

    def test_sidebar_order_places_upcoming_first_and_trend_last(self) -> None:
        self._debit('Дебет')

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        upcoming = content.index('id="accounts-upcoming-payments"')
        last_ops = content.index('id="accounts-last-operations"')
        trend = content.index('id="balance-trend-widget"')
        self.assertLess(upcoming, last_ops)
        self.assertLess(last_ops, trend)

    def test_only_month_pulse_has_analytics_currency_switcher(self) -> None:
        self._debit('Дебет RUB', currency='RUB')
        self._debit('Дебет USD', currency='USD')

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        self.assertEqual(content.count('analytics-currency-switcher'), 1)
        self.assertEqual(content.count('Валюта аналитики'), 1)
        pulse_start = content.index('id="accounts-month-pulse"')
        pulse_end = content.index('accounts-toolbar', pulse_start)
        pulse = content[pulse_start:pulse_end]
        self.assertIn('analytics-currency-switcher', pulse)
        trend_start = content.index('id="balance-trend-widget"')
        trend_end = content.index('</aside>', trend_start)
        trend = content[trend_start:trend_end]
        self.assertNotIn('analytics-currency-switcher', trend)


class HeroFamilyBalanceScopeTest(AccountDashboardBase):
    def test_hero_shows_family_total_on_default_my_scope(self) -> None:
        family_group = Group.objects.create(name='Family')
        wife = cast('User', UserFactory(username='family-wife'))
        outsider = cast('User', UserFactory(username='family-outsider'))
        FamilyGroupMembership.objects.create(
            group=family_group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=family_group,
            user=wife,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        self._debit('Семейный дебет', balance='12000.00')
        Account.objects.create(
            user=outsider,
            name_account='Чужой дебет',
            balance=Decimal('999999.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
            bank=self.bank,
        )
        self.client.force_login(wife)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['sum_all_accounts_in_group'],
            {'RUB': Decimal('12000.00')},
        )
        content = response.content.decode('utf-8')
        hero_total = content.split('id="accounts-hero-amt-value"', 1)[1].split(
            'id="accounts-hero-credit"',
            1,
        )[0]
        self.assertIn('12 000', hero_total)
        self.assertNotIn('999 999', hero_total)
        self.assertNotContains(response, 'Семейный дебет')
        self.assertNotContains(response, 'Чужой дебет')

    def test_hero_shows_my_debit_balance_for_family_member(self) -> None:
        family_group = Group.objects.create(name='Family')
        wife = cast('User', UserFactory(username='family-wife'))
        FamilyGroupMembership.objects.create(
            group=family_group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=family_group,
            user=wife,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        self._debit('Семейный дебет', balance='12000.00')
        Account.objects.create(
            user=wife,
            name_account='Личный дебет',
            balance=Decimal('3000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
            bank=self.bank,
        )
        Account.objects.create(
            user=wife,
            name_account='Личная кредитка',
            balance=Decimal('700.00'),
            limit_credit=Decimal('1000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            bank=self.bank,
        )
        Account.objects.create_deposit(
            user=wife,
            name_account='Личный вклад',
            balance=Decimal('500.00'),
            currency='RUB',
            bank=self.bank,
        )
        self.client.force_login(wife)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['sum_all_accounts_in_group'],
            {'RUB': Decimal('15000.00')},
        )
        self.assertEqual(
            response.context['my_debit_balances'],
            {'RUB': Decimal('3000.00')},
        )
        content = response.content.decode('utf-8')
        self.assertIn('Мой баланс', content)
        my_balance = content.split(
            'id="accounts-hero-my-amt-value"',
            1,
        )[1].split('accounts-hero-breakdown', 1)[0]
        self.assertIn('3 000', my_balance)
        self.assertNotIn('700', my_balance)
        self.assertNotIn('500', my_balance)

        htmx_response = self.client.get(
            self.url,
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(htmx_response.status_code, 200)
        self.assertContains(htmx_response, 'accounts-hero-my-amt-value')

    def test_lone_user_has_no_my_balance_row(self) -> None:
        self._debit('Только мой дебет', balance='12000.00')

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['my_debit_balances'],
            {'RUB': Decimal('12000.00')},
        )
        self.assertNotContains(response, 'Мой баланс')
        self.assertNotContains(response, 'accounts-hero-my-amt-value')

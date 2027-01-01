"""Tests for the Month Pulse card in AccountView."""

from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import formats, timezone
from django.utils.html import escape

from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositCapitalizationEvent,
)
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership

User = get_user_model()

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User as UserType
else:
    UserType = get_user_model()
MINUS = constants.MONEY_MINUS_SIGN


class MonthPulseViewTest(TestCase):
    """Verify Month Pulse KPIs, budget limit, currency switcher, and HTMX."""

    user: ClassVar[UserType]
    rub_account: ClassVar[Account]
    income_category: ClassVar[Category]
    expense_category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='pulse-user',
            password='password123',
        )
        cls.rub_account = Account.objects.create(
            user=cls.user,
            name_account='RUB Main',
            currency='RUB',
            balance=Decimal('10000.00'),
        )
        cls.income_category = Category.objects.create(
            user=cls.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        cls.expense_category = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.url = reverse('finance_account:list')
        self.now = timezone.now()
        self.period_start = timezone.localdate().replace(day=1)

    def test_kpis_in_context_and_no_limit_hidden(self) -> None:
        Transaction.objects.create(
            user=self.user,
            account=self.rub_account,
            category=self.income_category,
            amount=Decimal('50000.00'),
            type=TransactionType.INCOME,
            date=self.now,
        )
        Transaction.objects.create(
            user=self.user,
            account=self.rub_account,
            category=self.expense_category,
            amount=Decimal('12000.00'),
            type=TransactionType.EXPENSE,
            date=self.now,
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        pulse = response.context['month_pulse']
        self.assertEqual(pulse['income'], Decimal('50000.00'))
        self.assertEqual(pulse['expenses'], Decimal('12000.00'))
        self.assertEqual(pulse['net_result'], Decimal('38000.00'))
        self.assertIsNone(pulse['budget_limit'])
        self.assertEqual(pulse['period_start'], self.period_start)
        month_name = formats.date_format(self.period_start, 'F')
        self.assertContains(response, 'accounts-month-pulse')
        self.assertContains(response, f'Пульс · {month_name}')
        self.assertNotContains(response, 'Общий лимит:')

    def test_total_budget_limit_shown_and_category_limit_ignored(self) -> None:
        Transaction.objects.create(
            user=self.user,
            account=self.rub_account,
            category=self.expense_category,
            amount=Decimal('15000.00'),
            type=TransactionType.EXPENSE,
            date=self.now,
        )
        Budget.objects.create(
            user=self.user,
            category=self.expense_category,
            period=self.period_start,
            currency='RUB',
            amount_limit=Decimal('5000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=None,
            period=self.period_start,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        pulse = response.context['month_pulse']
        self.assertEqual(pulse['budget_limit'], Decimal('30000.00'))
        self.assertEqual(pulse['budget_pct'], 50)
        self.assertFalse(pulse['budget_over'])
        self.assertContains(response, 'Общий лимит:')
        self.assertContains(response, '<progress')
        self.assertContains(response, reverse('budget:list'))
        query = parse_qs(urlparse(pulse['budget_url']).query)
        self.assertEqual(query['currency'], ['RUB'])
        self.assertNotIn('scope', query)

    def test_multicurrency_switcher_and_isolation(self) -> None:
        usd_account = Account.objects.create(
            user=self.user,
            name_account='USD Card',
            currency='USD',
            balance=Decimal('500.00'),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.rub_account,
            category=self.income_category,
            amount=Decimal('10000.00'),
            type=TransactionType.INCOME,
            date=self.now,
        )
        Transaction.objects.create(
            user=self.user,
            account=usd_account,
            category=self.income_category,
            amount=Decimal('250.00'),
            type=TransactionType.INCOME,
            date=self.now,
        )

        response = self.client.get(self.url, {'currency': 'USD'})

        self.assertEqual(response.status_code, 200)
        pulse = response.context['month_pulse']
        self.assertEqual(pulse['currency'], 'USD')
        self.assertEqual(pulse['income'], Decimal('250.00'))
        self.assertContains(response, 'aria-label="Валюта аналитики"')
        self.assertContains(response, 'analytics-currency-switcher')
        self.assertContains(response, 'hx-target="#account-cards-block"')
        content = response.content.decode('utf-8')
        self.assertEqual(content.count('analytics-currency-switcher'), 1)

    def test_currency_switch_updates_pulse_and_trend_in_htmx(self) -> None:
        usd_account = Account.objects.create(
            user=self.user,
            name_account='USD Card',
            currency='USD',
            balance=Decimal('500.00'),
        )
        Transaction.objects.create(
            user=self.user,
            account=usd_account,
            category=self.income_category,
            amount=Decimal('250.00'),
            type=TransactionType.INCOME,
            date=self.now,
        )

        response = self.client.get(
            self.url,
            {'currency': 'USD'},
            headers={'HX-Request': 'true'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        self.assertEqual(content.count('analytics-currency-switcher'), 1)
        self.assertIn('id="accounts-month-pulse" hx-swap-oob="true"', content)
        self.assertIn(
            'id="balance-trend-widget" hx-swap-oob="true"',
            content,
        )
        self.assertEqual(response.context['month_pulse']['currency'], 'USD')
        self.assertEqual(response.context['analytics_currency'].currency, 'USD')

    def test_htmx_group_switch_updates_month_pulse_oob(self) -> None:
        member = User.objects.create_user(
            username='pulse-member',
            password='password123',
        )
        group = Group.objects.create(name='Pulse Family')
        FamilyGroupMembership.objects.create(group=group, user=self.user)
        FamilyGroupMembership.objects.create(group=group, user=member)
        member_account = Account.objects.create(
            user=member,
            name_account='Member RUB',
            currency='RUB',
            balance=Decimal('2000.00'),
        )
        member_cat = Category.objects.create(
            user=member,
            name='Member Expense',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=member,
            account=member_account,
            category=member_cat,
            amount=Decimal('750.00'),
            type=TransactionType.EXPENSE,
            date=self.now,
        )

        response = self.client.get(
            self.url,
            {'group_id': str(group.pk)},
            headers={'HX-Request': 'true'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            'finance_account/_account_dashboard_partial.html',
        )
        pulse = response.context['month_pulse']
        self.assertEqual(pulse['expenses'], Decimal('750.00'))
        self.assertEqual(pulse['net_result'], Decimal('-750.00'))
        self.assertContains(
            response,
            'id="accounts-month-pulse" hx-swap-oob="true"',
        )

    def test_budget_url_carries_group_and_currency(self) -> None:
        member = User.objects.create_user(
            username='pulse-scope-member',
            password='password123',
        )
        group = Group.objects.create(name='Pulse Scope Family')
        FamilyGroupMembership.objects.create(group=group, user=self.user)
        FamilyGroupMembership.objects.create(group=group, user=member)
        Budget.objects.create(
            user=self.user,
            category=None,
            period=self.period_start,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )

        response = self.client.get(
            self.url,
            {'group_id': str(group.pk), 'currency': 'RUB'},
        )

        self.assertEqual(response.status_code, 200)
        pulse = response.context['month_pulse']
        parsed = urlparse(pulse['budget_url'])
        self.assertEqual(parsed.path, reverse('budget:list'))
        query = parse_qs(parsed.query)
        self.assertEqual(query['group_id'], [str(group.pk)])
        self.assertEqual(query['currency'], ['RUB'])
        self.assertNotIn('scope', query)
        self.assertContains(response, f'group_id={group.pk}')

    def test_budget_link_shown_for_group_without_limit(self) -> None:
        member_a = User.objects.create_user(
            username='pulse-empty-a',
            password='password123',
        )
        member_b = User.objects.create_user(
            username='pulse-empty-b',
            password='password123',
        )
        group_a = Group.objects.create(name='Pulse Empty A')
        group_b = Group.objects.create(name='Pulse Empty B')
        for group, member in ((group_a, member_a), (group_b, member_b)):
            FamilyGroupMembership.objects.create(group=group, user=self.user)
            FamilyGroupMembership.objects.create(
                group=group,
                user=member,
            )

        response = self.client.get(
            self.url,
            {'group_id': str(group_a.pk), 'currency': 'RUB'},
        )

        self.assertEqual(response.status_code, 200)
        pulse = response.context['month_pulse']
        self.assertIsNone(pulse['budget_limit'])
        parsed = urlparse(pulse['budget_url'])
        query = parse_qs(parsed.query)
        self.assertEqual(query['group_id'], [str(group_a.pk)])
        self.assertEqual(query['currency'], ['RUB'])
        self.assertContains(
            response,
            f'href="{escape(pulse["budget_url"])}"',
        )

    def test_budget_url_keeps_selected_group_limit(self) -> None:
        member_a = User.objects.create_user(
            username='pulse-team-a',
            password='password123',
        )
        member_b = User.objects.create_user(
            username='pulse-team-b',
            password='password123',
        )
        group_a = Group.objects.create(name='Pulse Group A')
        group_b = Group.objects.create(name='Pulse Group B')
        for group, member in ((group_a, member_a), (group_b, member_b)):
            FamilyGroupMembership.objects.create(group=group, user=self.user)
            FamilyGroupMembership.objects.create(
                group=group,
                user=member,
            )
        Budget.objects.create(
            user=self.user,
            category=None,
            period=self.period_start,
            currency='RUB',
            amount_limit=Decimal('10000.00'),
        )
        Budget.objects.create(
            user=member_b,
            category=None,
            period=self.period_start,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
        )
        Budget.objects.create(
            group=group_a,
            user=None,
            category=None,
            period=self.period_start,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )

        response = self.client.get(
            self.url,
            {'group_id': str(group_a.pk), 'currency': 'RUB'},
        )

        self.assertEqual(response.status_code, 200)
        pulse = response.context['month_pulse']
        self.assertEqual(pulse['budget_limit'], Decimal('30000.00'))
        self.assertTrue(pulse['budget_group_selected'])

        budget_response = self.client.get(pulse['budget_url'])

        self.assertEqual(budget_response.status_code, 200)
        month_budget = budget_response.context['month_budget']
        self.assertEqual(
            month_budget['period'],
            self.period_start,
        )
        self.assertEqual(
            month_budget['overall_limit'],
            Decimal('30000.00'),
        )

    def test_budget_spent_ignores_deposit_withholding(self) -> None:
        deposit = self._create_deposit()
        today = timezone.localdate()
        DepositCapitalizationEvent.objects.create(
            deposit=deposit,
            gross=Decimal('0.00'),
            withholding=Decimal('100.00'),
            net=Decimal('0.00'),
            posting_on=today,
            value_on=today,
        )
        Budget.objects.create(
            user=self.user,
            category=None,
            period=self.period_start,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        pulse = response.context['month_pulse']
        self.assertEqual(pulse['expenses'], Decimal('100.00'))
        self.assertEqual(pulse['budget_limit'], Decimal('30000.00'))
        self.assertEqual(pulse['budget_spent'], Decimal('0.00'))
        self.assertEqual(pulse['budget_pct'], 0)
        self.assertFalse(pulse['budget_over'])

    def test_reversed_interest_renders_without_double_signs(self) -> None:
        deposit = self._create_deposit()
        previous_month = (self.period_start - timedelta(days=1)).replace(
            day=1,
        )
        original = DepositCapitalizationEvent.objects.create(
            deposit=deposit,
            gross=Decimal('100.00'),
            withholding=Decimal('10.00'),
            net=Decimal('90.00'),
            posting_on=previous_month,
            value_on=previous_month,
        )
        today = timezone.localdate()
        DepositCapitalizationEvent.objects.create(
            deposit=deposit,
            gross=Decimal('100.00'),
            withholding=Decimal('10.00'),
            net=Decimal('90.00'),
            posting_on=today,
            value_on=today,
            reversal_of=original,
            reversal_reason='Банк отменил выплату.',
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        pulse = response.context['month_pulse']
        self.assertEqual(pulse['income'], Decimal('-100.00'))
        self.assertEqual(pulse['income_sign'], MINUS)
        self.assertEqual(pulse['income_abs'], Decimal('100.00'))
        self.assertEqual(pulse['expenses'], Decimal('-10.00'))
        self.assertEqual(pulse['expenses_sign'], '+')
        self.assertEqual(pulse['expenses_abs'], Decimal('10.00'))
        self.assertEqual(pulse['net_result'], Decimal('-90.00'))
        self.assertEqual(pulse['net_result_sign'], MINUS)
        self.assertEqual(pulse['net_result_abs'], Decimal('90.00'))
        self.assertContains(response, f'{MINUS}100.00 RUB')
        self.assertContains(response, '+10.00 RUB')
        self.assertNotContains(response, '+-100.00')
        self.assertNotContains(response, f'{MINUS}-10.00')

    def _create_deposit(self) -> Deposit:
        deposit_account = Account.objects.create_deposit(
            user=self.user,
            name_account='Pulse Deposit',
            currency='RUB',
            balance=Decimal('5000.00'),
        )
        bank, _ = Bank.objects.get_or_create(
            code='SBERBANK',
            defaults={'name': 'Сбербанк', 'is_system': True},
        )
        return Deposit.objects.create(
            account=deposit_account,
            name='Pulse Deposit',
            bank=bank,
        )

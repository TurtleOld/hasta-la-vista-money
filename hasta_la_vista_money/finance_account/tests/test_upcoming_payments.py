"""Tests for the upcoming payments sidebar widget and Hero summaries."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.finance_account.services.credit_debt import (
    credit_debt_by_currency,
)
from hasta_la_vista_money.finance_account.services.upcoming_payments import (
    build_upcoming_credit_card_schedules,
    build_upcoming_payments_context,
)
from hasta_la_vista_money.loan.models import Loan, PaymentSchedule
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


class _FakeRecurringSource:
    def __init__(self, events: list[dict[str, object]]) -> None:
        self._events = events
        self.calendar_events_called = False
        self.planned_calendar_events_called = False

    def calendar_events(
        self,
        *,
        users: object,
        today: date,
        months: int,
    ) -> list[dict[str, object]]:
        self.calendar_events_called = True
        return self._events


class _FakeReadOnlyRecurringSource(_FakeRecurringSource):
    def planned_calendar_events(
        self,
        *,
        users: object,
        today: date,
        months: int,
    ) -> list[dict[str, object]]:
        self.planned_calendar_events_called = True
        return self._events


class CreditDebtByCurrencyTest(TestCase):
    """Unit tests for currency-grouped credit card debt."""

    user: ClassVar[UserType]
    sberbank: ClassVar[Bank]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='multicurrency_debt_user',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.sberbank = Bank.objects.get(code='SBERBANK')

    def test_groups_by_currency_and_skips_overpayment(self) -> None:
        Account.objects.create(
            user=self.user,
            name_account='RUB Card 1',
            balance=Decimal('80000.00'),
            limit_credit=Decimal('100000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            bank=self.sberbank,
        )
        Account.objects.create(
            user=self.user,
            name_account='RUB Card Overpaid',
            balance=Decimal('105000.00'),
            limit_credit=Decimal('100000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            bank=self.sberbank,
        )
        Account.objects.create(
            user=self.user,
            name_account='USD Card',
            balance=Decimal('1500.00'),
            limit_credit=Decimal('2000.00'),
            currency='USD',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            bank=self.sberbank,
        )

        result = credit_debt_by_currency(Account.objects.by_user(self.user))

        self.assertEqual(
            result,
            {'RUB': Decimal('20000.00'), 'USD': Decimal('500.00')},
        )

    def test_empty_when_no_debt(self) -> None:
        Account.objects.create(
            user=self.user,
            name_account='Zero Debt Card',
            balance=Decimal('50000.00'),
            limit_credit=Decimal('50000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            bank=self.sberbank,
        )

        self.assertEqual(
            credit_debt_by_currency(Account.objects.by_user(self.user)),
            {},
        )


class UpcomingPaymentsContextTest(TestCase):
    """Unit tests for build_upcoming_payments_context."""

    user: ClassVar[UserType]
    sberbank: ClassVar[Bank]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='upcoming_user',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.sberbank = Bank.objects.get(code='SBERBANK')

    def setUp(self) -> None:
        self.today = date(2026, 12, 20)

    def test_combines_grace_loan_and_expense_recurring(self) -> None:
        account = Account.objects.create(
            user=self.user,
            name_account='Loan Account',
            balance=Decimal('100000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
            bank=self.sberbank,
        )
        loan = Loan.objects.create(
            user=self.user,
            account=account,
            loan_amount=Decimal('100000.00'),
            annual_interest_rate=Decimal('10.00'),
            period_loan=12,
            type_loan='Annuity',
            date=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        )
        PaymentSchedule.objects.create(
            user=self.user,
            loan=loan,
            date=datetime.combine(
                self.today + timedelta(days=5),
                datetime.min.time(),
                tzinfo=UTC,
            ),
            monthly_payment=Decimal('10000.00'),
            balance=Decimal('90000.00'),
            interest=Decimal('800.00'),
            principal_payment=Decimal('9200.00'),
        )
        credit_cards = [
            {
                'name': 'СберКарта',
                'currency': 'RUB',
                'payment_schedule': [
                    {
                        'payment_due': (
                            self.today - timedelta(days=2)
                        ).strftime('%d.%m.%Y'),
                        'remaining_debt': Decimal('5000.00'),
                        'is_overdue': True,
                    },
                ],
            },
        ]
        recurring = _FakeRecurringSource(
            [
                {
                    'date': self.today + timedelta(days=2),
                    'type': constants.PAYMENT_CALENDAR_RECURRING,
                    'title': 'Подписка',
                    'amount': Decimal('500.00'),
                    'currency': 'USD',
                    'is_overdue': False,
                    'movement_type': TransactionType.EXPENSE,
                },
                {
                    'date': self.today + timedelta(days=3),
                    'type': constants.PAYMENT_CALENDAR_RECURRING,
                    'title': 'Зарплата',
                    'amount': Decimal('50000.00'),
                    'currency': 'RUB',
                    'is_overdue': False,
                    'movement_type': TransactionType.INCOME,
                },
                {
                    'date': self.today + timedelta(days=20),
                    'type': constants.PAYMENT_CALENDAR_RECURRING,
                    'title': 'Поздний платёж',
                    'amount': Decimal('1000.00'),
                    'currency': 'RUB',
                    'is_overdue': False,
                    'movement_type': TransactionType.EXPENSE,
                },
            ],
        )

        ctx = build_upcoming_payments_context(
            users=[self.user],
            credit_cards=credit_cards,
            today=self.today,
            recurring=recurring,
        )

        self.assertEqual(ctx['upcoming_payments_total_count'], 3)
        self.assertEqual(
            ctx['upcoming_payments_totals'],
            {'RUB': Decimal('15000.00'), 'USD': Decimal('500.00')},
        )
        self.assertTrue(ctx['upcoming_payments'][0]['is_overdue'])
        self.assertTrue(ctx['upcoming_payments'][1]['is_urgent'])
        self.assertFalse(ctx['upcoming_payments'][2]['is_urgent'])

    def test_uses_read_only_planned_calendar_events_and_family_links(
        self,
    ) -> None:
        other_user = User.objects.create_user(
            username='family_card_owner',
            password='testpass123',  # nosec B106: test-only password
        )
        own_card = Account.objects.create(
            user=self.user,
            name_account='MyCard',
            balance=Decimal('90000.00'),
            limit_credit=Decimal('100000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            bank=self.sberbank,
        )
        other_card = Account.objects.create(
            user=other_user,
            name_account='OtherCard',
            balance=Decimal('80000.00'),
            limit_credit=Decimal('100000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            bank=self.sberbank,
        )
        due = (self.today + timedelta(days=3)).strftime('%d.%m.%Y')
        credit_cards = [
            {
                'name': own_card.name_account,
                'currency': 'RUB',
                'card_obj': own_card,
                'payment_schedule': [
                    {
                        'payment_due': due,
                        'remaining_debt': Decimal('1000.00'),
                        'is_overdue': False,
                    },
                ],
            },
            {
                'name': other_card.name_account,
                'currency': 'RUB',
                'card_obj': other_card,
                'payment_schedule': [
                    {
                        'payment_due': due,
                        'remaining_debt': Decimal('2000.00'),
                        'is_overdue': False,
                    },
                ],
            },
        ]
        recurring = _FakeReadOnlyRecurringSource(
            [
                {
                    'date': self.today + timedelta(days=4),
                    'type': constants.PAYMENT_CALENDAR_RECURRING,
                    'title': 'Семейная подписка',
                    'amount': Decimal('500.00'),
                    'currency': 'RUB',
                    'is_overdue': False,
                    'movement_type': TransactionType.EXPENSE,
                },
            ],
        )

        ctx = build_upcoming_payments_context(
            users=[self.user, other_user],
            credit_cards=credit_cards,
            today=self.today,
            recurring=recurring,
            current_user_id=self.user.pk,
            group_id='42',
        )

        self.assertTrue(recurring.planned_calendar_events_called)
        self.assertFalse(recurring.calendar_events_called)
        urls = [e['action_url'] for e in ctx['upcoming_payments']]
        self.assertIn(f'to_account={own_card.pk}', urls[0])
        self.assertIn('group_id=42', urls[1])
        self.assertIn('group_id=42', urls[2])

    def test_other_user_loan_links_to_family_calendar(self) -> None:
        other_user = User.objects.create_user(
            username='family_loan_owner',
            password='testpass123',  # nosec B106: test-only password
        )
        other_account = Account.objects.create(
            user=other_user,
            name_account='Partner Loan Account',
            balance=Decimal('100000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
            bank=self.sberbank,
        )
        other_loan = Loan.objects.create(
            user=other_user,
            account=other_account,
            loan_amount=Decimal('50000.00'),
            annual_interest_rate=Decimal('10.00'),
            period_loan=12,
            type_loan='Annuity',
            date=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        )
        PaymentSchedule.objects.create(
            user=other_user,
            loan=other_loan,
            date=datetime.combine(
                self.today + timedelta(days=5),
                datetime.min.time(),
                tzinfo=UTC,
            ),
            monthly_payment=Decimal('5000.00'),
            balance=Decimal('45000.00'),
            interest=Decimal('400.00'),
            principal_payment=Decimal('4600.00'),
        )

        ctx = build_upcoming_payments_context(
            users=[self.user, other_user],
            credit_cards=[],
            today=self.today,
            current_user_id=self.user.pk,
            group_id='42',
        )

        self.assertEqual(ctx['upcoming_payments_total_count'], 1)
        action_url = ctx['upcoming_payments'][0]['action_url']
        self.assertIn('tab=calendar', action_url)
        self.assertIn('group_id=42', action_url)
        self.assertNotIn(reverse('loan:list'), action_url)

    def test_includes_overdue_grace_older_than_six_months(self) -> None:
        old_card = Account.objects.create(
            user=self.user,
            name_account='OldDebtCard',
            balance=Decimal('90000.00'),
            limit_credit=Decimal('100000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            bank=self.sberbank,
        )
        category = Category.objects.create(
            user=self.user,
            name='Покупки',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=old_card,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal('10000.00'),
            date=datetime.combine(
                self.today - timedelta(days=260),
                datetime.min.time(),
                tzinfo=UTC,
            ),
        )
        account_service = (
            ApplicationContainer().finance_account.account_service()
        )
        credit_cards = build_upcoming_credit_card_schedules(
            [old_card],
            account_service,
            today=self.today,
        )

        ctx = build_upcoming_payments_context(
            users=[self.user],
            credit_cards=credit_cards,
            today=self.today,
            current_user_id=self.user.pk,
        )

        self.assertEqual(ctx['upcoming_payments_total_count'], 1)
        self.assertEqual(
            ctx['upcoming_payments_totals'],
            {'RUB': Decimal('10000.00')},
        )
        self.assertTrue(ctx['upcoming_payments'][0]['is_overdue'])
        self.assertIn(
            f'to_account={old_card.pk}',
            ctx['upcoming_payments'][0]['action_url'],
        )


class AccountDashboardHeroAndUpcomingViewTest(TestCase):
    """Integration tests for Hero summaries and upcoming payments card."""

    user: ClassVar[UserType]
    sberbank: ClassVar[Bank]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='hero_view_user',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.sberbank = Bank.objects.get(code='SBERBANK')
        Account.objects.create(
            user=cls.user,
            name_account='Кредитка',
            balance=Decimal('70000.00'),
            limit_credit=Decimal('100000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            bank=cls.sberbank,
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def test_hero_omits_debt_row_and_row_shows_card_debt(self) -> None:
        response = self.client.get(reverse('finance_account:list'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'accounts-hero-credit-debt')
        self.assertNotContains(response, 'Долг по кредиткам:')
        self.assertContains(response, 'accounts-row-debt')
        self.assertContains(response, '30 000')
        self.assertContains(response, 'id="accounts-hero-credit"')
        self.assertContains(response, 'Доступно по кредиткам:')
        self.assertContains(response, '70 000')
        content = response.content.decode('utf-8')
        hero_credit_block = content.split('id="accounts-hero-credit"', 1)[
            1
        ].split('</div>', 1)[0]
        self.assertNotIn(
            'accounts-hero-summary-value-negative',
            hero_credit_block,
        )
        self.assertContains(
            response,
            'На ближайшие 14 дней обязательных платежей нет',
        )

    def test_hero_credit_available_counts_only_credit_cards(self) -> None:
        Account.objects.create(
            user=self.user,
            name_account='Потребительский кредит',
            balance=Decimal('200000.00'),
            limit_credit=Decimal('200000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT,
            bank=self.sberbank,
        )

        response = self.client.get(reverse('finance_account:list'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['credit_card_available_by_currency'],
            {'RUB': Decimal('70000.00')},
        )
        content = response.content.decode('utf-8')
        hero_credit_block = content.split('id="accounts-hero-credit"', 1)[
            1
        ].split('</div>', 1)[0]
        self.assertIn('70 000', hero_credit_block)
        self.assertNotIn('270 000', hero_credit_block)

    def test_htmx_group_switch_includes_oob_blocks(self) -> None:
        family_group = Group.objects.create(name='Семья')
        partner = User.objects.create_user(
            username='hero_partner_user',
            password='testpass123',  # nosec B106: test-only password
        )
        FamilyGroupMembership.objects.create(
            group=family_group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=family_group,
            user=partner,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        Account.objects.create(
            user=partner,
            name_account='Кредитка партнёра',
            balance=Decimal('85000.00'),
            limit_credit=Decimal('100000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            bank=self.sberbank,
        )

        response = self.client.get(
            reverse('finance_account:list'),
            {'group_id': str(family_group.pk)},
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        self.assertNotIn('accounts-hero-credit-debt', content)
        self.assertNotIn('Долг по кредиткам:', content)
        self.assertIn(
            'id="accounts-hero-credit" hx-swap-oob="true"',
            content,
        )
        hero_credit_oob = content.split(
            'id="accounts-hero-credit" hx-swap-oob="true"',
            1,
        )[1].split('</div>', 1)[0]
        self.assertNotIn(
            'accounts-hero-summary-value-negative',
            hero_credit_oob,
        )
        self.assertIn('155 000', hero_credit_oob)
        self.assertIn(
            'id="accounts-upcoming-payments" hx-swap-oob="true"',
            content,
        )
        self.assertIn(
            'id="accounts-upcoming-calendar-link" hx-swap-oob="true"',
            content,
        )
        self.assertIn(f'?group_id={family_group.pk}', content)
        self.assertIn('30 000', content)
        self.assertIn('15 000', content)

        full_response = self.client.get(
            reverse('finance_account:list'),
            {'group_id': str(family_group.pk)},
        )
        self.assertEqual(full_response.status_code, 200)
        self.assertContains(full_response, 'hx-history="false"')
        self.assertContains(
            full_response,
            f'?group_id={family_group.pk}',
        )

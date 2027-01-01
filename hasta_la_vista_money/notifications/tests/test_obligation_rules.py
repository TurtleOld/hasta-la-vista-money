from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, cast
from zoneinfo import ZoneInfo

from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django_celery_beat.models import PeriodicTask

from config.containers import ApplicationContainer
from hasta_la_vista_money.constants import (
    ACCOUNT_TYPE_CREDIT_CARD,
    ACCOUNT_TYPE_DEBIT,
    ACCOUNT_TYPE_DEBIT_CARD,
)
from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositInterestForecast,
    DepositTerm,
)
from hasta_la_vista_money.finance_account.models import (
    Account,
    Bank,
    TransferMoneyLog,
)
from hasta_la_vista_money.loan.models import (
    Loan,
    PaymentMakeLoan,
    PaymentSchedule,
)
from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationPreference,
)
from hasta_la_vista_money.notifications.services import (
    NotificationEvaluationService,
)
from hasta_la_vista_money.notifications.tasks import (
    evaluate_obligation_rules,
)
from hasta_la_vista_money.recurring.models import (
    FrequencyUnit,
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
    RecurringOperationStatus,
    RollRule,
    StopRule,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import FamilyGroupMembership

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User

NOW = datetime(2026, 9, 26, 12, 0, tzinfo=UTC)
TODAY = date(2026, 9, 26)


def _notification_service() -> Any:
    return ApplicationContainer().notifications.notification_service()


class ObligationRulesTestCase(TestCase):
    bank: ClassVar[Bank]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.bank = Bank.objects.get(code='SBERBANK')

    def setUp(self) -> None:
        self.user = UserFactory.create()
        self.container = ApplicationContainer()
        self.service = (
            self.container.notifications.notification_evaluation_service()
        )

    def preference(self, user: 'User | None' = None) -> NotificationPreference:
        preference, _ = NotificationPreference.objects.get_or_create(
            user=user or self.user,
        )
        return preference

    def evaluate(
        self,
        user: 'User | None' = None,
        now: datetime = NOW,
    ) -> int:
        return cast(
            'int',
            self.service.evaluate_user(user or self.user, now=now),
        )

    def notifications(
        self,
        user: 'User | None' = None,
        kind: str | None = None,
    ) -> list[Notification]:
        queryset = Notification.objects.filter(user=user or self.user)
        if kind:
            queryset = queryset.filter(kind=kind)
        return list(queryset.order_by('pk'))

    def make_account(
        self,
        user: 'User',
        *,
        name: str = 'Счёт',
        type_account: str = ACCOUNT_TYPE_DEBIT_CARD,
        balance: str = '1000.00',
        currency: str = 'RUB',
        limit_credit: str | None = None,
        bank: Bank | None = None,
    ) -> Account:
        return Account.objects.create(
            user=user,
            name_account=name,
            type_account=type_account,
            balance=Decimal(balance),
            currency=currency,
            bank=bank or self.bank,
            limit_credit=(
                Decimal(limit_credit)
                if limit_credit is not None
                else Decimal(0)
            ),
        )

    def make_credit_card(
        self,
        user: 'User',
        *,
        balance: str = '90000.00',
        limit_credit: str = '100000.00',
        currency: str = 'RUB',
        purchase_amount: str = '10000.00',
        purchase_date: datetime | None = None,
        bank: Bank | None = None,
    ) -> Account:
        card = self.make_account(
            user,
            name='Кредитная карта',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance=balance,
            currency=currency,
            limit_credit=limit_credit,
            bank=bank,
        )
        category = Category.objects.create(
            user=user,
            name=f'Покупки {card.pk}',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=user,
            account=card,
            category=category,
            amount=Decimal(purchase_amount),
            date=purchase_date or datetime(2026, 7, 15, 12, 0, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )
        return card

    def make_loan(
        self,
        user: 'User',
        *,
        due_date: date,
        amount: str = '5000.00',
        currency: str = 'RUB',
        account: Account | None = None,
    ) -> tuple[Loan, PaymentSchedule]:
        loan_account = account or self.make_account(
            user,
            name='Кредитный счёт',
            type_account=ACCOUNT_TYPE_DEBIT,
            balance='0.00',
            currency=currency,
        )
        loan = Loan.objects.create(
            user=user,
            account=loan_account,
            date=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
            loan_amount=Decimal('60000.00'),
            annual_interest_rate=Decimal('10.00'),
            period_loan=12,
        )
        schedule = PaymentSchedule.objects.create(
            user=user,
            loan=loan,
            date=datetime(
                due_date.year,
                due_date.month,
                due_date.day,
                12,
                0,
                tzinfo=UTC,
            ),
            balance=Decimal('50000.00'),
            monthly_payment=Decimal(amount),
            interest=Decimal('500.00'),
            principal_payment=Decimal(amount) - Decimal('500.00'),
        )
        return loan, schedule

    def make_deposit(
        self,
        user: 'User',
        *,
        name: str = 'Вклад',
        balance: str = '10000.00',
        currency: str = 'RUB',
        opened_on: date = date(2026, 1, 1),
        matures_on: date = date(2026, 12, 31),
    ) -> tuple[Deposit, DepositTerm, Account]:
        account = Account.objects.create_deposit(
            user=user,
            name_account=f'Счёт вклада {name} {currency}',
            bank=self.bank,
            currency=currency,
            balance=Decimal(balance),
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
        return deposit, term, account

    def make_planned(
        self,
        user: 'User',
        *,
        start_date: date,
        amount: str = '1000.00',
        operation_type: str = TransactionType.EXPENSE,
        name: str = 'Интернет',
        account: Account | None = None,
    ) -> RecurringOperation:
        account = account or self.make_account(
            user,
            name=f'Счёт {name} {start_date}',
        )
        category_type = operation_type
        category = Category.objects.create(
            user=user,
            name=f'Категория {name} {start_date}',
            type=category_type,
        )
        return RecurringOperation.objects.create(
            user=user,
            name=name,
            type=operation_type,
            amount=Decimal(amount),
            account=account,
            category=category,
            start_date=start_date,
            interval=1,
            frequency_unit=FrequencyUnit.MONTHS,
            roll_rule=RollRule.NONE,
            stop_rule=StopRule.NEVER,
            status=RecurringOperationStatus.ACTIVE,
        )

    def planned_for(self, operation: RecurringOperation) -> PlannedOperation:
        operation.refresh_from_db()
        planned = operation.planned_operations.order_by('due_date').first()
        if planned is None:
            self.fail('Planned operation was not materialised')
        return planned


class CreditCardGraceRuleTest(ObligationRulesTestCase):
    def test_overdue_grace_creates_critical_notification(self) -> None:
        self.make_credit_card(self.user)

        created = self.evaluate(now=datetime(2026, 11, 1, 12, 0, tzinfo=UTC))

        notifications = self.notifications(
            kind=Notification.Kind.CREDIT_CARD_GRACE,
        )
        self.assertEqual(created, 1)
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertEqual(notification.severity, Notification.Severity.DANGER)
        self.assertIn('просрочен', notification.message)
        self.assertIn('10000.00 RUB', notification.message)
        self.assertNotIn('10000.00', notification.masked_message)
        self.assertEqual(notification.currency, 'RUB')
        self.assertEqual(
            notification.action_url.split('?', 1)[0],
            reverse('finance_account:transfer_money'),
        )
        self.assertIn('to_account=', notification.action_url)
        self.assertIn('amount=10000.00', notification.action_url)
        self.assertEqual(notification.action_label, 'Погасить')
        self.assertEqual(notification.status, Notification.Status.ACTIVE)

    def test_grace_end_within_two_days_is_danger(self) -> None:
        self.make_credit_card(self.user)

        self.evaluate(now=datetime(2026, 10, 30, 12, 0, tzinfo=UTC))

        notification = self.notifications(
            kind=Notification.Kind.CREDIT_CARD_GRACE,
        )[0]
        self.assertEqual(notification.severity, Notification.Severity.DANGER)
        self.assertIn('1 дн.', notification.message)
        self.assertIn('10000.00 RUB', notification.message)
        self.assertNotIn('10000.00', notification.masked_message)

    def test_grace_end_within_remind_days_is_warning(self) -> None:
        self.make_credit_card(self.user)

        self.evaluate(now=datetime(2026, 10, 27, 12, 0, tzinfo=UTC))

        notification = self.notifications(
            kind=Notification.Kind.CREDIT_CARD_GRACE,
        )[0]
        self.assertEqual(notification.severity, Notification.Severity.WARNING)
        self.assertIn('4 дн.', notification.message)

    def test_far_grace_end_does_not_notify(self) -> None:
        self.make_credit_card(self.user)

        created = self.evaluate(now=NOW)

        self.assertEqual(created, 0)
        self.assertEqual(self.notifications(), [])

    def test_respects_grace_remind_days(self) -> None:
        self.make_credit_card(self.user)
        preference = self.preference()
        preference.grace_remind_days = 2
        preference.save(update_fields=['grace_remind_days'])

        self.evaluate(now=datetime(2026, 10, 27, 12, 0, tzinfo=UTC))

        self.assertEqual(
            self.notifications(kind=Notification.Kind.CREDIT_CARD_GRACE),
            [],
        )

        preference.grace_remind_days = 10
        preference.save(update_fields=['grace_remind_days'])
        self.evaluate(now=datetime(2026, 10, 27, 12, 0, tzinfo=UTC))
        self.assertEqual(
            len(self.notifications(kind=Notification.Kind.CREDIT_CARD_GRACE)),
            1,
        )

    def test_toggle_disables_rule(self) -> None:
        self.make_credit_card(self.user)
        preference = self.preference()
        preference.notify_credit_cards = False
        preference.save(update_fields=['notify_credit_cards'])

        self.evaluate(now=datetime(2026, 11, 1, 12, 0, tzinfo=UTC))

        self.assertEqual(
            self.notifications(kind=Notification.Kind.CREDIT_CARD_GRACE),
            [],
        )

    def test_repayment_auto_resolves_notification(self) -> None:
        card = self.make_credit_card(self.user)
        now = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
        self.evaluate(now=now)
        notification = self.notifications(
            kind=Notification.Kind.CREDIT_CARD_GRACE,
        )[0]

        debit = self.make_account(self.user, balance='10000.00')
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=debit,
            to_account=card,
            amount=Decimal('10000.00'),
            exchange_date=date(2026, 10, 30),
        )
        card.balance = Decimal('100000.00')
        card.save(update_fields=['balance'])

        self.evaluate(now=now)

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.RESOLVED)
        self.assertIsNotNone(notification.resolved_at)

    def test_full_repayment_after_deadline_resolves_grace(self) -> None:
        card = self.make_credit_card(self.user)
        self.evaluate(now=datetime(2026, 11, 1, 12, 0, tzinfo=UTC))
        notification = self.notifications(
            kind=Notification.Kind.CREDIT_CARD_GRACE,
        )[0]
        self.assertEqual(notification.severity, Notification.Severity.DANGER)

        debit = self.make_account(self.user, balance='10000.00')
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=debit,
            to_account=card,
            amount=Decimal('10000.00'),
            exchange_date=datetime(2026, 11, 2, 12, 0, tzinfo=UTC),
        )
        card.balance = Decimal('100000.00')
        card.save(update_fields=['balance'])
        self.evaluate(now=datetime(2026, 11, 2, 12, 0, tzinfo=UTC))

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.RESOLVED)
        self.assertEqual(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.CREDIT_CARD_GRACE,
                status=Notification.Status.ACTIVE,
            ).count(),
            0,
        )

    def test_raiffeisen_purchases_share_one_debt_cycle(self) -> None:
        raiffeisen = Bank.objects.get(code='RAIFFAISENBANK')
        card = Account.objects.create(
            user=self.user,
            name_account='Райффайзен',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance=Decimal('85000.00'),
            currency='RUB',
            bank=raiffeisen,
            limit_credit=Decimal('100000.00'),
        )
        category = Category.objects.create(
            user=self.user,
            name='Покупки Райф',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=category,
            amount=Decimal('10000.00'),
            date=datetime(2026, 8, 2, 12, 0, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=category,
            amount=Decimal('5000.00'),
            date=datetime(2026, 9, 1, 12, 0, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )
        preference = self.preference()
        preference.grace_remind_days = 7
        preference.save(update_fields=['grace_remind_days'])

        self.evaluate(now=datetime(2026, 11, 15, 12, 0, tzinfo=UTC))

        notifications = self.notifications(
            kind=Notification.Kind.CREDIT_CARD_GRACE,
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertIn('15000.00 RUB', notification.message)
        self.assertEqual(notification.payload['grace_end'], '2026-11-20')
        self.assertEqual(
            notification.payload['month'],
            '08.2026',
        )

    def test_sberbank_own_funds_do_not_create_debt(self) -> None:
        card = self.make_account(
            self.user,
            name='Сбер own funds',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance='100000.00',
            limit_credit='100000.00',
        )
        debit = self.make_account(self.user, balance='1000.00')
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=debit,
            to_account=card,
            amount=Decimal('1000.00'),
            exchange_date=datetime(2026, 11, 1, 12, 0, tzinfo=UTC),
        )
        category = Category.objects.create(
            user=self.user,
            name='Покупки own funds',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=category,
            amount=Decimal('1000.00'),
            date=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )

        self.evaluate(now=datetime(2027, 3, 30, 12, 0, tzinfo=UTC))

        self.assertEqual(
            self.notifications(kind=Notification.Kind.CREDIT_CARD_GRACE),
            [],
        )

    def test_raiffeisen_own_funds_do_not_create_debt(self) -> None:
        raiffeisen = Bank.objects.get(code='RAIFFAISENBANK')
        card = self.make_account(
            self.user,
            name='Райф own funds',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance='100000.00',
            limit_credit='100000.00',
            bank=raiffeisen,
        )
        debit = self.make_account(self.user, balance='1000.00')
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=debit,
            to_account=card,
            amount=Decimal('1000.00'),
            exchange_date=datetime(2026, 11, 1, 12, 0, tzinfo=UTC),
        )
        category = Category.objects.create(
            user=self.user,
            name='Покупки Райф own funds',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=category,
            amount=Decimal('1000.00'),
            date=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )

        self.evaluate(now=datetime(2027, 3, 20, 12, 0, tzinfo=UTC))

        self.assertEqual(
            self.notifications(kind=Notification.Kind.CREDIT_CARD_GRACE),
            [],
        )

    def test_raiffeisen_cycle_starts_after_own_funds_spent(self) -> None:
        raiffeisen = Bank.objects.get(code='RAIFFAISENBANK')
        card = self.make_account(
            self.user,
            name='Райф частичные свои',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance='100000.00',
            limit_credit='100000.00',
            bank=raiffeisen,
        )
        debit = self.make_account(self.user, balance='1000.00')
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=debit,
            to_account=card,
            amount=Decimal('1000.00'),
            exchange_date=datetime(2026, 11, 1, 12, 0, tzinfo=UTC),
        )
        category = Category.objects.create(
            user=self.user,
            name='Покупки Райф частичные',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=category,
            amount=Decimal('400.00'),
            date=datetime(2026, 11, 5, 12, 0, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )
        second_purchase = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=category,
            amount=Decimal('800.00'),
            date=second_purchase,
            type=TransactionType.EXPENSE,
        )
        card.balance = Decimal('99800.00')
        card.save(update_fields=['balance'])
        due = date(2026, 12, 10) + timedelta(days=110)
        preference = self.preference()
        preference.grace_remind_days = 7
        preference.save(update_fields=['grace_remind_days'])

        self.evaluate(
            now=datetime(
                (due - timedelta(days=5)).year,
                (due - timedelta(days=5)).month,
                (due - timedelta(days=5)).day,
                12,
                0,
                tzinfo=UTC,
            ),
        )

        notifications = self.notifications(
            kind=Notification.Kind.CREDIT_CARD_GRACE,
        )
        self.assertEqual(len(notifications), 1)
        self.assertIn('200.00 RUB', notifications[0].message)
        self.assertEqual(
            notifications[0].payload['grace_end'],
            due.isoformat(),
        )

    def test_sberbank_cash_withdrawal_is_not_grace_debt(self) -> None:
        card = self.make_account(
            self.user,
            name='Сбер снятие',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance='99500.00',
            limit_credit='100000.00',
        )
        debit = self.make_account(self.user, balance='0.00')
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=debit,
            to_account=card,
            amount=Decimal('500.00'),
            exchange_date=datetime(2026, 11, 1, 12, 0, tzinfo=UTC),
        )
        category = Category.objects.create(
            user=self.user,
            name='Покупки снятие',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=category,
            amount=Decimal('500.00'),
            date=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=card,
            to_account=debit,
            amount=Decimal('500.00'),
            exchange_date=datetime(2026, 12, 2, 12, 0, tzinfo=UTC),
        )

        self.evaluate(now=datetime(2027, 3, 30, 12, 0, tzinfo=UTC))

        self.assertEqual(
            self.notifications(kind=Notification.Kind.CREDIT_CARD_GRACE),
            [],
        )


class LoanPaymentRuleTest(ObligationRulesTestCase):
    def test_overdue_loan_payment_is_danger(self) -> None:
        self.make_loan(self.user, due_date=TODAY - timedelta(days=2))

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.LOAN_PAYMENT,
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertEqual(notification.severity, Notification.Severity.DANGER)
        self.assertIn('просрочен', notification.message)
        self.assertIn('5000.00 RUB', notification.message)
        self.assertNotIn('5000.00', notification.masked_message)
        self.assertEqual(notification.action_url, reverse('loan:list'))
        self.assertEqual(notification.currency, 'RUB')

    def test_upcoming_loan_payment_is_warning(self) -> None:
        self.make_loan(self.user, due_date=TODAY + timedelta(days=2))

        self.evaluate()

        notification = self.notifications(
            kind=Notification.Kind.LOAN_PAYMENT,
        )[0]
        self.assertEqual(notification.severity, Notification.Severity.WARNING)
        self.assertIn('5000.00 RUB', notification.message)
        self.assertNotIn('5000.00', notification.masked_message)

    def test_respects_loan_remind_days(self) -> None:
        self.make_loan(self.user, due_date=TODAY + timedelta(days=4))

        self.evaluate()
        self.assertEqual(
            self.notifications(kind=Notification.Kind.LOAN_PAYMENT),
            [],
        )

        preference = self.preference()
        preference.loan_remind_days = 5
        preference.save(update_fields=['loan_remind_days'])
        self.evaluate()
        self.assertEqual(
            len(self.notifications(kind=Notification.Kind.LOAN_PAYMENT)),
            1,
        )

    def test_payment_auto_resolves_notification(self) -> None:
        loan, schedule = self.make_loan(
            self.user,
            due_date=TODAY - timedelta(days=1),
        )
        self.evaluate()
        notification = self.notifications(
            kind=Notification.Kind.LOAN_PAYMENT,
        )[0]

        PaymentMakeLoan.objects.create(
            user=self.user,
            account=None,
            loan=loan,
            date=schedule.date,
            amount=Decimal('5000.00'),
        )
        self.evaluate()

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.RESOLVED)

    def test_toggle_disables_rule(self) -> None:
        self.make_loan(self.user, due_date=TODAY - timedelta(days=1))
        preference = self.preference()
        preference.notify_loans = False
        preference.save(update_fields=['notify_loans'])

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.LOAN_PAYMENT),
            [],
        )

    def test_partial_payment_reduces_earliest_installment(self) -> None:
        _, schedule = self.make_loan(
            self.user,
            due_date=TODAY - timedelta(days=1),
            amount='5000.00',
        )
        PaymentMakeLoan.objects.create(
            user=self.user,
            account=None,
            loan=schedule.loan,
            date=schedule.date,
            amount=Decimal('2000.00'),
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.LOAN_PAYMENT,
        )
        self.assertEqual(len(notifications), 1)
        self.assertIn('3000.00 RUB', notifications[0].message)
        self.assertNotIn('5000.00 RUB', notifications[0].message)

    def test_payment_in_next_month_closes_earliest_unpaid(self) -> None:
        loan, first = self.make_loan(
            self.user,
            due_date=TODAY - timedelta(days=45),
            amount='5000.00',
        )
        second_due = TODAY - timedelta(days=10)
        second = PaymentSchedule.objects.create(
            user=self.user,
            loan=loan,
            date=datetime(
                second_due.year,
                second_due.month,
                second_due.day,
                12,
                0,
                tzinfo=UTC,
            ),
            balance=Decimal('45000.00'),
            monthly_payment=Decimal('5000.00'),
            interest=Decimal('500.00'),
            principal_payment=Decimal('4500.00'),
        )
        PaymentMakeLoan.objects.create(
            user=self.user,
            account=None,
            loan=loan,
            date=datetime(
                (TODAY - timedelta(days=20)).year,
                (TODAY - timedelta(days=20)).month,
                (TODAY - timedelta(days=20)).day,
                12,
                0,
                tzinfo=UTC,
            ),
            amount=Decimal('5000.00'),
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.LOAN_PAYMENT,
        )
        self.assertEqual(len(notifications), 1)
        self.assertEqual(notifications[0].payload['schedule_id'], second.pk)
        self.assertEqual(
            notifications[0].severity,
            Notification.Severity.DANGER,
        )
        self.assertNotEqual(first.pk, second.pk)

    def test_due_date_uses_user_local_calendar_day(self) -> None:
        self.user.timezone_name = 'Europe/Moscow'
        self.user.save(update_fields=['timezone_name'])
        _, schedule = self.make_loan(
            self.user,
            due_date=date(2026, 8, 1),
        )
        schedule.date = datetime(
            2026,
            8,
            1,
            0,
            0,
            tzinfo=ZoneInfo('Europe/Moscow'),
        )
        schedule.save(update_fields=['date'])

        self.evaluate(now=datetime(2026, 7, 31, 21, 30, tzinfo=UTC))

        notification = self.notifications(
            kind=Notification.Kind.LOAN_PAYMENT,
        )[0]
        self.assertEqual(notification.severity, Notification.Severity.WARNING)
        self.assertIn('01.08.2026', notification.message)
        self.assertNotIn('31.07.2026', notification.message)


class DepositRulesTest(ObligationRulesTestCase):
    def test_maturity_soon_is_info_and_one_day_is_warning(self) -> None:
        self.make_deposit(
            self.user,
            name='Долгий вклад',
            matures_on=TODAY + timedelta(days=5),
        )
        self.make_deposit(
            self.user,
            name='Скорый вклад',
            matures_on=TODAY + timedelta(days=1),
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.DEPOSIT_MATURITY,
        )
        self.assertEqual(len(notifications), 2)
        by_name = {
            (
                'Долгий вклад'
                if 'Долгий вклад' in item.message
                else 'Скорый вклад'
            ): item
            for item in notifications
        }
        self.assertEqual(
            by_name['Долгий вклад'].severity,
            Notification.Severity.INFO,
        )
        self.assertEqual(
            by_name['Скорый вклад'].severity,
            Notification.Severity.WARNING,
        )
        sample = by_name['Скорый вклад']
        self.assertIn('10000.00 RUB', sample.message)
        self.assertNotIn('10000.00', sample.masked_message)
        self.assertIn(
            reverse('deposits:detail', args=[sample.payload['deposit_id']]),
            sample.action_url,
        )
        self.assertEqual(sample.action_label, 'Открыть вклад')

    def test_respects_deposit_remind_days(self) -> None:
        self.make_deposit(
            self.user,
            matures_on=TODAY + timedelta(days=5),
        )
        preference = self.preference()
        preference.deposit_remind_days = 3
        preference.save(update_fields=['deposit_remind_days'])

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.DEPOSIT_MATURITY),
            [],
        )

    def test_closed_term_auto_resolves_maturity(self) -> None:
        _, term, _ = self.make_deposit(
            self.user,
            matures_on=TODAY + timedelta(days=1),
        )
        self.evaluate()
        notification = self.notifications(
            kind=Notification.Kind.DEPOSIT_MATURITY,
        )[0]

        term.closed_on = TODAY
        term.save(update_fields=['closed_on'])
        self.evaluate()

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.RESOLVED)

    def test_expected_interest_payout_today_and_overdue(self) -> None:
        deposit, term, _ = self.make_deposit(
            self.user,
            matures_on=TODAY + timedelta(days=100),
        )
        DepositInterestForecast.objects.create(
            term=term,
            payout_on=TODAY,
            amount=Decimal('100.00'),
            period_starts_on=TODAY - timedelta(days=30),
            period_ends_on=TODAY,
        )
        DepositInterestForecast.objects.create(
            term=term,
            payout_on=TODAY - timedelta(days=2),
            amount=Decimal('200.00'),
            period_starts_on=TODAY - timedelta(days=60),
            period_ends_on=TODAY - timedelta(days=2),
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.DEPOSIT_INTEREST,
        )
        self.assertEqual(len(notifications), 2)
        severities = {item.severity for item in notifications}
        self.assertEqual(
            severities,
            {Notification.Severity.INFO, Notification.Severity.WARNING},
        )
        sample = notifications[0]
        self.assertIn(deposit.get_absolute_url(), sample.action_url)
        self.assertIn('RUB', sample.message)
        self.assertNotIn('100.00', sample.masked_message)
        self.assertNotIn('200.00', sample.masked_message)

    def test_confirmed_interest_auto_resolves(self) -> None:
        _, term, _ = self.make_deposit(
            self.user,
            matures_on=TODAY + timedelta(days=100),
        )
        forecast = DepositInterestForecast.objects.create(
            term=term,
            payout_on=TODAY - timedelta(days=1),
            amount=Decimal('100.00'),
            period_starts_on=TODAY - timedelta(days=30),
            period_ends_on=TODAY - timedelta(days=1),
        )
        self.evaluate()
        notification = self.notifications(
            kind=Notification.Kind.DEPOSIT_INTEREST,
        )[0]

        forecast.confirmed = True
        forecast.save(update_fields=['confirmed'])
        self.evaluate()

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.RESOLVED)

    def test_toggle_disables_deposit_rules(self) -> None:
        self.make_deposit(
            self.user,
            matures_on=TODAY + timedelta(days=1),
        )
        preference = self.preference()
        preference.notify_deposits = False
        preference.save(update_fields=['notify_deposits'])

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.DEPOSIT_MATURITY),
            [],
        )


class RecurringOperationRuleTest(ObligationRulesTestCase):
    def test_overdue_more_than_three_days_is_danger(self) -> None:
        self.make_planned(
            self.user,
            start_date=TODAY - timedelta(days=5),
            name='Интернет',
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.RECURRING_OPERATION,
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertEqual(notification.severity, Notification.Severity.DANGER)
        self.assertIn('просрочена', notification.message)
        self.assertIn('1000.00 RUB', notification.message)
        self.assertNotIn('1000.00', notification.masked_message)
        self.assertEqual(
            notification.action_url,
            '/finance/recurring/',
        )
        self.assertEqual(notification.currency, 'RUB')

    def test_overdue_within_three_days_is_warning(self) -> None:
        self.make_planned(
            self.user,
            start_date=TODAY - timedelta(days=2),
        )

        self.evaluate()

        notification = self.notifications(
            kind=Notification.Kind.RECURRING_OPERATION,
        )[0]
        self.assertEqual(notification.severity, Notification.Severity.WARNING)

    def test_upcoming_is_info(self) -> None:
        self.make_planned(
            self.user,
            start_date=TODAY + timedelta(days=1),
        )

        self.evaluate()

        notification = self.notifications(
            kind=Notification.Kind.RECURRING_OPERATION,
        )[0]
        self.assertEqual(notification.severity, Notification.Severity.INFO)
        self.assertIn('1000.00 RUB', notification.message)
        self.assertNotIn('1000.00', notification.masked_message)

    def test_respects_recurring_remind_days(self) -> None:
        self.make_planned(
            self.user,
            start_date=TODAY + timedelta(days=2),
        )
        preference = self.preference()
        preference.recurring_remind_days = 1
        preference.save(update_fields=['recurring_remind_days'])

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.RECURRING_OPERATION),
            [],
        )

    def test_materialises_missing_planned_operations(self) -> None:
        operation = self.make_planned(
            self.user,
            start_date=TODAY - timedelta(days=1),
        )

        self.evaluate()

        planned = self.planned_for(operation)
        self.assertEqual(planned.status, PlannedOperationStatus.EXPECTED)
        self.assertEqual(
            len(self.notifications(kind=Notification.Kind.RECURRING_OPERATION)),
            1,
        )

    def test_skipped_operation_auto_resolves(self) -> None:
        operation = self.make_planned(
            self.user,
            start_date=TODAY - timedelta(days=1),
        )
        self.evaluate()
        planned = self.planned_for(operation)
        notification = self.notifications(
            kind=Notification.Kind.RECURRING_OPERATION,
        )[0]

        PlannedOperation.objects.filter(pk=planned.pk).update(
            status=PlannedOperationStatus.SKIPPED,
        )
        self.evaluate()

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.RESOLVED)

    def test_toggle_disables_rule(self) -> None:
        self.make_planned(
            self.user,
            start_date=TODAY - timedelta(days=1),
        )
        preference = self.preference()
        preference.notify_recurring = False
        preference.save(update_fields=['notify_recurring'])

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.RECURRING_OPERATION),
            [],
        )

    def test_annual_operation_within_remind_horizon_is_planned(self) -> None:
        operation = self.make_planned(
            self.user,
            start_date=TODAY + timedelta(days=360),
            name='Годовой платёж',
        )
        operation.interval = 1
        operation.frequency_unit = FrequencyUnit.YEARS
        operation.save(update_fields=['interval', 'frequency_unit'])
        preference = self.preference()
        preference.recurring_remind_days = 365
        preference.save(update_fields=['recurring_remind_days'])

        self.evaluate()

        planned = self.planned_for(operation)
        self.assertEqual(planned.due_date, TODAY + timedelta(days=360))
        notifications = self.notifications(
            kind=Notification.Kind.RECURRING_OPERATION,
        )
        self.assertEqual(len(notifications), 1)
        self.assertIn('Годовой платёж', notifications[0].message)


class CashflowGapRuleTest(ObligationRulesTestCase):
    def test_gap_between_liquid_balance_and_loan_payment(self) -> None:
        debit = self.make_account(self.user, balance='1000.00')
        self.make_loan(
            self.user,
            due_date=TODAY + timedelta(days=5),
            amount='5000.00',
            account=debit,
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.CASHFLOW_GAP,
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertEqual(notification.severity, Notification.Severity.DANGER)
        self.assertIn('4000.00', notification.message)
        self.assertIn('RUB', notification.message)
        self.assertNotIn('4000.00', notification.masked_message)
        self.assertEqual(notification.currency, 'RUB')
        self.assertEqual(notification.action_url, reverse('users:statistics'))
        self.assertEqual(
            notification.action_label,
            'Открыть календарь платежей',
        )

    def test_currencies_are_not_mixed(self) -> None:
        rub_account = self.make_account(
            self.user,
            name='RUB счёт',
            balance='1000.00',
            currency='RUB',
        )
        usd_account = self.make_account(
            self.user,
            name='USD счёт',
            balance='100.00',
            currency='USD',
        )
        self.make_loan(
            self.user,
            due_date=TODAY + timedelta(days=5),
            amount='2000.00',
            currency='RUB',
            account=rub_account,
        )
        self.make_loan(
            self.user,
            due_date=TODAY + timedelta(days=5),
            amount='500.00',
            currency='USD',
            account=usd_account,
        )

        self.evaluate()

        notifications = {
            item.currency: item
            for item in self.notifications(
                kind=Notification.Kind.CASHFLOW_GAP,
            )
        }
        self.assertEqual(set(notifications), {'RUB', 'USD'})
        self.assertIn('1000.00', notifications['RUB'].message)
        self.assertIn('400.00', notifications['USD'].message)
        self.assertNotIn('1000.00', notifications['USD'].message)

    def test_horizon_and_toggle_are_respected(self) -> None:
        debit = self.make_account(self.user, balance='1000.00')
        self.make_loan(
            self.user,
            due_date=TODAY + timedelta(days=5),
            amount='5000.00',
            account=debit,
        )
        preference = self.preference()
        preference.cashflow_horizon_days = 3
        preference.save(update_fields=['cashflow_horizon_days'])

        self.evaluate()
        self.assertEqual(
            self.notifications(kind=Notification.Kind.CASHFLOW_GAP),
            [],
        )

        preference.cashflow_horizon_days = 7
        preference.save(update_fields=['cashflow_horizon_days'])
        self.evaluate()
        self.assertEqual(
            len(self.notifications(kind=Notification.Kind.CASHFLOW_GAP)),
            1,
        )

        preference.notify_cashflow_gap = False
        preference.save(update_fields=['notify_cashflow_gap'])
        self.evaluate()
        notification = Notification.objects.get(
            user=self.user,
            kind=Notification.Kind.CASHFLOW_GAP,
        )
        self.assertEqual(notification.status, Notification.Status.RESOLVED)

    def test_income_recurring_is_not_treated_as_expense(self) -> None:
        self.make_account(
            self.user,
            name='Кошелёк',
            balance='1000.00',
        )
        self.make_planned(
            self.user,
            start_date=TODAY + timedelta(days=1),
            amount='50000.00',
            operation_type=TransactionType.INCOME,
            name='Зарплата',
        )

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.CASHFLOW_GAP),
            [],
        )

    def test_cashflow_includes_card_loan_and_recurring_expense(self) -> None:
        today = date(2026, 10, 27)
        now = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)
        debit = self.make_account(
            self.user,
            name='Дебет',
            balance='5000.00',
        )
        self.make_credit_card(self.user, balance='90000.00')
        self.make_loan(
            self.user,
            due_date=today + timedelta(days=2),
            amount='2000.00',
            account=debit,
        )
        self.make_planned(
            self.user,
            start_date=today + timedelta(days=1),
            amount='3000.00',
            name='ЖКХ',
            account=debit,
        )

        self.evaluate(now=now)

        notification = self.notifications(
            kind=Notification.Kind.CASHFLOW_GAP,
        )[0]
        self.assertIn('10000.00', notification.message)
        self.assertEqual(notification.currency, 'RUB')

    def test_topping_up_account_auto_resolves_gap(self) -> None:
        debit = self.make_account(self.user, balance='1000.00')
        self.make_loan(
            self.user,
            due_date=TODAY + timedelta(days=5),
            amount='5000.00',
            account=debit,
        )
        self.evaluate()
        notification = self.notifications(
            kind=Notification.Kind.CASHFLOW_GAP,
        )[0]

        debit.balance = Decimal('10000.00')
        debit.save(update_fields=['balance'])
        self.evaluate()

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.RESOLVED)

    def test_cashflow_gap_includes_annual_operation_within_horizon(
        self,
    ) -> None:
        account = self.make_account(
            self.user,
            name='Пустой счёт',
            balance='0.00',
        )
        operation = self.make_planned(
            self.user,
            start_date=TODAY + timedelta(days=360),
            amount='1000.00',
            name='Годовой платёж',
            account=account,
        )
        operation.interval = 1
        operation.frequency_unit = FrequencyUnit.YEARS
        operation.save(update_fields=['interval', 'frequency_unit'])
        preference = self.preference()
        preference.cashflow_horizon_days = 365
        preference.save(update_fields=['cashflow_horizon_days'])

        self.evaluate()

        self.assertEqual(
            self.planned_for(operation).due_date,
            TODAY + timedelta(days=360),
        )
        notifications = self.notifications(
            kind=Notification.Kind.CASHFLOW_GAP,
        )
        self.assertEqual(len(notifications), 1)
        self.assertIn('1000.00 RUB', notifications[0].message)


class FamilyNotificationTest(ObligationRulesTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.owner = UserFactory.create()
        self.group = Group.objects.create(name='Семья')
        FamilyGroupMembership.objects.create(
            group=self.group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=self.group,
            user=self.owner,
            role=FamilyGroupMembership.Role.VIEWER,
        )

    def test_family_disabled_does_not_include_other_obligations(self) -> None:
        self.make_loan(
            self.owner,
            due_date=TODAY - timedelta(days=1),
            currency='RUB',
        )

        self.evaluate(self.user)

        self.assertEqual(self.notifications(self.user), [])

    def test_family_skips_noncritical_grace_warning(self) -> None:
        self.make_credit_card(self.owner)
        preference = self.preference(self.user)
        preference.include_family_critical = True
        preference.save(update_fields=['include_family_critical'])

        self.evaluate(
            self.user,
            now=datetime(2026, 10, 26, 12, 0, tzinfo=UTC),
        )

        self.assertEqual(
            self.notifications(
                self.user,
                kind=Notification.Kind.CREDIT_CARD_GRACE,
            ),
            [],
        )

    def test_family_skips_noncritical_loan_warning(self) -> None:
        self.make_loan(
            self.owner,
            due_date=TODAY + timedelta(days=2),
            currency='RUB',
        )
        preference = self.preference(self.user)
        preference.include_family_critical = True
        preference.save(update_fields=['include_family_critical'])

        self.evaluate(self.user)

        self.assertEqual(
            self.notifications(
                self.user,
                kind=Notification.Kind.LOAN_PAYMENT,
            ),
            [],
        )

    def test_family_enabled_receives_other_obligation_with_owner(self) -> None:
        self.make_loan(
            self.owner,
            due_date=TODAY - timedelta(days=1),
            currency='RUB',
        )
        preference = self.preference(self.user)
        preference.include_family_critical = True
        preference.save(update_fields=['include_family_critical'])

        self.evaluate(self.user)

        notifications = self.notifications(
            self.user,
            kind=Notification.Kind.LOAN_PAYMENT,
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertIn(self.owner.username, notification.message)
        self.assertIn(self.owner.username, notification.masked_message)
        self.assertTrue(notification.payload.get('is_family'))
        self.assertTrue(notification.dedup_key.startswith('family:'))

    def test_family_enabled_propagates_only_critical_deposit_maturity(
        self,
    ) -> None:
        self.make_deposit(
            self.owner,
            name='Семейный вклад',
            matures_on=TODAY + timedelta(days=2),
        )
        preference = self.preference(self.user)
        preference.include_family_critical = True
        preference.save(update_fields=['include_family_critical'])

        self.evaluate(self.user)

        self.assertEqual(
            self.notifications(
                self.user,
                kind=Notification.Kind.DEPOSIT_MATURITY,
            ),
            [],
        )

        self.make_deposit(
            self.owner,
            name='Срочный семейный вклад',
            matures_on=TODAY + timedelta(days=1),
        )
        self.evaluate(self.user)

        notifications = self.notifications(
            self.user,
            kind=Notification.Kind.DEPOSIT_MATURITY,
        )
        self.assertEqual(len(notifications), 1)
        self.assertIn(self.owner.username, notifications[0].message)
        self.assertTrue(notifications[0].payload.get('is_family'))

    def test_family_cashflow_contour_aggregates_members(self) -> None:
        self.make_account(
            self.user,
            name='Свой счёт',
            balance='1000.00',
        )
        self.make_loan(
            self.owner,
            due_date=TODAY + timedelta(days=5),
            amount='5000.00',
            currency='RUB',
        )
        preference = self.preference(self.user)
        preference.include_family_critical = True
        preference.save(update_fields=['include_family_critical'])

        self.evaluate(self.user)

        notifications = self.notifications(
            self.user,
            kind=Notification.Kind.CASHFLOW_GAP,
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertTrue(notification.payload.get('is_family'))
        self.assertEqual(notification.dedup_key, 'family:cashflow_gap:RUB')
        self.assertIn('4000.00', notification.message)
        self.assertIn(self.user.username, notification.message)
        self.assertIn(self.owner.username, notification.message)

    def test_family_cashflow_horizon_uses_recipient_date(self) -> None:
        self.owner.username = 'aaa-owner'
        self.owner.timezone_name = 'America/Los_Angeles'
        self.owner.save(update_fields=['username', 'timezone_name'])
        self.user.username = 'zzz-recipient'
        self.user.timezone_name = 'Europe/Moscow'
        self.user.save(update_fields=['username', 'timezone_name'])
        self.make_account(
            self.user,
            name='Свой пустой счёт',
            balance='0.00',
        )
        self.make_loan(
            self.owner,
            due_date=date(2026, 11, 4),
            amount='5000.00',
            currency='RUB',
        )
        preference = self.preference(self.user)
        preference.include_family_critical = True
        preference.save(update_fields=['include_family_critical'])

        self.evaluate(
            self.user,
            now=datetime(2026, 10, 20, 21, 30, tzinfo=UTC),
        )

        notifications = self.notifications(
            self.user,
            kind=Notification.Kind.CASHFLOW_GAP,
        )
        self.assertEqual(len(notifications), 1)
        self.assertIn('04.11.2026', notifications[0].message)
        self.assertIn('5000.00 RUB', notifications[0].message)

    def test_family_notifications_do_not_leak_without_group(self) -> None:
        stranger = UserFactory.create()
        self.make_loan(
            stranger,
            due_date=TODAY - timedelta(days=1),
            currency='RUB',
        )
        preference = self.preference(self.user)
        preference.include_family_critical = True
        preference.save(update_fields=['include_family_critical'])

        self.evaluate(self.user)

        self.assertEqual(self.notifications(self.user), [])

    def test_family_credit_card_action_uses_account_list(self) -> None:
        self.make_credit_card(self.owner)
        preference = self.preference(self.user)
        preference.include_family_critical = True
        preference.save(update_fields=['include_family_critical'])

        self.evaluate(
            self.user,
            now=datetime(2026, 11, 1, 12, 0, tzinfo=UTC),
        )

        notifications = self.notifications(
            self.user,
            kind=Notification.Kind.CREDIT_CARD_GRACE,
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertEqual(
            notification.action_url,
            reverse('finance_account:list'),
        )
        self.assertNotIn('?', notification.action_url)
        self.assertNotIn('amount=', notification.action_url)
        self.assertEqual(notification.payload.get('owner_id'), self.owner.pk)

    def test_former_family_member_cannot_see_family_notifications(self) -> None:
        self.make_loan(
            self.owner,
            due_date=TODAY - timedelta(days=1),
            currency='RUB',
        )
        preference = self.preference(self.user)
        preference.include_family_critical = True
        preference.save(update_fields=['include_family_critical'])
        self.evaluate(self.user)
        service = self.container.notifications.notification_service()
        personal = service.upsert_notification(
            self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='personal:low',
            title='Личное',
            message='Личное уведомление',
            action_url='/notifications/',
        )
        family_snoozed = service.upsert_notification(
            self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='family:snoozed',
            title='Отложенное',
            message='Семейное отложенное',
            action_url='/notifications/',
            payload={
                'is_family': True,
                'owner_id': self.owner.pk,
                'family_member_ids': [self.owner.pk],
            },
        )
        service.snooze(self.user, family_snoozed.pk, days=1)
        family_history = service.upsert_notification(
            self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='family:history',
            title='История',
            message='Семейная история',
            action_url='/notifications/',
            payload={
                'is_family': True,
                'owner_id': self.owner.pk,
                'family_member_ids': [self.owner.pk],
            },
        )
        service.dismiss(self.user, family_history.pk)
        family_read = service.upsert_notification(
            self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='family:read',
            title='Прочитанное',
            message='Семейное прочитанное',
            action_url='/notifications/',
            payload={
                'is_family': True,
                'owner_id': self.owner.pk,
                'family_member_ids': [self.owner.pk],
            },
        )
        service.mark_read(self.user, family_read.pk)

        self.assertGreaterEqual(service.unread_count(self.user), 1)
        FamilyGroupMembership.objects.filter(
            group=self.group,
            user=self.user,
        ).delete()

        active = service.list_for_user(self.user, filter_name='actual')
        self.assertEqual(list(active), [personal])
        self.assertEqual(
            service.list_for_user(self.user, filter_name='snoozed').count(),
            0,
        )
        self.assertEqual(
            service.list_for_user(self.user, filter_name='archive').count(),
            0,
        )
        self.assertEqual(
            service.list_for_user(self.user, filter_name='read').count(),
            0,
        )
        self.assertEqual(service.unread_count(self.user), 1)


class SnoozeReactivationAndTaskTest(ObligationRulesTestCase):
    def _low_balance_notification(self) -> Notification:
        account = self.make_account(
            self.user,
            balance='500.00',
        )
        Account.objects.filter(pk=account.pk).update(
            low_balance_threshold=Decimal('1000.00'),
        )
        return cast(
            'Notification',
            _notification_service().upsert_notification(
                user=self.user,
                kind=Notification.Kind.LOW_BALANCE,
                severity=Notification.Severity.WARNING,
                dedup_key=f'low_balance:{account.pk}',
                title='Низкий остаток',
                message='Текст',
                action_url='/finance_account/',
                action_label='Открыть',
            ),
        )

    def test_expired_snooze_returns_to_active(self) -> None:
        notification = self._low_balance_notification()
        _notification_service().snooze(self.user, notification.pk, days=1)
        Notification.objects.filter(pk=notification.pk).update(
            snoozed_until=NOW - timedelta(minutes=1),
        )

        self.evaluate(now=NOW)

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.ACTIVE)
        self.assertIsNone(notification.snoozed_until)

    def test_future_snooze_stays_snoozed(self) -> None:
        notification = self._low_balance_notification()
        _notification_service().snooze(self.user, notification.pk, days=1)
        Notification.objects.filter(pk=notification.pk).update(
            snoozed_until=NOW + timedelta(hours=1),
        )

        self.evaluate(now=NOW)

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.SNOOZED)

    def test_task_evaluates_users(self) -> None:
        today = timezone.now().date()
        self.make_loan(
            self.user,
            due_date=today - timedelta(days=1),
        )

        result = evaluate_obligation_rules()

        self.assertGreaterEqual(result['users'], 1)
        self.assertEqual(result['failed'], 0)
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.LOAN_PAYMENT,
                status=Notification.Status.ACTIVE,
            ).exists(),
        )

    def test_periodic_task_is_seeded(self) -> None:
        task = PeriodicTask.objects.get(
            name='notifications.evaluate_obligation_rules',
        )

        self.assertEqual(task.task, 'notifications.evaluate_obligation_rules')
        self.assertTrue(task.enabled)
        self.assertEqual(task.interval.every, 1)
        self.assertEqual(task.interval.period, 'hours')

    def test_one_failing_user_does_not_break_batch(self) -> None:
        failing = UserFactory.create()
        healthy = self.user
        self.make_loan(
            healthy,
            due_date=TODAY - timedelta(days=1),
        )

        class FailingRule:
            kind = Notification.Kind.LOW_BALANCE
            preference_flag = 'notify_low_balance'
            aggregates_owners = False
            family_enabled = False

            def __init__(self, user: 'User') -> None:
                self.user = user

            def evaluate(
                self,
                owners: list['User'],
                preference: NotificationPreference,
                today: date,
                *,
                now: datetime | None = None,
                is_family: bool = False,
            ) -> list[Any]:
                del preference, today, now, is_family
                if any(owner.pk == self.user.pk for owner in owners):
                    raise RuntimeError('boom')
                return []

        rules: list[Any] = [*self.service.rules, FailingRule(failing)]
        service = NotificationEvaluationService(
            notification_service=(
                self.container.notifications.notification_service()
            ),
            rules=rules,
        )
        result = service.evaluate_all(now=NOW, batch_size=1)

        self.assertGreaterEqual(result['failed'], 1)
        self.assertGreaterEqual(result['users'], 1)
        self.assertTrue(
            Notification.objects.filter(
                user=healthy,
                kind=Notification.Kind.LOAN_PAYMENT,
            ).exists(),
        )

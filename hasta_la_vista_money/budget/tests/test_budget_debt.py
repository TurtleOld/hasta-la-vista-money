"""Tests for debt plans and the month debt section."""

import threading
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, ClassVar, cast
from unittest import mock

from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import (
    IntegrityError,
    close_old_connections,
    connection,
    connections,
    transaction,
)
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget, DebtPlan
from hasta_la_vista_money.budget.services.budget import MonthBudgetDict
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
from hasta_la_vista_money.receipts.models import Receipt, Seller
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User


def _moment(month: date, day: int = 10) -> datetime:
    return datetime(
        month.year,
        month.month,
        day,
        12,
        0,
        tzinfo=timezone.get_current_timezone(),
    )


class DebtPlanModelTest(TestCase):
    user: ClassVar[User]
    other: ClassVar[User]
    account: ClassVar[Account]
    card: ClassVar[Account]
    loan: ClassVar[Loan]
    period: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='debt-model-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.other = User.objects.create_user(
            username='debt-model-other',
            password='pass',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )
        cls.loan = Loan.objects.create(
            user=cls.user,
            account=cls.account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('100000.00'),
            annual_interest_rate=Decimal('12.00'),
            period_loan=12,
        )
        cls.card = Account.objects.create(
            user=cls.user,
            name_account='Credit card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        cls.period = date(2026, 2, 1)

    def test_period_is_normalized_in_clean_and_save(self) -> None:
        plan = DebtPlan(
            user=self.user,
            loan=self.loan,
            period=date(2026, 2, 17),
            amount_plan=Decimal('1000.00'),
            currency='RUB',
        )
        plan.clean()
        self.assertEqual(plan.period, self.period)
        plan.period = date(2026, 2, 17)
        plan.save()
        plan.refresh_from_db()
        self.assertEqual(plan.period, self.period)

    def test_xor_constraint_requires_exactly_one_target(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            DebtPlan.objects.create(
                user=self.user,
                loan=self.loan,
                account=self.card,
                period=self.period,
                amount_plan=Decimal('100.00'),
                currency='RUB',
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            DebtPlan.objects.create(
                user=self.user,
                period=self.period,
                amount_plan=Decimal('100.00'),
                currency='RUB',
            )

    def test_unique_constraints_per_loan_and_account(self) -> None:
        DebtPlan.objects.create(
            user=self.user,
            loan=self.loan,
            period=self.period,
            amount_plan=Decimal('100.00'),
            currency='RUB',
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            DebtPlan.objects.create(
                user=self.user,
                loan=self.loan,
                period=self.period,
                amount_plan=Decimal('200.00'),
                currency='RUB',
            )
        DebtPlan.objects.create(
            user=self.user,
            account=self.card,
            period=self.period,
            amount_plan=Decimal('100.00'),
            currency='RUB',
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            DebtPlan.objects.create(
                user=self.user,
                account=self.card,
                period=self.period,
                amount_plan=Decimal('200.00'),
                currency='RUB',
            )

    def test_clean_validates_loan_owner_and_currency(self) -> None:
        foreign_loan = Loan.objects.create(
            user=self.other,
            account=Account.objects.create(
                user=self.other,
                name_account='Other',
                currency='RUB',
            ),
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('50000.00'),
            annual_interest_rate=Decimal('10.00'),
            period_loan=12,
        )
        wrong_owner = DebtPlan(
            user=self.user,
            loan=foreign_loan,
            period=self.period,
            amount_plan=Decimal('100.00'),
            currency='RUB',
        )
        with self.assertRaises(ValidationError):
            wrong_owner.full_clean()

        usd_account = Account.objects.create(
            user=self.user,
            name_account='USD main',
            currency='USD',
        )
        usd_loan = Loan.objects.create(
            user=self.user,
            account=usd_account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('50000.00'),
            annual_interest_rate=Decimal('10.00'),
            period_loan=12,
        )
        wrong_currency = DebtPlan(
            user=self.user,
            loan=usd_loan,
            period=self.period,
            amount_plan=Decimal('100.00'),
            currency='RUB',
        )
        with self.assertRaises(ValidationError):
            wrong_currency.full_clean()

    def test_clean_validates_credit_account_type_and_currency(self) -> None:
        debit = Account.objects.create(
            user=self.user,
            name_account='Debit',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
            currency='RUB',
        )
        wrong_type = DebtPlan(
            user=self.user,
            account=debit,
            period=self.period,
            amount_plan=Decimal('100.00'),
            currency='RUB',
        )
        with self.assertRaises(ValidationError):
            wrong_type.full_clean()

        wrong_currency = DebtPlan(
            user=self.user,
            account=self.card,
            period=self.period,
            amount_plan=Decimal('100.00'),
            currency='USD',
        )
        with self.assertRaises(ValidationError):
            wrong_currency.full_clean()

        wrong_owner = DebtPlan(
            user=self.other,
            account=self.card,
            period=self.period,
            amount_plan=Decimal('100.00'),
            currency='RUB',
        )
        with self.assertRaises(ValidationError):
            wrong_owner.full_clean()


class DebtPlanRepositoryTest(TestCase):
    user: ClassVar[User]
    other: ClassVar[User]
    account: ClassVar[Account]
    loan: ClassVar[Loan]
    period: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='debt-repo-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.other = User.objects.create_user(
            username='debt-repo-other',
            password='pass',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )
        cls.loan = Loan.objects.create(
            user=cls.user,
            account=cls.account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('100000.00'),
            annual_interest_rate=Decimal('12.00'),
            period_loan=12,
        )
        cls.period = date(2026, 2, 1)

    def setUp(self) -> None:
        self.container = ApplicationContainer()
        self.repository = self.container.budget.debt_plan_repository()

    def test_upsert_creates_and_updates_plan(self) -> None:
        created = self.repository.upsert(
            user=self.user,
            loan=self.loan,
            period=date(2026, 2, 15),
            currency='RUB',
            amount_plan=Decimal('1500.00'),
        )
        self.assertEqual(created.period, self.period)
        self.assertEqual(created.amount_plan, Decimal('1500.00'))

        updated = self.repository.upsert(
            user=self.user,
            loan=self.loan,
            period=self.period,
            currency='RUB',
            amount_plan=Decimal('0.00'),
        )
        self.assertEqual(updated.pk, created.pk)
        self.assertEqual(updated.amount_plan, Decimal('0.00'))
        self.assertEqual(DebtPlan.objects.count(), 1)

    def test_get_for_period_filters_users_period_and_currency(self) -> None:
        other_account = Account.objects.create(
            user=self.other,
            name_account='Other',
            currency='RUB',
        )
        other_loan = Loan.objects.create(
            user=self.other,
            account=other_account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('100000.00'),
            annual_interest_rate=Decimal('12.00'),
            period_loan=12,
        )
        self.repository.upsert(
            user=self.user,
            loan=self.loan,
            period=self.period,
            currency='RUB',
            amount_plan=Decimal('1500.00'),
        )
        self.repository.upsert(
            user=self.user,
            loan=self.loan,
            period=date(2026, 3, 1),
            currency='RUB',
            amount_plan=Decimal('1600.00'),
        )
        usd_account = Account.objects.create(
            user=self.user,
            name_account='USD account',
            currency='USD',
        )
        usd_loan = Loan.objects.create(
            user=self.user,
            account=usd_account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('1000.00'),
            annual_interest_rate=Decimal('12.00'),
            period_loan=12,
        )
        self.repository.upsert(
            user=self.user,
            loan=usd_loan,
            period=self.period,
            currency='USD',
            amount_plan=Decimal('10.00'),
        )
        self.repository.upsert(
            user=self.other,
            loan=other_loan,
            period=self.period,
            currency='RUB',
            amount_plan=Decimal('700.00'),
        )

        plans = self.repository.get_for_period(
            [self.user],
            self.period,
            'RUB',
        )

        self.assertEqual(
            [plan.amount_plan for plan in plans],
            [Decimal('1500.00')],
        )

    def test_delete_removes_target_plan_only(self) -> None:
        self.repository.upsert(
            user=self.user,
            loan=self.loan,
            period=self.period,
            currency='RUB',
            amount_plan=Decimal('1500.00'),
        )

        deleted = self.repository.delete(
            loan=self.loan,
            period=date(2026, 2, 20),
            currency='RUB',
        )

        self.assertEqual(deleted, 1)
        self.assertFalse(DebtPlan.objects.exists())


class DebtPlanRepositoryConcurrencyTest(TransactionTestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            username='debt-race-user',
            password='pass',  # nosec B106: test-only password
        )
        self.account = Account.objects.create(
            user=self.user,
            name_account='Race main',
            currency='RUB',
        )
        self.loan = Loan.objects.create(
            user=self.user,
            account=self.account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('100000.00'),
            annual_interest_rate=Decimal('12.00'),
            period_loan=12,
        )
        self.period = date(2026, 2, 1)
        self.container = ApplicationContainer()
        self.repository = self.container.budget.debt_plan_repository()

    def test_concurrent_upsert_creates_single_plan_without_error(self) -> None:
        barrier = threading.Barrier(2, timeout=10)
        original_full_clean = DebtPlan.full_clean
        errors: list[BaseException] = []
        results: list[tuple[int, Decimal]] = []

        def synchronized_full_clean(
            plan: DebtPlan,
            *args: Any,
            **kwargs: Any,
        ) -> None:
            original_full_clean(plan, *args, **kwargs)
            barrier.wait()

        def worker(amount: str) -> None:
            close_old_connections()
            try:
                user = User.objects.get(pk=self.user.pk)
                loan = Loan.objects.get(pk=self.loan.pk)
                plan = self.repository.upsert(
                    user=user,
                    loan=loan,
                    period=self.period,
                    currency='RUB',
                    amount_plan=Decimal(amount),
                )
                results.append((plan.pk, plan.amount_plan))
            except BaseException as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        with mock.patch.object(
            DebtPlan,
            'full_clean',
            synchronized_full_clean,
        ):
            threads = [
                threading.Thread(target=worker, args=(amount,))
                for amount in ('111.00', '222.00')
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=20)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(len({pk for pk, _ in results}), 1)
        self.assertEqual(DebtPlan.objects.count(), 1)
        plan = DebtPlan.objects.get(
            loan=self.loan,
            period=self.period,
            currency='RUB',
        )
        self.assertIn(plan.amount_plan, {Decimal('111.00'), Decimal('222.00')})


class MonthDebtServiceTest(TestCase):
    user: ClassVar[User]
    account: ClassVar[Account]
    loan: ClassVar[Loan]
    income: ClassVar[Category]
    expense: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='month-debt-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )
        cls.loan = Loan.objects.create(
            user=cls.user,
            account=cls.account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('100000.00'),
            annual_interest_rate=Decimal('12.00'),
            period_loan=12,
        )
        cls.month = date(2026, 2, 1)
        cls.income = Category.objects.create(
            user=cls.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        cls.expense = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )

    def setUp(self) -> None:
        self.container = ApplicationContainer()
        self.service = self.container.budget.budget_service()

    def _schedule(self, loan: Loan, month: date, amount: str) -> None:
        PaymentSchedule.objects.create(
            user=loan.user,
            loan=loan,
            date=_moment(month),
            balance=Decimal('0.00'),
            monthly_payment=Decimal(amount),
            interest=Decimal('0.00'),
            principal_payment=Decimal(amount),
        )

    def _payment(self, loan: Loan, month: date, amount: str) -> None:
        PaymentMakeLoan.objects.create(
            user=loan.user,
            account=loan.account,
            loan=loan,
            date=_moment(month),
            amount=Decimal(amount),
        )

    def _month_budget(
        self,
        *,
        currency: str = 'RUB',
        users: list[User] | None = None,
        group: Group | None = None,
    ) -> MonthBudgetDict:
        return cast(
            'MonthBudgetDict',
            self.service.get_month_budget(
                user=self.user,
                month=self.month,
                currency=currency,
                users=users,
                group=group,
                family_scope=group is not None,
            ),
        )

    def test_no_debts_hides_debt_totals(self) -> None:
        data = self._month_budget()

        self.assertEqual(data['debts'], [])
        self.assertFalse(data['has_debts'])
        self.assertEqual(data['debt_plan'], Decimal('0.00'))
        self.assertEqual(data['debt_fact'], Decimal('0.00'))

    def test_loan_auto_plan_from_schedule_and_fact_from_payments(self) -> None:
        other_month = date(2026, 3, 1)
        self._schedule(self.loan, self.month, '1000.00')
        self._schedule(self.loan, other_month, '2000.00')
        self._payment(self.loan, self.month, '400.00')
        self._payment(self.loan, other_month, '900.00')
        Budget.objects.create(
            user=self.user,
            category=self.income,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('5000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.expense,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('2000.00'),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.expense,
            type=TransactionType.EXPENSE,
            amount=Decimal('300.00'),
            date=_moment(self.month),
        )

        data = self._month_budget()

        self.assertTrue(data['has_debts'])
        self.assertEqual(len(data['debts']), 1)
        row = data['debts'][0]
        self.assertEqual(row['target_type'], 'loan')
        self.assertEqual(row['target_id'], self.loan.pk)
        self.assertEqual(row['suggested_amount'], Decimal('1000.00'))
        self.assertEqual(row['plan'], Decimal('1000.00'))
        self.assertEqual(row['fact'], Decimal('400.00'))
        self.assertIsNone(row['total_debt'])
        self.assertFalse(row['has_manual_plan'])
        self.assertEqual(data['debt_plan'], Decimal('1000.00'))
        self.assertEqual(data['debt_fact'], Decimal('400.00'))
        self.assertEqual(data['free_balance_plan'], Decimal('2000.00'))
        self.assertEqual(data['free_balance_fact'], Decimal('-700.00'))

    def test_manual_plan_overrides_schedule_and_keeps_explicit_zero(
        self,
    ) -> None:
        self._schedule(self.loan, self.month, '1000.00')
        DebtPlan.objects.create(
            user=self.user,
            loan=self.loan,
            period=self.month,
            amount_plan=Decimal('1500.00'),
            currency='RUB',
        )

        data = self._month_budget()
        row = data['debts'][0]
        self.assertEqual(row['suggested_amount'], Decimal('1000.00'))
        self.assertEqual(row['plan'], Decimal('1500.00'))
        self.assertTrue(row['has_manual_plan'])
        self.assertEqual(data['debt_plan'], Decimal('1500.00'))

        plan = DebtPlan.objects.get(loan=self.loan, period=self.month)
        plan.amount_plan = Decimal('0.00')
        plan.save()

        data = self._month_budget()
        row = data['debts'][0]
        self.assertEqual(row['plan'], Decimal('0.00'))
        self.assertTrue(row['has_manual_plan'])
        self.assertEqual(data['debt_plan'], Decimal('0.00'))

    def test_loan_is_shown_for_saved_plan_or_payment_without_schedule(
        self,
    ) -> None:
        PaymentMakeLoan.objects.create(
            user=self.user,
            account=self.account,
            loan=self.loan,
            date=_moment(self.month),
            amount=Decimal('300.00'),
        )

        data = self._month_budget()
        row = data['debts'][0]
        self.assertEqual(row['suggested_amount'], Decimal('0.00'))
        self.assertEqual(row['plan'], Decimal('0.00'))
        self.assertEqual(row['fact'], Decimal('300.00'))

        PaymentMakeLoan.objects.all().delete()
        DebtPlan.objects.create(
            user=self.user,
            loan=self.loan,
            period=self.month,
            amount_plan=Decimal('500.00'),
            currency='RUB',
        )

        data = self._month_budget()
        row = data['debts'][0]
        self.assertEqual(row['plan'], Decimal('500.00'))
        self.assertTrue(row['has_manual_plan'])

    def test_loans_of_other_currency_are_ignored(self) -> None:
        usd_account = Account.objects.create(
            user=self.user,
            name_account='USD',
            currency='USD',
        )
        usd_loan = Loan.objects.create(
            user=self.user,
            account=usd_account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('1000.00'),
            annual_interest_rate=Decimal('12.00'),
            period_loan=12,
        )
        self._schedule(usd_loan, self.month, '100.00')

        self.assertEqual(self._month_budget()['debts'], [])

    def test_credit_card_grace_plan_total_debt_and_transfer_fact(self) -> None:
        card = Account.objects.create(
            user=self.user,
            name_account='Credit card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('90000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.expense,
            type=TransactionType.EXPENSE,
            amount=Decimal('3000.00'),
            date=_moment(date(2026, 1, 10)),
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.expense,
            type=TransactionType.EXPENSE,
            amount=Decimal('5000.00'),
            date=_moment(date(2026, 2, 10)),
        )
        selected_month = date(2026, 5, 1)
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=card,
            amount=Decimal('2000.00'),
            exchange_date=_moment(selected_month, 15),
        )
        self.month = selected_month

        data = self._month_budget()

        self.assertEqual(len(data['debts']), 1)
        row = data['debts'][0]
        self.assertEqual(row['target_type'], 'credit_card')
        self.assertEqual(row['target_id'], card.pk)
        self.assertEqual(row['name'], 'Credit card')
        self.assertEqual(row['suggested_amount'], Decimal('5000.00'))
        self.assertEqual(row['total_debt'], Decimal('10000.00'))
        self.assertEqual(row['plan'], Decimal('5000.00'))
        self.assertEqual(row['fact'], Decimal('2000.00'))
        self.assertEqual(data['debt_plan'], Decimal('5000.00'))
        self.assertEqual(data['debt_fact'], Decimal('2000.00'))
        self.assertFalse(row['has_manual_plan'])

    def test_credit_card_repayment_before_purchase_does_not_cover_future(
        self,
    ) -> None:
        card = Account.objects.create(
            user=self.user,
            name_account='Credit card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('100000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.income,
            type=TransactionType.INCOME,
            amount=Decimal('1000.00'),
            date=_moment(self.month),
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=card,
            amount=Decimal('100.00'),
            exchange_date=_moment(self.month, day=1),
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.expense,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=_moment(self.month, day=2),
        )

        data = self._month_budget()

        self.assertEqual(data['expense_fact'], Decimal('100.00'))
        self.assertEqual(data['debt_fact'], Decimal('100.00'))
        self.assertEqual(data['free_balance_fact'], Decimal('800.00'))

    def test_credit_card_repayment_covers_opening_debt_first_by_fifo(
        self,
    ) -> None:
        card = Account.objects.create(
            user=self.user,
            name_account='Credit card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('99900.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        self.month = date(2026, 3, 1)
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.expense,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=_moment(date(2026, 1, 15)),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.income,
            type=TransactionType.INCOME,
            amount=Decimal('1000.00'),
            date=_moment(self.month),
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.expense,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=_moment(self.month, day=2),
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=card,
            amount=Decimal('100.00'),
            exchange_date=_moment(self.month, day=3),
        )

        data = self._month_budget()

        self.assertEqual(data['expense_fact'], Decimal('100.00'))
        self.assertEqual(data['debt_fact'], Decimal('100.00'))
        self.assertEqual(data['free_balance_fact'], Decimal('800.00'))

    def test_credit_card_purchase_and_repayment_same_month_counted_once(
        self,
    ) -> None:
        card = Account.objects.create(
            user=self.user,
            name_account='Credit card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('100000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.income,
            type=TransactionType.INCOME,
            amount=Decimal('1000.00'),
            date=_moment(self.month),
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.expense,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=_moment(self.month),
        )
        transfer = TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=card,
            amount=Decimal('100.00'),
            exchange_date=_moment(self.month),
        )

        data = self._month_budget()
        self.assertEqual(data['expense_fact'], Decimal('100.00'))
        self.assertEqual(data['debt_fact'], Decimal('100.00'))
        self.assertEqual(data['free_balance_fact'], Decimal('900.00'))

        transfer.amount = Decimal('150.00')
        transfer.save(update_fields=['amount'])
        data = self._month_budget()
        self.assertEqual(data['free_balance_fact'], Decimal('850.00'))

    def test_credit_card_shown_by_debt_or_plan_even_without_obligation(
        self,
    ) -> None:
        card = Account.objects.create(
            user=self.user,
            name_account='Debt card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('95000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )

        data = self._month_budget()
        self.assertEqual(len(data['debts']), 1)
        row = data['debts'][0]
        self.assertEqual(row['target_id'], card.pk)
        self.assertEqual(row['suggested_amount'], Decimal('0.00'))
        self.assertEqual(row['total_debt'], Decimal('5000.00'))
        self.assertEqual(row['plan'], Decimal('0.00'))

        card.balance = Decimal('100000.00')
        card.save(update_fields=['balance'])
        self.assertEqual(self._month_budget()['debts'], [])
        DebtPlan.objects.create(
            user=self.user,
            account=card,
            period=self.month,
            amount_plan=Decimal('700.00'),
            currency='RUB',
        )

        data = self._month_budget()
        self.assertEqual(len(data['debts']), 1)
        self.assertEqual(data['debts'][0]['plan'], Decimal('700.00'))
        self.assertTrue(data['debts'][0]['has_manual_plan'])

    def test_receipt_purchase_consumes_repayment_before_budget_purchase(
        self,
    ) -> None:
        card = Account.objects.create(
            user=self.user,
            name_account='Receipt card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('99900.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        seller = Seller.objects.create(user=self.user, name_seller='Shop')
        Receipt.objects.create(
            user=self.user,
            account=card,
            seller=seller,
            receipt_date=_moment(self.month, day=1),
            operation_type=1,
            total_sum=Decimal('100.00'),
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.expense,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=_moment(self.month, day=2),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.income,
            type=TransactionType.INCOME,
            amount=Decimal('1000.00'),
            date=_moment(self.month, day=1),
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=card,
            amount=Decimal('100.00'),
            exchange_date=_moment(self.month, day=3),
        )

        data = self._month_budget()

        self.assertEqual(data['expense_fact'], Decimal('100.00'))
        self.assertEqual(data['debt_fact'], Decimal('100.00'))
        self.assertEqual(data['free_balance_fact'], Decimal('800.00'))

    def test_receipt_return_reduces_fifo_queue_before_repayment(
        self,
    ) -> None:
        card = Account.objects.create(
            user=self.user,
            name_account='Return card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('100000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        seller = Seller.objects.create(user=self.user, name_seller='Shop')
        Receipt.objects.create(
            user=self.user,
            account=card,
            seller=seller,
            receipt_date=_moment(self.month, day=1),
            operation_type=constants.RECEIPT_OPERATION_PURCHASE,
            total_sum=Decimal('100.00'),
        )
        Receipt.objects.create(
            user=self.user,
            account=card,
            seller=seller,
            receipt_date=_moment(self.month, day=2),
            operation_type=constants.RECEIPT_OPERATION_RETURN,
            total_sum=Decimal('100.00'),
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.expense,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=_moment(self.month, day=3),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.income,
            type=TransactionType.INCOME,
            amount=Decimal('1000.00'),
            date=_moment(self.month, day=1),
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=card,
            amount=Decimal('100.00'),
            exchange_date=_moment(self.month, day=4),
        )

        data = self._month_budget()

        self.assertEqual(data['expense_fact'], Decimal('100.00'))
        self.assertEqual(data['debt_fact'], Decimal('100.00'))
        self.assertEqual(data['free_balance_fact'], Decimal('900.00'))

    def test_fifo_uses_card_owner_local_month_bounds(self) -> None:
        self.user.timezone_name = 'America/Los_Angeles'
        self.user.save(update_fields=['timezone_name'])
        card = Account.objects.create(
            user=self.user,
            name_account='Timezone card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('100000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        self.month = date(2026, 10, 1)
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.expense,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=datetime(2026, 10, 1, 2, 0, tzinfo=UTC),
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.expense,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=datetime(2026, 10, 15, 12, 0, tzinfo=UTC),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.income,
            type=TransactionType.INCOME,
            amount=Decimal('1000.00'),
            date=datetime(2026, 10, 15, 12, 0, tzinfo=UTC),
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=card,
            amount=Decimal('200.00'),
            exchange_date=datetime(2026, 10, 16, 12, 0, tzinfo=UTC),
        )

        data = self._month_budget()

        self.assertEqual(data['expense_fact'], Decimal('100.00'))
        self.assertEqual(data['debt_fact'], Decimal('200.00'))
        self.assertEqual(data['free_balance_fact'], Decimal('800.00'))

    def test_card_opening_debt_handles_minimum_month_boundary(self) -> None:
        self.user.timezone_name = 'Europe/Moscow'
        self.user.save(update_fields=['timezone_name'])
        card = Account.objects.create(
            user=self.user,
            name_account='Minimum month card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('99900.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        self.month = date(1, 1, 1)
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=card,
            amount=Decimal('100.00'),
            exchange_date=datetime(1, 1, 10, 12, 0, tzinfo=UTC),
        )

        data = self._month_budget()

        self.assertEqual(len(data['debts']), 1)
        self.assertEqual(data['debt_fact'], Decimal('100.00'))

    def test_debt_fact_and_fifo_share_card_owner_month_bounds(self) -> None:
        self.user.timezone_name = 'Europe/Moscow'
        self.user.save(update_fields=['timezone_name'])
        member = User.objects.create_user(
            username='debt-tz-member',
            password='pass',  # nosec B106: test-only password
            timezone_name='America/Los_Angeles',
        )
        group = Group.objects.create(name='Debt timezone family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        member_account = Account.objects.create(
            user=member,
            name_account='Member main',
            currency='RUB',
        )
        card = Account.objects.create(
            user=member,
            name_account='Member card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('99900.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        self.month = date(2026, 11, 1)
        TransferMoneyLog.objects.create(
            user=member,
            from_account=member_account,
            to_account=card,
            amount=Decimal('100.00'),
            exchange_date=datetime(2026, 11, 1, 2, 0, tzinfo=UTC),
        )

        data = self._month_budget(users=[self.user, member], group=group)

        self.assertEqual(len(data['debts']), 1)
        self.assertEqual(data['debts'][0]['fact'], Decimal('0.00'))
        self.assertEqual(data['debt_fact'], Decimal('0.00'))
        self.assertEqual(data['free_balance_fact'], Decimal('0.00'))

    def test_credit_card_query_count_does_not_grow_with_repayment_cards(
        self,
    ) -> None:
        def make_card(name: str) -> Account:
            card = Account.objects.create(
                user=self.user,
                name_account=name,
                type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
                currency='RUB',
                limit_credit=Decimal('100000.00'),
                balance=Decimal('100000.00'),
                bank=Bank.objects.get(code='SBERBANK'),
            )
            Transaction.objects.create(
                user=self.user,
                account=card,
                category=self.expense,
                type=TransactionType.EXPENSE,
                amount=Decimal('100.00'),
                date=_moment(self.month, day=5),
            )
            TransferMoneyLog.objects.create(
                user=self.user,
                from_account=self.account,
                to_account=card,
                amount=Decimal('100.00'),
                exchange_date=_moment(self.month, day=15),
            )
            return card

        make_card('Card 1')
        with CaptureQueriesContext(connection) as single_queries:
            self._month_budget()

        for index in (2, 3):
            make_card(f'Card {index}')

        with self.assertNumQueries(len(single_queries.captured_queries)):
            self._month_budget()

    def test_family_scope_lists_member_debts(self) -> None:
        member = User.objects.create_user(
            username='debt-family-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Debt family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        member_account = Account.objects.create(
            user=member,
            name_account='Member main',
            currency='RUB',
        )
        member_loan = Loan.objects.create(
            user=member,
            account=member_account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('50000.00'),
            annual_interest_rate=Decimal('10.00'),
            period_loan=12,
        )
        self._schedule(member_loan, self.month, '800.00')

        data = self._month_budget(
            users=[self.user, member],
            group=group,
        )

        self.assertEqual(len(data['debts']), 1)
        row = data['debts'][0]
        self.assertEqual(row['target_id'], member_loan.pk)
        self.assertEqual(row['owner_username'], member.username)
        self.assertFalse(row['is_own'])


class SaveDebtPlanAPITest(TestCase):
    user: ClassVar[User]
    member: ClassVar[User]
    foreign: ClassVar[User]
    group: ClassVar[Group]
    account: ClassVar[Account]
    loan: ClassVar[Loan]
    month: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='debt-api-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.member = User.objects.create_user(
            username='debt-api-member',
            password='pass',  # nosec B106: test-only password
        )
        cls.foreign = User.objects.create_user(
            username='debt-api-foreign',
            password='pass',  # nosec B106: test-only password
        )
        cls.group = Group.objects.create(name='Debt API family')
        FamilyGroupMembership.objects.create(
            group=cls.group,
            user=cls.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=cls.group,
            user=cls.member,
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )
        cls.loan = Loan.objects.create(
            user=cls.user,
            account=cls.account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('100000.00'),
            annual_interest_rate=Decimal('12.00'),
            period_loan=12,
        )
        cls.month = date(2026, 2, 1)
        PaymentSchedule.objects.create(
            user=cls.user,
            loan=cls.loan,
            date=_moment(cls.month),
            balance=Decimal('0.00'),
            monthly_payment=Decimal('1000.00'),
            interest=Decimal('0.00'),
            principal_payment=Decimal('1000.00'),
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def _post(
        self,
        *,
        target_type: str = 'loan',
        target_id: int | str | None = None,
        amount_plan: object = '1500',
        month: str = '2026-02',
        scope: str = 'my',
        **extra: object,
    ) -> Any:
        payload: dict[str, object] = {
            'month': month,
            'target_type': target_type,
            'target_id': str(self.loan.pk if target_id is None else target_id),
            'amount_plan': amount_plan,
            'scope': scope,
            'currency': 'RUB',
        }
        payload.update(extra)
        return self.client.post(
            reverse('budget:save_debt_plan'),
            payload,
        )

    def test_url_resolves(self) -> None:
        self.assertEqual(
            resolve('/budget/save-debt-plan/').view_name,
            'budget:save_debt_plan',
        )
        self.assertEqual(
            reverse('budget:save_debt_plan'),
            '/budget/save-debt-plan/',
        )

    def test_save_manual_plan_returns_json(self) -> None:
        response = self._post()

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        plan = DebtPlan.objects.get(
            user=self.user,
            loan=self.loan,
            period=self.month,
            currency='RUB',
        )
        self.assertEqual(plan.amount_plan, Decimal('1500.00'))

    def test_zero_is_saved_but_empty_clears_override(self) -> None:
        self.assertEqual(self._post(amount_plan='0').status_code, 200)
        plan = DebtPlan.objects.get(loan=self.loan)
        self.assertEqual(plan.amount_plan, Decimal('0.00'))

        self.assertEqual(self._post(amount_plan='').status_code, 200)
        self.assertFalse(DebtPlan.objects.exists())

    def test_htmx_returns_debt_metrics_totals_and_summary_oob(self) -> None:
        response = self.client.post(
            reverse('budget:save_debt_plan'),
            {
                'month': '2026-02',
                'target_type': 'loan',
                'target_id': str(self.loan.pk),
                'amount_plan': '2000',
                'scope': 'my',
                'currency': 'RUB',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(f'id="budget-debt-metrics-loan-{self.loan.pk}"', content)
        self.assertContains(response, '2 000.00 RUB')
        self.assertRegex(
            content,
            r'<span[^>]*id="budget-debt-totals"[^>]*hx-swap-oob="true"[^>]*>',
        )
        self.assertRegex(
            content,
            r'<section[^>]*id="budget-summary"[^>]*hx-swap-oob="true"[^>]*>',
        )
        self.assertNotContains(response, '<html')

    def test_htmx_clear_returns_schedule_suggestion(self) -> None:
        self._post(amount_plan='1500')

        response = self.client.post(
            reverse('budget:save_debt_plan'),
            {
                'month': '2026-02',
                'target_type': 'loan',
                'target_id': str(self.loan.pk),
                'amount_plan': '',
                'scope': 'my',
                'currency': 'RUB',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(DebtPlan.objects.exists())
        self.assertContains(response, '1 000.00 RUB')
        self.assertContains(response, 'Авто')

    def test_family_member_edits_group_loan_owned_by_target(self) -> None:
        member_account = Account.objects.create(
            user=self.member,
            name_account='Member main',
            currency='RUB',
        )
        member_loan = Loan.objects.create(
            user=self.member,
            account=member_account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('50000.00'),
            annual_interest_rate=Decimal('10.00'),
            period_loan=12,
        )

        response = self._post(
            target_id=member_loan.pk,
            amount_plan='700',
            scope='family',
            group_id=str(self.group.pk),
        )

        self.assertEqual(response.status_code, 200)
        plan = DebtPlan.objects.get(loan=member_loan)
        self.assertEqual(plan.user_id, self.member.pk)
        self.assertEqual(plan.amount_plan, Decimal('700.00'))

    def test_foreign_targets_are_rejected(self) -> None:
        foreign_account = Account.objects.create(
            user=self.foreign,
            name_account='Foreign main',
            currency='RUB',
        )
        foreign_loan = Loan.objects.create(
            user=self.foreign,
            account=foreign_account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('50000.00'),
            annual_interest_rate=Decimal('10.00'),
            period_loan=12,
        )

        own_scope = self._post(target_id=foreign_loan.pk, scope='my')
        self.assertEqual(own_scope.status_code, 404)
        family_scope = self._post(
            target_id=foreign_loan.pk,
            scope='family',
            group_id=str(self.group.pk),
        )
        self.assertEqual(family_scope.status_code, 404)
        no_group = self._post(target_id=foreign_loan.pk, scope='family')
        self.assertIn(no_group.status_code, (403, 404))
        self.assertFalse(DebtPlan.objects.exists())

    def test_foreign_credit_card_is_rejected(self) -> None:
        foreign_card = Account.objects.create(
            user=self.foreign,
            name_account='Foreign card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )

        response = self._post(
            target_type='credit_card',
            target_id=foreign_card.pk,
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(DebtPlan.objects.exists())

    def test_credit_card_plan_is_saved(self) -> None:
        card = Account.objects.create(
            user=self.user,
            name_account='Own card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('100000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )

        response = self._post(
            target_type='credit_card',
            target_id=card.pk,
            amount_plan='400',
        )

        self.assertEqual(response.status_code, 200)
        plan = DebtPlan.objects.get(account=card)
        self.assertEqual(plan.user_id, self.user.pk)
        self.assertEqual(plan.amount_plan, Decimal('400.00'))

    def test_missing_amount_plan_is_rejected_and_keeps_existing_plan(
        self,
    ) -> None:
        self._post(amount_plan='1500')
        response = self.client.post(
            reverse('budget:save_debt_plan'),
            {
                'month': '2026-02',
                'target_type': 'loan',
                'target_id': str(self.loan.pk),
                'scope': 'my',
                'currency': 'RUB',
            },
        )

        self.assertEqual(response.status_code, 400)
        plan = DebtPlan.objects.get(loan=self.loan, period=self.month)
        self.assertEqual(plan.amount_plan, Decimal('1500.00'))

    def test_invalid_month_uses_localized_message(self) -> None:
        response = self._post(month='bad')

        self.assertEqual(response.status_code, 400)
        self.assertIn('Некорректный формат месяца', str(response.json()))

    def test_family_member_edits_other_member_credit_card_plan(self) -> None:
        member_card = Account.objects.create(
            user=self.member,
            name_account='Member credit card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('100000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )

        response = self._post(
            target_type='credit_card',
            target_id=member_card.pk,
            amount_plan='700',
            scope='family',
            group_id=str(self.group.pk),
        )

        self.assertEqual(response.status_code, 200)
        plan = DebtPlan.objects.get(account=member_card)
        self.assertEqual(plan.user_id, self.member.pk)
        self.assertEqual(plan.amount_plan, Decimal('700.00'))

    def test_clearing_manual_plan_with_schedule_returns_auto_value(
        self,
    ) -> None:
        self._post(amount_plan='1500')

        response = self.client.post(
            reverse('budget:save_debt_plan'),
            {
                'month': '2026-02',
                'target_type': 'loan',
                'target_id': str(self.loan.pk),
                'amount_plan': '',
                'scope': 'my',
                'currency': 'RUB',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(DebtPlan.objects.exists())
        content = response.content.decode()
        self.assertIn(f'id="budget-debt-row-loan-{self.loan.pk}"', content)
        self.assertRegex(
            content,
            (
                rf'(?s)id="budget-debt-input-loan-{self.loan.pk}".*?'
                r'value="1 000\.00"'
            ),
        )
        self.assertIn('Авто', content)
        self.assertNotIn(
            f'id="budget-debt-row-loan-{self.loan.pk}" hx-swap-oob="delete"',
            content,
        )

    def test_clearing_sole_manual_plan_deletes_row_and_empty_section(
        self,
    ) -> None:
        PaymentSchedule.objects.all().delete()
        card = Account.objects.create(
            user=self.user,
            name_account='Only plan card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('100000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        DebtPlan.objects.create(
            user=self.user,
            account=card,
            period=self.month,
            amount_plan=Decimal('500.00'),
            currency='RUB',
        )

        response = self.client.post(
            reverse('budget:save_debt_plan'),
            {
                'month': '2026-02',
                'target_type': 'credit_card',
                'target_id': str(card.pk),
                'amount_plan': '',
                'scope': 'my',
                'currency': 'RUB',
            },
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(DebtPlan.objects.exists())
        content = response.content.decode()
        self.assertIn(
            f'id="budget-debt-row-credit_card-{card.pk}" hx-swap-oob="delete"',
            content,
        )
        self.assertIn('id="budget-debt-section" hx-swap-oob="delete"', content)
        self.assertIn('budget-summary-no-debts', content)

    def test_invalid_requests_are_rejected(self) -> None:
        self.assertEqual(self._post(target_type='card').status_code, 400)
        self.assertEqual(self._post(target_id=0).status_code, 400)
        self.assertEqual(self._post(target_id='²').status_code, 400)
        self.assertEqual(self._post(month='bad').status_code, 400)
        self.assertEqual(self._post(amount_plan='-10').status_code, 400)
        self.assertEqual(
            self._post(currency='UNKNOWN').status_code,
            400,
        )
        self.assertEqual(
            self._post(target_type='credit_card').status_code,
            404,
        )
        self.assertFalse(DebtPlan.objects.exists())

    def test_anonymous_post_is_rejected(self) -> None:
        self.client.logout()

        response = self._post()

        self.assertIn(response.status_code, (401, 403))
        self.assertFalse(DebtPlan.objects.exists())


class MonthDebtWorkspaceTest(TestCase):
    user: ClassVar[User]
    account: ClassVar[Account]
    month: ClassVar[date]
    root: ClassVar[Category]
    flexible: ClassVar[Category]
    loan: ClassVar[Loan]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='debt-workspace-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )
        cls.month = date(2026, 2, 1)
        cls.root = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
            is_mandatory=True,
        )
        cls.flexible = Category.objects.create(
            user=cls.user,
            name='Cafe',
            type=TransactionType.EXPENSE,
        )
        cls.loan = Loan.objects.create(
            user=cls.user,
            account=cls.account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('100000.00'),
            annual_interest_rate=Decimal('12.00'),
            period_loan=12,
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def _loan_schedule(self, amount: str = '1000.00') -> None:
        PaymentSchedule.objects.create(
            user=self.user,
            loan=self.loan,
            date=_moment(self.month),
            balance=Decimal('0.00'),
            monthly_payment=Decimal(amount),
            interest=Decimal('0.00'),
            principal_payment=Decimal(amount),
        )

    def test_summary_without_debts_hides_overall_card_and_debt_section(
        self,
    ) -> None:
        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('id="budget-summary-income"', content)
        self.assertIn('id="budget-summary-expense"', content)
        self.assertIn('id="budget-summary-free"', content)
        self.assertNotIn('id="budget-summary-overall"', content)
        self.assertNotIn('id="budget-summary-debts"', content)
        self.assertNotIn('id="budget-debt-section"', content)
        self.assertNotIn('<p class="budget-label">Мой потолок</p>', content)
        self.assertIn('budget-summary-no-debts', content)
        self.assertIn('Мой потолок расходов', content)
        self.assertIn('Свободно', content)

    def test_debts_section_sits_between_mandatory_and_flexible(self) -> None:
        self._loan_schedule()
        PaymentMakeLoan.objects.create(
            user=self.user,
            account=self.account,
            loan=self.loan,
            date=_moment(self.month),
            amount=Decimal('400.00'),
        )

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('id="budget-debt-section"', content)
        self.assertIn('Обязательства и долги', content)
        self.assertIn('id="budget-summary-debts"', content)
        self.assertIn('budget-summary-with-debts', content)
        mandatory_pos = content.index('id="budget-section-mandatory"')
        debt_pos = content.index('id="budget-debt-section"')
        flexible_pos = content.index('id="budget-section-flexible"')
        self.assertLess(mandatory_pos, debt_pos)
        self.assertLess(debt_pos, flexible_pos)
        self.assertIn(
            f'id="budget-debt-row-loan-{self.loan.pk}"',
            content,
        )
        self.assertIn('График: 1 000.00 RUB', content)
        self.assertIn('Оплачено: 400.00 RUB', content)
        self.assertIn(reverse('loan:list'), content)
        self.assertIn('Авто', content)
        self.assertIn(reverse('budget:save_debt_plan'), content)
        self.assertRegex(
            content,
            r'<input[^>]*name="amount_plan"[^>]*>',
        )

    def test_credit_card_row_has_grace_total_debt_and_transfer_link(
        self,
    ) -> None:
        card = Account.objects.create(
            user=self.user,
            name_account='Credit card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('100000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        DebtPlan.objects.create(
            user=self.user,
            account=card,
            period=self.month,
            amount_plan=Decimal('700.00'),
            currency='RUB',
        )

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(f'id="budget-debt-row-credit_card-{card.pk}"', content)
        self.assertIn('Грейс: 0.00 RUB', content)
        self.assertIn('Всего долг: 0.00 RUB', content)
        self.assertIn('Переведено: 0.00 RUB', content)
        self.assertIn('Вручную', content)
        self.assertIn(
            f'{reverse("finance_account:transfer_money")}?to_account={card.pk}',
            content,
        )

    def test_family_debt_row_shows_owner_badge(self) -> None:
        member = User.objects.create_user(
            username='debt-workspace-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Workspace debt family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        member_account = Account.objects.create(
            user=member,
            name_account='Member main',
            currency='RUB',
        )
        member_loan = Loan.objects.create(
            user=member,
            account=member_account,
            date=_moment(date(2026, 1, 1)),
            loan_amount=Decimal('50000.00'),
            annual_interest_rate=Decimal('10.00'),
            period_loan=12,
        )
        PaymentSchedule.objects.create(
            user=member,
            loan=member_loan,
            date=_moment(self.month),
            balance=Decimal('0.00'),
            monthly_payment=Decimal('800.00'),
            interest=Decimal('0.00'),
            principal_payment=Decimal('800.00'),
        )

        response = self.client.get(
            reverse('budget:list'),
            {'scope': 'family', 'month': '2026-02'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        row_start = content.index(
            f'id="budget-debt-row-loan-{member_loan.pk}"',
        )
        row_end = content.index('</article>', row_start)
        row_html = content[row_start:row_end]
        self.assertIn(member.username, row_html)
        self.assertIn('budget-owner-badge', row_html)

    def test_credit_card_purchase_and_repayment_same_month_summary(
        self,
    ) -> None:
        card = Account.objects.create(
            user=self.user,
            name_account='Credit card',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            limit_credit=Decimal('100000.00'),
            balance=Decimal('100000.00'),
            bank=Bank.objects.get(code='SBERBANK'),
        )
        income_category = Category.objects.create(
            user=self.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=income_category,
            type=TransactionType.INCOME,
            amount=Decimal('1000.00'),
            date=_moment(self.month),
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=self.root,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=_moment(self.month),
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=card,
            amount=Decimal('100.00'),
            exchange_date=_moment(self.month),
        )

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        free_start = content.index('id="budget-summary-free"')
        free_end = content.index('</article>', free_start)
        free_html = content[free_start:free_end]
        self.assertIn('900.00 RUB', free_html)
        self.assertNotIn('800.00 RUB', free_html)

    def test_free_balance_plan_deficit_does_not_drive_highlight(self) -> None:
        self._loan_schedule()
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.flexible,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('2000.00'),
        )

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        free_start = content.index('id="budget-summary-free"')
        free_end = content.index('</article>', free_start)
        free_html = content[free_start:free_end]
        self.assertIn('budget-positive', free_html)
        self.assertNotIn('budget-negative', free_html)

    def test_free_balance_fact_deficit_is_highlighted(self) -> None:
        self._loan_schedule()
        income = Category.objects.create(
            user=self.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        Budget.objects.create(
            user=self.user,
            category=income,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('10000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.root,
            type=TransactionType.EXPENSE,
            amount=Decimal('2000.00'),
            date=_moment(self.month),
        )

        response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertRegex(
            content,
            r'(?s)id="budget-summary-free".*?budget-negative',
        )

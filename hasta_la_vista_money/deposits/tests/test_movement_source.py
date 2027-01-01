"""Unit tests for DepositMovementSource translating deposit events into
FinancialMovement values for finance_account's balance facade."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import ClassVar, cast

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositCapitalizationEvent,
    DepositPrincipalEvent,
    InterestPayoutDestination,
)
from hasta_la_vista_money.deposits.movement_source import DepositMovementSource
from hasta_la_vista_money.finance_account.models import (
    Account,
    Bank,
    TransferMoneyLog,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User


def _sberbank() -> Bank:
    bank, _ = Bank.objects.get_or_create(
        code='SBERBANK',
        defaults={'name': 'Сбербанк', 'is_system': True},
    )
    return bank


class DepositMovementSourceTests(TestCase):
    user: ClassVar[User]
    wallet: ClassVar[Account]
    deposit: ClassVar[Deposit]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        cls.wallet = Account.objects.create(
            user=cls.user,
            name_account='Wallet',
            currency='RUB',
            balance=Decimal('0.00'),
        )
        deposit_account = Account.objects.create_deposit(
            user=cls.user,
            name_account='Deposit',
            currency='RUB',
            balance=Decimal('0.00'),
        )
        cls.deposit = Deposit.objects.create(
            account=deposit_account,
            name='Test deposit',
            bank=_sberbank(),
        )

    def setUp(self) -> None:
        self.source = DepositMovementSource()

    def test_funding_from_account_is_a_negative_movement(self) -> None:
        DepositPrincipalEvent.objects.create(
            deposit=self.deposit,
            type=DepositPrincipalEvent.Type.FUNDING,
            amount=Decimal('500.00'),
            effective_on=date(2026, 1, 10),
            source_account=self.wallet,
        )

        movements = self.source.list_financial_movements(
            [self.wallet],
            since=date(2026, 1, 1),
        )

        self.assertEqual(len(movements), 1)
        self.assertEqual(movements[0].effective_on, date(2026, 1, 10))
        self.assertEqual(movements[0].delta, Decimal('-500.00'))

    def test_event_with_transfer_log_is_not_published_again(self) -> None:
        event = DepositPrincipalEvent.objects.create(
            deposit=self.deposit,
            type=DepositPrincipalEvent.Type.WITHDRAWAL,
            amount=Decimal('300.00'),
            effective_on=date(2026, 1, 15),
            destination_account=self.wallet,
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.deposit.account,
            to_account=self.wallet,
            amount=Decimal('300.00'),
            exchange_date=datetime(2026, 1, 15, tzinfo=UTC),
            deposit_principal_event=event,
        )

        movements = self.source.list_financial_movements(
            [self.wallet],
            since=date(2026, 1, 1),
        )

        self.assertEqual(movements, [])

    def test_event_without_transfer_log_is_published(self) -> None:
        DepositPrincipalEvent.objects.create(
            deposit=self.deposit,
            type=DepositPrincipalEvent.Type.WITHDRAWAL,
            amount=Decimal('300.00'),
            effective_on=date(2026, 1, 15),
            destination_account=self.wallet,
        )

        movements = self.source.list_financial_movements(
            [self.wallet],
            since=date(2026, 1, 1),
        )

        self.assertEqual(len(movements), 1)
        self.assertEqual(movements[0].delta, Decimal('300.00'))

    def test_external_closure_moves_the_deposit_account_out(self) -> None:
        DepositPrincipalEvent.objects.create(
            deposit=self.deposit,
            type=DepositPrincipalEvent.Type.PLANNED_CLOSURE,
            amount=Decimal('700.00'),
            effective_on=date(2026, 1, 20),
            destination=InterestPayoutDestination.EXTERNAL,
        )

        movements = self.source.list_financial_movements(
            [self.deposit.account],
            since=date(2026, 1, 1),
        )

        self.assertEqual(len(movements), 1)
        self.assertEqual(movements[0].delta, Decimal('-700.00'))

    def test_capitalization_onto_deposit_account_is_a_positive_movement(
        self,
    ) -> None:
        DepositCapitalizationEvent.objects.create(
            deposit=self.deposit,
            destination=DepositCapitalizationEvent.Destination.CAPITALIZATION,
            gross=Decimal('10.00'),
            withholding=Decimal('0.00'),
            net=Decimal('10.00'),
            posting_on=date(2026, 2, 1),
            value_on=date(2026, 2, 1),
        )

        movements = self.source.list_financial_movements(
            [self.deposit.account],
            since=date(2026, 1, 1),
        )

        self.assertEqual(len(movements), 1)
        self.assertEqual(movements[0].effective_on, date(2026, 2, 1))
        self.assertEqual(movements[0].delta, Decimal('10.00'))

    def test_capitalization_paid_to_internal_account_is_a_positive_movement(
        self,
    ) -> None:
        DepositCapitalizationEvent.objects.create(
            deposit=self.deposit,
            destination=DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT,
            destination_account=self.wallet,
            gross=Decimal('20.00'),
            withholding=Decimal('2.00'),
            net=Decimal('18.00'),
            posting_on=date(2026, 2, 5),
            value_on=date(2026, 2, 5),
        )

        movements = self.source.list_financial_movements(
            [self.wallet],
            since=date(2026, 1, 1),
        )

        self.assertEqual(len(movements), 1)
        self.assertEqual(movements[0].delta, Decimal('18.00'))

    def test_external_payout_has_no_balance_effect_on_any_account(
        self,
    ) -> None:
        DepositCapitalizationEvent.objects.create(
            deposit=self.deposit,
            destination=DepositCapitalizationEvent.Destination.EXTERNAL,
            gross=Decimal('15.00'),
            withholding=Decimal('0.00'),
            net=Decimal('15.00'),
            posting_on=date(2026, 2, 10),
            value_on=date(2026, 2, 10),
        )

        self.assertEqual(
            self.source.list_financial_movements(
                [self.wallet],
                since=date(2026, 1, 1),
            ),
            [],
        )
        self.assertEqual(
            self.source.list_financial_movements(
                [self.deposit.account],
                since=date(2026, 1, 1),
            ),
            [],
        )

    def test_movements_before_since_are_excluded(self) -> None:
        DepositPrincipalEvent.objects.create(
            deposit=self.deposit,
            type=DepositPrincipalEvent.Type.FUNDING,
            amount=Decimal('500.00'),
            effective_on=date(2026, 1, 1),
            source_account=self.wallet,
        )

        movements = self.source.list_financial_movements(
            [self.wallet],
            since=date(2026, 1, 2),
        )

        self.assertEqual(movements, [])

    def test_capitalization_query_count_does_not_grow_with_events(self) -> None:
        def create_event(day: int) -> None:
            DepositCapitalizationEvent.objects.create(
                deposit=self.deposit,
                destination=(
                    DepositCapitalizationEvent.Destination.CAPITALIZATION
                ),
                gross=Decimal('10.00'),
                withholding=Decimal('0.00'),
                net=Decimal('10.00'),
                posting_on=date(2026, 2, day),
                value_on=date(2026, 2, day),
            )

        create_event(1)
        with CaptureQueriesContext(connection) as single_queries:
            self.source.list_financial_movements(
                [self.deposit.account],
                since=date(2026, 1, 1),
            )

        create_event(2)
        create_event(3)

        with self.assertNumQueries(len(single_queries.captured_queries)):
            self.source.list_financial_movements(
                [self.deposit.account],
                since=date(2026, 1, 1),
            )

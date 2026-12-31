from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier, Event, Thread
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, connections, transaction
from django.db.models.deletion import ProtectedError
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.constants import (
    ACCOUNT_TYPE_DEBIT,
    ACCOUNT_TYPE_DEPOSIT,
)
from hasta_la_vista_money.deposits.commands import (
    AddFloatingRatePeriodCommand,
    CapitalizeInterestCommand,
    CloseDepositEarlyCommand,
    CloseMaturedDepositCommand,
    CorrectForecastAmountCommand,
    CorrectPayoutScheduleCommand,
    CreateDepositCommand,
    EarlyClosureTerms,
    ForecastEarlyClosureCommand,
    ForecastTerms,
    FundDepositCommand,
    OpenExistingDepositCommand,
    RecalculateInterestForecastCommand,
    RenewDepositCommand,
    ReverseDepositEventCommand,
    SetForecastSkippedCommand,
    TopUpDepositCommand,
    TopUpTerms,
    WithdrawalTerms,
    WithdrawDepositCommand,
)
from hasta_la_vista_money.deposits.interest_forecast import (
    EarlyClosureRecalculationScope,
    forecast_early_closure,
)
from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositAuditEvent,
    DepositCapitalizationEvent,
    DepositInterestForecast,
    DepositPrincipalEvent,
    DepositRenewalEvent,
    DepositTerm,
)
from hasta_la_vista_money.deposits.repositories import DepositRepository
from hasta_la_vista_money.deposits.services import DepositService
from hasta_la_vista_money.deposits.tests.helpers import freeze_today
from hasta_la_vista_money.finance_account.models import (
    Account,
    Bank,
    TransferMoneyLog,
)
from hasta_la_vista_money.finance_account.repositories import (
    AccountRepository,
    TransferMoneyLogRepository,
)
from hasta_la_vista_money.finance_account.services.balance_service import (
    BalanceService,
)
from hasta_la_vista_money.transactions.models import Transaction
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.services.dashboard_kpis import (
    get_dashboard_month_kpis,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


def _sberbank() -> Bank:
    bank, _ = Bank.objects.get_or_create(
        code='SBERBANK',
        defaults={'name': 'Сбербанк', 'is_system': True},
    )
    return bank


class DepositServiceIntegrationTests(TestCase):
    def test_reverse_rejects_blank_foreign_repeated_and_compensating_events(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        foreign_user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.open_existing_term_deposit(
            OpenExistingDepositCommand(
                user=user,
                name='Вклад с ошибкой',
                bank=_sberbank(),
                currency='RUB',
                current_balance=Decimal('500.00'),
                tracking_started_on=date(2026, 1, 1),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        original = deposit.principal_events.get()
        other_deposit = service.open_existing_term_deposit(
            OpenExistingDepositCommand(
                user=user,
                name='Другой вклад',
                bank=_sberbank(),
                currency='RUB',
                current_balance=Decimal('100.00'),
                tracking_started_on=date(2026, 1, 1),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('10.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        for label, command in (
            (
                'blank',
                ReverseDepositEventCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    event_kind='principal',
                    event_id=original.pk,
                    reason='  ',
                    reversed_on=date(2026, 1, 2),
                ),
            ),
            (
                'foreign',
                ReverseDepositEventCommand(
                    user=foreign_user,
                    deposit_id=deposit.pk,
                    event_kind='principal',
                    event_id=original.pk,
                    reason='Ошибка.',
                    reversed_on=date(2026, 1, 2),
                ),
            ),
            (
                'wrong_deposit',
                ReverseDepositEventCommand(
                    user=user,
                    deposit_id=other_deposit.pk,
                    event_kind='principal',
                    event_id=original.pk,
                    reason='Ошибка.',
                    reversed_on=date(2026, 1, 2),
                ),
            ),
        ):
            with self.subTest(label=label), self.assertRaises(ValidationError):
                service.reverse_deposit_event(command)

        reversal = service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='principal',
                event_id=original.pk,
                reason='Ошибка.',
                reversed_on=date(2026, 1, 2),
            ),
        )
        for event_id in (original.pk, reversal.pk):
            with (
                self.subTest(event_id=event_id),
                self.assertRaises(
                    ValidationError,
                ),
            ):
                service.reverse_deposit_event(
                    ReverseDepositEventCommand(
                        user=user,
                        deposit_id=deposit.pk,
                        event_kind='principal',
                        event_id=event_id,
                        reason='Повтор.',
                        reversed_on=date(2026, 1, 3),
                    ),
                )

    def test_reverse_rolls_back_balances_when_event_storage_fails(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Пополняемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.save(update_fields=['top_up_allowed'])
        original = service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                source_account_id=source_account.pk,
                amount=Decimal('250.00'),
                effective_on=date(2026, 6, 30),
            ),
        )

        with (
            patch.object(
                service.deposit_repository,
                'create_principal_event',
                side_effect=RuntimeError('event storage failed'),
            ),
            self.assertRaises(RuntimeError),
        ):
            service.reverse_deposit_event(
                ReverseDepositEventCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    event_kind='principal',
                    event_id=original.pk,
                    reason='Ошибка.',
                    reversed_on=date(2026, 7, 1),
                ),
            )

        source_account.refresh_from_db()
        deposit.account.refresh_from_db()
        self.assertEqual(source_account.balance, Decimal('750.00'))
        self.assertEqual(deposit.account.balance, Decimal('750.00'))
        self.assertFalse(hasattr(original, 'reversal'))

    def test_reverse_renewal_keeps_terms_and_restores_previous_term(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Пролонгируемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2025, 1, 1),
                matures_on=date(2025, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        previous_term = deposit.current_term
        renewed_term = service.renew_matured_deposit(
            RenewDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('11.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        original = DepositRenewalEvent.objects.get(renewed_term=renewed_term)

        reversal = service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='renewal',
                event_id=original.pk,
                reason='Условия пролонгации указаны неверно.',
                reversed_on=date(2026, 1, 2),
            ),
        )

        previous_term.refresh_from_db()
        renewed_term.refresh_from_db()
        self.assertTrue(previous_term.is_current)
        self.assertFalse(renewed_term.is_current)
        self.assertTrue(DepositTerm.objects.filter(pk=renewed_term.pk).exists())
        self.assertEqual(reversal.reversal_of, original)
        self.assertEqual(
            reversal.reversal_reason,
            'Условия пролонгации указаны неверно.',
        )

    def test_reverse_planned_close_reopens_deposit_atomically(self) -> None:
        user = cast('User', UserFactory())
        destination = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('100.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Закрываемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2025, 1, 1),
                matures_on=date(2025, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(
                user=user,
                term_id=deposit.current_term.pk,
            ),
        )
        forecast = DepositInterestForecast.objects.get(
            term=deposit.current_term,
        )
        closed = service.close_matured_deposit(
            CloseMaturedDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                destination=(
                    DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
                ),
                destination_account_id=destination.pk,
                principal=Decimal('500.00'),
                gross=Decimal('100.00'),
                withholding=Decimal('10.00'),
                net=Decimal('90.00'),
                posting_on=date(2026, 1, 2),
                value_on=date(2026, 1, 2),
                forecast_id=forecast.pk,
            ),
        )

        reversal = service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='principal',
                event_id=closed.principal_event.pk,
                reason='Банк отменил закрытие.',
                reversed_on=date(2026, 1, 3),
            ),
        )

        deposit.account.refresh_from_db()
        destination.refresh_from_db()
        term = DepositTerm.objects.get(deposit=deposit, is_current=True)
        self.assertEqual(deposit.account.balance, Decimal('500.00'))
        self.assertFalse(deposit.account.is_archived)
        self.assertEqual(destination.balance, Decimal('100.00'))
        self.assertIsNone(term.closed_on)
        self.assertEqual(reversal.reversal_of, closed.principal_event)
        interest_reversal = DepositCapitalizationEvent.objects.get(
            reversal_of=closed.interest_event,
        )
        self.assertEqual(
            interest_reversal.reversal_reason,
            'Банк отменил закрытие.',
        )

        corrected = service.close_matured_deposit(
            CloseMaturedDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                destination=(
                    DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
                ),
                destination_account_id=destination.pk,
                principal=Decimal('500.00'),
                gross=Decimal('80.00'),
                withholding=Decimal('8.00'),
                net=Decimal('72.00'),
                posting_on=date(2026, 1, 4),
                value_on=date(2026, 1, 4),
            ),
        )
        self.assertNotEqual(corrected.principal_event, closed.principal_event)
        self.assertEqual(
            DepositPrincipalEvent.objects.filter(
                deposit=deposit,
                type=DepositPrincipalEvent.Type.PLANNED_CLOSURE,
            ).count(),
            3,
        )

    def test_reverse_interest_restores_balance_and_kpis(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с капитализацией',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(
                user=user,
                term_id=deposit.current_term.pk,
            ),
        )
        forecast = DepositInterestForecast.objects.get(
            term=deposit.current_term,
        )
        original = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('100.00'),
                withholding=Decimal('10.00'),
                net=Decimal('90.00'),
                posting_on=date(2026, 7, 1),
                value_on=date(2026, 7, 1),
                reason='Фактическая выплата банка.',
                forecast_id=forecast.pk,
            ),
        )

        reversal = service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='interest',
                event_id=original.pk,
                reason='Банк отменил выплату.',
                reversed_on=date(2026, 7, 2),
            ),
        )

        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('500.00'))
        self.assertEqual(reversal.reversal_of, original)
        self.assertEqual(reversal.reversal_reason, 'Банк отменил выплату.')
        with patch(
            'hasta_la_vista_money.users.services.dashboard_kpis.timezone.localdate',
            return_value=date(2026, 7, 31),
        ):
            kpis = get_dashboard_month_kpis(user, currency='RUB')
        self.assertEqual(kpis['income'], Decimal('0.00'))
        self.assertEqual(kpis['expenses'], Decimal('0.00'))
        self.assertEqual(kpis['net_result'], Decimal('0.00'))
        forecast.refresh_from_db()
        self.assertFalse(forecast.confirmed)

        corrected = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('80.00'),
                withholding=Decimal('8.00'),
                net=Decimal('72.00'),
                posting_on=date(2026, 7, 3),
                value_on=date(2026, 7, 3),
                reason='Исправленная выплата банка.',
            ),
        )
        self.assertIsNone(corrected.forecast)

    def test_reverse_top_up_restores_balances_and_keeps_history(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Пополняемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.save(update_fields=['top_up_allowed'])
        original = service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                source_account_id=source_account.pk,
                amount=Decimal('250.00'),
                effective_on=date(2026, 6, 30),
            ),
        )

        reversal = service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='principal',
                event_id=original.pk,
                reason='Пополнение проведено ошибочно.',
                reversed_on=date(2026, 7, 1),
            ),
        )

        source_account.refresh_from_db()
        deposit.account.refresh_from_db()
        self.assertEqual(source_account.balance, Decimal('1000.00'))
        self.assertEqual(deposit.account.balance, Decimal('500.00'))
        self.assertEqual(reversal.reversal_of, original)
        self.assertEqual(
            reversal.reversal_reason,
            'Пополнение проведено ошибочно.',
        )
        self.assertEqual(
            DepositPrincipalEvent.objects.filter(deposit=deposit).count(),
            3,
        )
        top_up_log, reversal_log = TransferMoneyLog.objects.filter(
            user=user,
        ).order_by('pk')
        self.assertEqual(top_up_log.deposit_principal_event, original)
        self.assertEqual(top_up_log.from_account, source_account)
        self.assertEqual(top_up_log.to_account, deposit.account)
        self.assertEqual(top_up_log.amount, Decimal('250.00'))
        self.assertEqual(reversal_log.deposit_principal_event, reversal)
        self.assertEqual(reversal_log.from_account, deposit.account)
        self.assertEqual(reversal_log.to_account, source_account)
        self.assertEqual(reversal_log.amount, Decimal('250.00'))

    def test_reverse_funding_returns_principal_to_source_account(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_funded_term_deposit(
            FundDepositCommand(
                user=user,
                name='Вклад с отменой финансирования',
                bank=_sberbank(),
                currency='RUB',
                amount=Decimal('400.00'),
                source_account_id=source_account.pk,
                opened_on=date(2026, 3, 1),
                matures_on=date(2026, 9, 1),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        funding_event = DepositPrincipalEvent.objects.get(
            deposit=deposit,
            type=DepositPrincipalEvent.Type.FUNDING,
        )

        reversal = service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='principal',
                event_id=funding_event.pk,
                reason='Открытие проведено ошибочно.',
                reversed_on=date(2026, 3, 2),
            ),
        )

        source_account.refresh_from_db()
        deposit.account.refresh_from_db()
        self.assertEqual(source_account.balance, Decimal('1000.00'))
        self.assertEqual(deposit.account.balance, Decimal('0.00'))
        funding_log, reversal_log = TransferMoneyLog.objects.filter(
            user=user,
        ).order_by('pk')
        self.assertEqual(funding_log.deposit_principal_event, funding_event)
        self.assertEqual(reversal_log.deposit_principal_event, reversal)
        self.assertEqual(reversal_log.from_account, deposit.account)
        self.assertEqual(reversal_log.to_account, source_account)
        self.assertEqual(reversal_log.amount, Decimal('400.00'))

    def test_top_up_transfers_principal_within_term_conditions(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Пополняемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.minimum_top_up_amount = Decimal('100.00')
        term.maximum_top_up_amount = Decimal('300.00')
        term.top_up_deadline = date(2026, 6, 30)
        term.maximum_balance = Decimal('750.00')
        term.save()
        kpis_before = get_dashboard_month_kpis(user, currency='RUB')

        event = service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                source_account_id=source_account.pk,
                amount=Decimal('250.00'),
                effective_on=date(2026, 6, 30),
            ),
        )

        source_account.refresh_from_db()
        deposit.account.refresh_from_db()
        self.assertEqual(source_account.balance, Decimal('750.00'))
        self.assertEqual(deposit.account.balance, Decimal('750.00'))
        self.assertEqual(event.type, DepositPrincipalEvent.Type.TOP_UP)
        self.assertEqual(event.effective_on, date(2026, 6, 30))
        self.assertEqual(event.source_account, source_account)
        self.assertFalse(Transaction.objects.filter(user=user).exists())
        top_up_log = TransferMoneyLog.objects.get(user=user)
        self.assertEqual(top_up_log.deposit_principal_event, event)
        self.assertEqual(top_up_log.from_account, source_account)
        self.assertEqual(top_up_log.to_account, deposit.account)
        self.assertEqual(top_up_log.amount, Decimal('250.00'))
        with self.assertRaises(ProtectedError):
            deposit.delete()
        with self.assertRaises(ProtectedError):
            deposit.account.delete()
        kpis_after = get_dashboard_month_kpis(user, currency='RUB')
        for field in ('income', 'expenses', 'net_result', 'savings_rate'):
            with self.subTest(field=field):
                self.assertEqual(kpis_after[field], kpis_before[field])

    def test_top_up_rejects_planned_operations_outside_term_conditions(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с лимитами',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.minimum_top_up_amount = Decimal('100.00')
        term.maximum_top_up_amount = Decimal('300.00')
        term.top_up_deadline = date(2026, 6, 30)
        term.maximum_balance = Decimal('750.00')
        term.save()

        cases = (
            ('disabled', Decimal('100.00'), date(2026, 6, 1), False),
            ('minimum', Decimal('99.99'), date(2026, 6, 1), True),
            ('maximum', Decimal('300.01'), date(2026, 6, 1), True),
            ('deadline', Decimal('100.00'), date(2026, 7, 1), True),
            ('balance', Decimal('251.00'), date(2026, 6, 1), True),
        )
        for case, amount, effective_on, enabled in cases:
            with self.subTest(case=case):
                term.top_up_allowed = enabled
                term.save(update_fields=['top_up_allowed'])
                with self.assertRaises(ValidationError):
                    service.top_up_deposit_principal(
                        TopUpDepositCommand(
                            user=user,
                            deposit_id=deposit.pk,
                            source_account_id=source_account.pk,
                            amount=amount,
                            effective_on=effective_on,
                        ),
                    )
                source_account.refresh_from_db()
                deposit.account.refresh_from_db()
                self.assertEqual(source_account.balance, Decimal('1000.00'))
                self.assertEqual(deposit.account.balance, Decimal('500.00'))

    def test_top_up_exception_requires_reason_and_is_audited(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с исключением',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        with self.assertRaises(ValidationError):
            service.top_up_deposit_principal(
                TopUpDepositCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    source_account_id=source_account.pk,
                    amount=Decimal('100.00'),
                    effective_on=date(2026, 6, 1),
                ),
            )

        event = service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                source_account_id=source_account.pk,
                amount=Decimal('100.00'),
                effective_on=date(2026, 6, 1),
                exception_reason='Банк принял пополнение вне условий.',
            ),
        )
        self.assertEqual(
            event.exception_reason,
            'Банк принял пополнение вне условий.',
        )

    def test_top_up_rolls_back_balances_when_event_storage_fails(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Атомарное пополнение',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.save(update_fields=['top_up_allowed'])

        with (
            patch.object(
                service.deposit_repository,
                'create_principal_event',
                side_effect=RuntimeError('event storage failed'),
            ),
            self.assertRaises(RuntimeError),
        ):
            service.top_up_deposit_principal(
                TopUpDepositCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    source_account_id=source_account.pk,
                    amount=Decimal('100.00'),
                    effective_on=date(2026, 6, 1),
                ),
            )

        source_account.refresh_from_db()
        deposit.account.refresh_from_db()
        self.assertEqual(source_account.balance, Decimal('1000.00'))
        self.assertEqual(deposit.account.balance, Decimal('500.00'))

    def test_top_up_refreshes_future_forecast_without_replacing_confirmed_row(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с прогнозом',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.save(update_fields=['top_up_allowed'])
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        confirmed = DepositInterestForecast.objects.get(term=term)
        confirmed.confirmed = True
        confirmed.save(update_fields=['confirmed'])

        service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                source_account_id=source_account.pk,
                amount=Decimal('100.00'),
                effective_on=date(2026, 6, 1),
            ),
        )

        confirmed.refresh_from_db()
        self.assertTrue(confirmed.confirmed)
        self.assertEqual(
            DepositInterestForecast.objects.filter(term=term).count(),
            1,
        )

    def test_top_up_recalculates_future_unconfirmed_forecast(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с будущим прогнозом',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.save(update_fields=['top_up_allowed'])
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        forecast_before = DepositInterestForecast.objects.get(term=term)

        service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                source_account_id=source_account.pk,
                amount=Decimal('100.00'),
                effective_on=date(2026, 6, 1),
            ),
        )

        forecast_after = DepositInterestForecast.objects.get(term=term)
        self.assertGreater(forecast_after.amount, forecast_before.amount)
        self.assertFalse(forecast_after.confirmed)

    def test_confirmed_principal_event_cannot_be_changed_or_deleted(
        self,
    ) -> None:
        """Principal events reject save, delete, bulk update, and
        bulk delete."""
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.open_existing_term_deposit(
            OpenExistingDepositCommand(
                user=user,
                name='Неизменяемая история',
                bank=_sberbank(),
                currency='RUB',
                current_balance=Decimal('75000.00'),
                tracking_started_on=date(2026, 7, 15),
                opened_on=date(2026, 6, 1),
                matures_on=date(2026, 12, 1),
                annual_rate=Decimal('14.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        event = DepositPrincipalEvent.objects.get(deposit=deposit)

        event.amount = Decimal('1.00')
        with self.assertRaisesMessage(
            ValidationError,
            'Подтверждённое событие вклада нельзя изменить.',
        ):
            event.save()
        with self.assertRaisesMessage(
            ValidationError,
            'Подтверждённое событие вклада нельзя удалить.',
        ):
            event.delete()
        with self.assertRaises(ValidationError):
            DepositPrincipalEvent.objects.filter(pk=event.pk).update(
                amount=Decimal('1.00'),
            )
        with self.assertRaises(ValidationError):
            DepositPrincipalEvent.objects.filter(pk=event.pk).delete()

        event.refresh_from_db()
        self.assertEqual(event.amount, Decimal('75000.00'))

    def test_funding_rejects_ineligible_source_accounts_and_amounts(
        self,
    ) -> None:
        """Reject foreign accounts, other currencies, negative amounts, and
        insufficient funds."""
        user = cast('User', UserFactory())
        other_user = cast('User', UserFactory())
        valid_source = Account.objects.create(
            user=user,
            name_account='Рубли',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        foreign_source = Account.objects.create(
            user=other_user,
            name_account='Чужой счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        usd_source = Account.objects.create(
            user=user,
            name_account='Доллары',
            type_account='Debit',
            currency='USD',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        cases = (
            ('foreign account', foreign_source.pk, Decimal('100.00')),
            ('other currency', usd_source.pk, Decimal('100.00')),
            ('negative amount', valid_source.pk, Decimal('-1.00')),
            ('insufficient funds', valid_source.pk, Decimal('1000.01')),
        )

        for case, source_account_id, amount in cases:
            with self.subTest(case=case), self.assertRaises(ValidationError):
                service.create_funded_term_deposit(
                    FundDepositCommand(
                        user=user,
                        name='Недоступный вклад',
                        bank=_sberbank(),
                        currency='RUB',
                        amount=amount,
                        source_account_id=source_account_id,
                        opened_on=date(2026, 8, 1),
                        matures_on=date(2027, 2, 1),
                        annual_rate=Decimal('15.50'),
                        rate_kind=DepositTerm.RateKind.FIXED,
                    ),
                )

        self.assertFalse(Deposit.objects.filter(account__user=user).exists())
        valid_source.refresh_from_db()
        self.assertEqual(valid_source.balance, Decimal('1000.00'))

    def test_event_failure_rolls_back_funding_and_agreement(self) -> None:
        """If event creation fails, the atomic transaction fully rolls back."""
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()

        with (
            patch.object(
                service.deposit_repository,
                'create_principal_event',
                side_effect=RuntimeError('event storage failed'),
            ),
            self.assertRaises(RuntimeError),
        ):
            service.create_funded_term_deposit(
                FundDepositCommand(
                    user=user,
                    name='Атомарный вклад',
                    bank=_sberbank(),
                    currency='RUB',
                    amount=Decimal('500.00'),
                    source_account_id=source_account.pk,
                    opened_on=date(2026, 8, 1),
                    matures_on=date(2027, 2, 1),
                    annual_rate=Decimal('15.50'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                ),
            )

        source_account.refresh_from_db()
        self.assertEqual(source_account.balance, Decimal('1000.00'))
        self.assertFalse(Deposit.objects.filter(account__user=user).exists())
        self.assertFalse(
            DepositPrincipalEvent.objects.filter(
                deposit__account__user=user,
            ).exists(),
        )

    def test_balance_failure_rolls_back_source_account_change(self) -> None:
        """If deposit account balance update fails, source account
        is unchanged."""
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        original_save = Account.save

        def fail_deposit_balance_save(
            account: Account,
            *args: Any,
            **kwargs: Any,
        ) -> None:
            if (
                account.type_account == ACCOUNT_TYPE_DEPOSIT
                and kwargs.get('update_fields') is not None
            ):
                raise RuntimeError('deposit balance storage failed')
            original_save(account, *args, **kwargs)

        with (
            patch.object(Account, 'save', new=fail_deposit_balance_save),
            self.assertRaises(RuntimeError),
        ):
            service.create_funded_term_deposit(
                FundDepositCommand(
                    user=user,
                    name='Атомарный баланс',
                    bank=_sberbank(),
                    currency='RUB',
                    amount=Decimal('500.00'),
                    source_account_id=source_account.pk,
                    opened_on=date(2026, 8, 1),
                    matures_on=date(2027, 2, 1),
                    annual_rate=Decimal('15.50'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                ),
            )

        source_account.refresh_from_db()
        self.assertEqual(source_account.balance, Decimal('1000.00'))
        self.assertFalse(Deposit.objects.filter(account__user=user).exists())
        self.assertFalse(DepositPrincipalEvent.objects.exists())

    def test_open_existing_deposit_records_neutral_opening_position(
        self,
    ) -> None:
        """Opening position does not create transactions, transfers, or affect
        dashboard KPIs (income/expenses/savings rate)."""
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        kpis_before = get_dashboard_month_kpis(user, currency='RUB')

        deposit = service.open_existing_term_deposit(
            OpenExistingDepositCommand(
                user=user,
                name='Действующий вклад',
                bank=_sberbank(),
                currency='RUB',
                current_balance=Decimal('75000.00'),
                tracking_started_on=date(2026, 7, 15),
                opened_on=date(2026, 6, 1),
                matures_on=date(2026, 12, 1),
                annual_rate=Decimal('14.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        self.assertEqual(deposit.account.balance, Decimal('75000.00'))
        event = DepositPrincipalEvent.objects.get(deposit=deposit)
        self.assertEqual(
            event.type,
            DepositPrincipalEvent.Type.OPENING_POSITION,
        )
        self.assertEqual(event.amount, Decimal('75000.00'))
        self.assertEqual(event.effective_on, date(2026, 7, 15))
        self.assertIsNone(event.source_account)
        self.assertFalse(Transaction.objects.filter(user=user).exists())
        self.assertFalse(TransferMoneyLog.objects.filter(user=user).exists())
        kpis_after = get_dashboard_month_kpis(user, currency='RUB')
        for field in ('income', 'expenses', 'net_result', 'savings_rate'):
            with self.subTest(field=field):
                self.assertEqual(kpis_after[field], kpis_before[field])

    def test_create_funded_deposit_preserves_assets_and_records_event(
        self,
    ) -> None:
        """Funding preserves total assets, records a FUNDING event, and does not
        create income/expense transactions."""
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            bank=_sberbank(),
            currency='RUB',
            balance=Decimal('200000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        kpis_before = get_dashboard_month_kpis(user, currency='RUB')

        deposit = service.create_funded_term_deposit(
            FundDepositCommand(
                user=user,
                name='Новый вклад',
                bank=_sberbank(),
                currency='RUB',
                amount=Decimal('150000.00'),
                source_account_id=source_account.pk,
                opened_on=date(2026, 8, 1),
                matures_on=date(2027, 2, 1),
                annual_rate=Decimal('15.50'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        source_account.refresh_from_db()
        deposit.account.refresh_from_db()
        self.assertEqual(source_account.balance, Decimal('50000.00'))
        self.assertEqual(deposit.account.balance, Decimal('150000.00'))
        self.assertEqual(
            source_account.balance + deposit.account.balance,
            Decimal('200000.00'),
        )
        event = DepositPrincipalEvent.objects.get(deposit=deposit)
        self.assertEqual(event.type, DepositPrincipalEvent.Type.FUNDING)
        self.assertEqual(event.amount, Decimal('150000.00'))
        self.assertEqual(event.source_account, source_account)
        self.assertEqual(event.effective_on, date(2026, 8, 1))
        self.assertFalse(Transaction.objects.filter(user=user).exists())
        funding_log = TransferMoneyLog.objects.get(user=user)
        self.assertEqual(funding_log.deposit_principal_event, event)
        self.assertEqual(funding_log.from_account, source_account)
        self.assertEqual(funding_log.to_account, deposit.account)
        self.assertEqual(funding_log.amount, Decimal('150000.00'))
        self.assertEqual(
            timezone.localtime(funding_log.exchange_date).date(),
            date(2026, 8, 1),
        )
        kpis_after = get_dashboard_month_kpis(user, currency='RUB')
        for field in ('income', 'expenses', 'net_result', 'savings_rate'):
            with self.subTest(field=field):
                self.assertEqual(kpis_after[field], kpis_before[field])

    def test_create_term_deposit_builds_complete_agreement(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()

        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Надёжный доход',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('150000.00'),
                opened_on=date(2026, 8, 1),
                matures_on=date(2027, 2, 1),
                annual_rate=Decimal('15.50'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        self.assertIsInstance(deposit, Deposit)
        self.assertEqual(deposit.account.user, user)
        self.assertEqual(deposit.name, 'Надёжный доход')
        self.assertEqual(deposit.bank.code, 'SBERBANK')
        self.assertEqual(deposit.account.user, user)
        self.assertEqual(deposit.account.type_account, ACCOUNT_TYPE_DEPOSIT)
        self.assertEqual(deposit.account.currency, 'RUB')
        self.assertEqual(deposit.account.balance, Decimal('150000.00'))

        terms = list(deposit.terms.all())
        self.assertEqual(len(terms), 1)
        term = terms[0]
        self.assertTrue(term.is_current)
        self.assertEqual(term.opened_on, date(2026, 8, 1))
        self.assertEqual(term.matures_on, date(2027, 2, 1))

        rate_periods = list(term.rate_periods.all())
        self.assertEqual(len(rate_periods), 1)
        self.assertEqual(rate_periods[0].starts_on, term.opened_on)
        self.assertEqual(rate_periods[0].ends_on, term.matures_on)
        self.assertEqual(rate_periods[0].annual_rate, Decimal('15.50'))
        event = DepositPrincipalEvent.objects.get(deposit=deposit)
        self.assertEqual(
            event.type,
            DepositPrincipalEvent.Type.OPENING_POSITION,
        )

    def test_regular_account_creation_rejects_deposit_type(self) -> None:
        user = cast('User', UserFactory())

        with self.assertRaisesMessage(
            ValidationError,
            'Счёт вклада можно создать только через сервис вкладов.',
        ):
            Account.objects.create(
                user=user,
                name_account='Обход сервиса',
                type_account=ACCOUNT_TYPE_DEPOSIT,
                bank=_sberbank(),
                currency='RUB',
            )

        self.assertFalse(Account.objects.filter(user=user).exists())

    def test_invalid_dates_do_not_leave_partial_records(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Неверный срок',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('1000.00'),
                    opened_on=date(2027, 1, 1),
                    matures_on=date(2026, 1, 1),
                    annual_rate=Decimal('10.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                ),
            )

        self.assertFalse(
            Deposit.objects.filter(account__user=user).exists(),
        )
        self.assertFalse(Account.objects.filter(user=user).exists())


class AddFloatingRatePeriodServiceTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        freeze_today(self)

    def _open_floating_deposit(
        self,
        user: 'User',
        *,
        opened_on: date | None = None,
        matures_on: date | None = None,
    ) -> Deposit:
        service = ApplicationContainer().deposits.deposit_service()
        opened_on = opened_on or date(2026, 1, 1)
        matures_on = matures_on or date(2026, 12, 31)
        deposit: Deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Плавающий вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('50000.00'),
                opened_on=opened_on,
                matures_on=matures_on,
                annual_rate=Decimal('10.00'),
                rate_kind=DepositTerm.RateKind.FLOATING,
            ),
        )
        return deposit

    def test_add_floating_rate_period_trims_previous_and_appends_new(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_floating_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        new_period = service.add_floating_rate_period(
            AddFloatingRatePeriodCommand(
                user=user,
                term_id=term.pk,
                starts_on=date(2026, 3, 1),
                annual_rate=Decimal('11.50'),
                note='КС ЦБ РФ повышена',
            ),
        )

        term.refresh_from_db()
        periods = list(term.rate_periods.order_by('starts_on'))
        self.assertEqual(len(periods), 2)
        self.assertEqual(periods[0].ends_on, date(2026, 2, 28))
        self.assertEqual(periods[0].annual_rate, Decimal('10.00'))
        self.assertEqual(periods[1], new_period)
        self.assertEqual(new_period.starts_on, date(2026, 3, 1))
        self.assertEqual(new_period.ends_on, date(2026, 12, 31))
        self.assertEqual(new_period.annual_rate, Decimal('11.50'))
        self.assertEqual(new_period.note, 'КС ЦБ РФ повышена')

    def test_rejects_period_on_fixed_term(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Фикс вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('10000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('10.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term

        with self.assertRaises(ValidationError):
            service.add_floating_rate_period(
                AddFloatingRatePeriodCommand(
                    user=user,
                    term_id=term.pk,
                    starts_on=date(2026, 3, 1),
                    annual_rate=Decimal('11.00'),
                    note='попытка',
                ),
            )

    def test_rejects_non_owner(self) -> None:
        user = cast('User', UserFactory())
        other_user = cast('User', UserFactory())
        deposit = self._open_floating_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.add_floating_rate_period(
                AddFloatingRatePeriodCommand(
                    user=other_user,
                    term_id=term.pk,
                    starts_on=date(2026, 3, 1),
                    annual_rate=Decimal('11.00'),
                    note='чужой',
                ),
            )

    def test_rejects_non_positive_rate(self) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_floating_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.add_floating_rate_period(
                AddFloatingRatePeriodCommand(
                    user=user,
                    term_id=term.pk,
                    starts_on=date(2026, 3, 1),
                    annual_rate=Decimal(0),
                    note='нулевая ставка',
                ),
            )

    def test_rejects_empty_note(self) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_floating_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.add_floating_rate_period(
                AddFloatingRatePeriodCommand(
                    user=user,
                    term_id=term.pk,
                    starts_on=date(2026, 3, 1),
                    annual_rate=Decimal('11.00'),
                    note='   ',
                ),
            )

    def test_rejects_non_monotonic_starts_on(self) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_floating_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()
        service.add_floating_rate_period(
            AddFloatingRatePeriodCommand(
                user=user,
                term_id=term.pk,
                starts_on=date(2026, 3, 1),
                annual_rate=Decimal('11.00'),
                note='первое изменение',
            ),
        )

        with self.assertRaises(ValidationError):
            service.add_floating_rate_period(
                AddFloatingRatePeriodCommand(
                    user=user,
                    term_id=term.pk,
                    starts_on=date(2026, 2, 1),
                    annual_rate=Decimal('12.00'),
                    note='более ранняя дата',
                ),
            )

    def test_rejects_starts_on_outside_term_bounds(self) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_floating_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.add_floating_rate_period(
                AddFloatingRatePeriodCommand(
                    user=user,
                    term_id=term.pk,
                    starts_on=date(2027, 1, 15),
                    annual_rate=Decimal('11.00'),
                    note='после срока',
                ),
            )

    def test_rejects_period_on_matured_term(self) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_floating_deposit(
            user,
            opened_on=date(2020, 1, 1),
            matures_on=date(2020, 6, 1),
        )
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.add_floating_rate_period(
                AddFloatingRatePeriodCommand(
                    user=user,
                    term_id=term.pk,
                    starts_on=date(2020, 3, 1),
                    annual_rate=Decimal('11.00'),
                    note='после погашения',
                ),
            )

    def test_allows_future_starts_on(self) -> None:
        """A rate change already known in advance can be recorded ahead of
        time — starts_on in the future is allowed."""
        user = cast('User', UserFactory())
        today = timezone.localdate()
        deposit = self._open_floating_deposit(
            user,
            opened_on=today - timedelta(days=10),
            matures_on=today + timedelta(days=300),
        )
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        new_period = service.add_floating_rate_period(
            AddFloatingRatePeriodCommand(
                user=user,
                term_id=term.pk,
                starts_on=today + timedelta(days=30),
                annual_rate=Decimal('13.00'),
                note='повышение с будущей даты',
            ),
        )

        self.assertEqual(new_period.starts_on, today + timedelta(days=30))

    def test_adding_rate_period_recalculates_unconfirmed_forecast(
        self,
    ) -> None:
        """Changing a term's future rate must recreate its unconfirmed
        forecast so the projection reflects the new rate, without
        requiring the user to trigger a separate manual recalculation."""
        user = cast('User', UserFactory())
        deposit = self._open_floating_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        stale_amount = DepositInterestForecast.objects.get(term=term).amount

        service.add_floating_rate_period(
            AddFloatingRatePeriodCommand(
                user=user,
                term_id=term.pk,
                starts_on=date(2026, 3, 1),
                annual_rate=Decimal('30.00'),
                note='резкое повышение ставки',
            ),
        )

        forecast = DepositInterestForecast.objects.get(term=term)
        self.assertNotEqual(forecast.amount, stale_amount)

    def test_adding_rate_period_preserves_confirmed_forecast_rows(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_floating_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        confirmed = DepositInterestForecast.objects.get(term=term)
        confirmed.confirmed = True
        confirmed.save(update_fields=['confirmed'])

        service.add_floating_rate_period(
            AddFloatingRatePeriodCommand(
                user=user,
                term_id=term.pk,
                starts_on=date(2026, 3, 1),
                annual_rate=Decimal('30.00'),
                note='резкое повышение ставки',
            ),
        )

        confirmed.refresh_from_db()
        self.assertTrue(confirmed.confirmed)
        self.assertEqual(
            DepositInterestForecast.objects.filter(term=term).count(),
            1,
        )

    def test_overlap_validation_rejects_direct_overlap(self) -> None:
        """_validate_no_rate_period_overlap rejects a new period when it
        overlaps with an existing (non-last) period."""
        user = cast('User', UserFactory())
        deposit = self._open_floating_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        first_period = term.rate_periods.first()
        if first_period is None:
            self.fail('Term must have an initial rate period.')

        overlapping_start = date(2026, 3, 1)
        overlapping_end = date(2026, 5, 1)
        with self.assertRaises(ValidationError) as ctx:
            service._validate_no_rate_period_overlap(
                [first_period],
                overlapping_start,
                overlapping_end,
            )
        self.assertIn('пересекается', str(ctx.exception.message))

    def test_overlap_validation_allows_non_overlapping(self) -> None:
        """_validate_no_rate_period_overlap accepts a period that does
        not overlap with any existing one."""
        user = cast('User', UserFactory())
        deposit = self._open_floating_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        past_period = term.rate_periods.first()
        if past_period is None:
            self.fail('Term must have an initial rate period.')
        past_period.ends_on = date(2026, 1, 31)
        past_period.save()

        service._validate_no_rate_period_overlap(
            [past_period],
            date(2026, 2, 1),
            date(2026, 12, 31),
        )


class RecalculateInterestForecastServiceTests(TestCase):
    def _open_fixed_deposit(
        self,
        user: 'User',
        *,
        opened_on: date | None = None,
        matures_on: date | None = None,
        annual_rate: Decimal | None = None,
        balance: Decimal | None = None,
    ) -> Deposit:
        service = ApplicationContainer().deposits.deposit_service()
        deposit: Deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад для прогноза',
                bank=_sberbank(),
                currency='RUB',
                balance=balance or Decimal('100000.00'),
                opened_on=opened_on or date(2026, 1, 1),
                matures_on=matures_on or date(2026, 12, 31),
                annual_rate=annual_rate or Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        return deposit

    def test_recalculate_forecast_does_not_affect_balances_or_kpis(
        self,
    ) -> None:
        """Forecasting is purely informational: it must not touch
        Account.balance, create transactions/transfers, or move KPIs."""
        user = cast('User', UserFactory())
        deposit = self._open_fixed_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()
        balance_before = deposit.account.balance
        kpis_before = get_dashboard_month_kpis(user, currency='RUB')

        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )

        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, balance_before)
        self.assertFalse(Transaction.objects.filter(user=user).exists())
        self.assertFalse(TransferMoneyLog.objects.filter(user=user).exists())
        kpis_after = get_dashboard_month_kpis(user, currency='RUB')
        for field in ('income', 'expenses', 'net_result', 'savings_rate'):
            with self.subTest(field=field):
                self.assertEqual(kpis_after[field], kpis_before[field])

    def test_recalculate_creates_forecast_lines_for_maturity_schedule(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_fixed_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        lines = service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )

        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertEqual(line.payout_on, date(2026, 12, 31))
        self.assertFalse(line.is_rate_undefined)
        self.assertGreater(line.amount, Decimal(0))
        self.assertFalse(line.confirmed)

    def test_recalculate_replaces_unconfirmed_lines_only(self) -> None:
        """Confirmed forecast rows survive a recalculation untouched;
        unconfirmed rows are replaced with freshly computed ones."""
        user = cast('User', UserFactory())
        deposit = self._open_fixed_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        confirmed_line = DepositInterestForecast.objects.get(term=term)
        confirmed_line.confirmed = True
        confirmed_line.save(update_fields=['confirmed'])

        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )

        remaining = DepositInterestForecast.objects.filter(term=term)
        self.assertEqual(remaining.count(), 1)
        confirmed_line.refresh_from_db()
        self.assertTrue(confirmed_line.confirmed)

    def test_recalculate_marks_undefined_floating_period(self) -> None:
        """A floating term whose known rate periods do not reach maturity
        must report the forecast as undefined, not silently continue the
        last known rate."""
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit: Deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Плавающий вклад для прогноза',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('10.00'),
                rate_kind=DepositTerm.RateKind.FLOATING,
            ),
        )
        term = deposit.current_term
        known_rate_period = term.rate_periods.get()
        known_rate_period.ends_on = date(2026, 6, 30)
        known_rate_period.save(update_fields=['ends_on'])

        lines = service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )

        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].is_rate_undefined)
        self.assertEqual(lines[0].amount, Decimal('0.00'))

    def test_recalculate_for_missing_term_raises(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.recalculate_forecast(
                RecalculateInterestForecastCommand(user=user, term_id=999999),
            )

    def test_recalculate_for_other_users_term_raises(self) -> None:
        owner = cast('User', UserFactory())
        other_user = cast('User', UserFactory())
        deposit = self._open_fixed_deposit(owner)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.recalculate_forecast(
                RecalculateInterestForecastCommand(
                    user=other_user,
                    term_id=term.pk,
                ),
            )

    def test_custom_schedule_without_dates_raises(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_fixed_deposit(user)
        term = deposit.current_term
        term.payout_schedule_kind = DepositTerm.PayoutScheduleKind.CUSTOM
        term.save(update_fields=['payout_schedule_kind'])

        with self.assertRaises(ValidationError):
            service.recalculate_forecast(
                RecalculateInterestForecastCommand(user=user, term_id=term.pk),
            )

    def test_monthly_schedule_produces_multiple_lines(self) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_fixed_deposit(
            user,
            opened_on=date(2026, 1, 15),
            matures_on=date(2026, 4, 15),
        )
        term = deposit.current_term
        term.payout_schedule_kind = DepositTerm.PayoutScheduleKind.MONTHLY
        term.save(update_fields=['payout_schedule_kind'])
        service = ApplicationContainer().deposits.deposit_service()

        lines = service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )

        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[-1].payout_on, date(2026, 4, 15))

    def test_business_day_roll_marks_tentative_date(self) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_fixed_deposit(
            user,
            opened_on=date(2026, 1, 1),
            matures_on=date(2026, 1, 3),
        )
        term = deposit.current_term
        term.business_day_convention = (
            DepositTerm.BusinessDayConvention.FOLLOWING
        )
        term.accrual_end_included = True
        term.save(
            update_fields=['business_day_convention', 'accrual_end_included'],
        )
        service = ApplicationContainer().deposits.deposit_service()

        lines = service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )

        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].payout_on, date(2026, 1, 5))
        self.assertTrue(lines[0].is_date_tentative)


class CapitalizeInterestServiceTests(TestCase):
    def _open_deposit(
        self,
        user: 'User',
        *,
        balance: Decimal | None = None,
    ) -> Deposit:
        service = ApplicationContainer().deposits.deposit_service()
        deposit: Deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с капитализацией',
                bank=_sberbank(),
                currency='RUB',
                balance=balance or Decimal('100000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        return deposit

    def test_capitalize_increases_balance_by_net(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)
        balance_before = deposit.account.balance

        event = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('12000.00'),
                withholding=Decimal('1560.00'),
                net=Decimal('10440.00'),
                posting_on=date(2026, 7, 1),
                value_on=date(2026, 7, 1),
                reason='Фактическая выплата по условиям.',
            ),
        )

        deposit.account.refresh_from_db()
        self.assertEqual(
            deposit.account.balance,
            balance_before + Decimal('10440.00'),
        )
        self.assertEqual(event.gross, Decimal('12000.00'))
        self.assertEqual(event.withholding, Decimal('1560.00'))
        self.assertEqual(event.net, Decimal('10440.00'))

    def test_internal_payout_increases_only_destination_balance(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)
        destination = Account.objects.create(
            user=user,
            name_account='Счёт для процентов',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        deposit_balance_before = deposit.account.balance

        event = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('5000.00'),
                withholding=Decimal('650.00'),
                net=Decimal('4350.00'),
                posting_on=date(2026, 6, 1),
                value_on=date(2026, 6, 1),
                reason='Выплата на собственный счёт.',
                destination=(
                    DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
                ),
                destination_account_id=destination.pk,
            ),
        )

        deposit.account.refresh_from_db()
        destination.refresh_from_db()
        self.assertEqual(deposit.account.balance, deposit_balance_before)
        self.assertEqual(destination.balance, Decimal('5350.00'))
        self.assertEqual(
            event.destination,
            DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT,
        )
        self.assertEqual(event.destination_account, destination)

    def test_external_payout_does_not_change_tracked_balances(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)
        account = Account.objects.create(
            user=user,
            name_account='Обычный счёт',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        balances_before = {
            item.pk: item.balance for item in Account.objects.filter(user=user)
        }

        event = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('5000.00'),
                withholding=Decimal('650.00'),
                net=Decimal('4350.00'),
                posting_on=date(2026, 6, 1),
                value_on=date(2026, 6, 1),
                reason='Выплата внешнему получателю.',
                destination=DepositCapitalizationEvent.Destination.EXTERNAL,
            ),
        )

        account.refresh_from_db()
        deposit.account.refresh_from_db()
        balances_after = {
            item.pk: item.balance for item in Account.objects.filter(user=user)
        }
        self.assertEqual(balances_after, balances_before)
        self.assertEqual(
            event.destination,
            DepositCapitalizationEvent.Destination.EXTERNAL,
        )
        self.assertIsNone(event.destination_account)

    def test_internal_payout_does_not_increase_forecast_principal(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)
        destination = Account.objects.create(
            user=user,
            name_account='Счёт для процентов',
            currency='RUB',
            balance=Decimal(),
        )
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(
                user=user,
                term_id=deposit.current_term.pk,
            ),
        )
        amount_before = DepositInterestForecast.objects.get(
            term=deposit.current_term,
        ).amount

        service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('5000.00'),
                withholding=Decimal('650.00'),
                net=Decimal('4350.00'),
                posting_on=date(2026, 6, 1),
                value_on=date(2026, 6, 1),
                reason='Выплата на собственный счёт.',
                destination=(
                    DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
                ),
                destination_account_id=destination.pk,
            ),
        )
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(
                user=user,
                term_id=deposit.current_term.pk,
            ),
        )

        amount_after = DepositInterestForecast.objects.get(
            term=deposit.current_term,
        ).amount
        self.assertEqual(amount_after, amount_before)

    def test_internal_payout_rejects_foreign_or_other_currency_account(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        other_user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)
        invalid_accounts = (
            Account.objects.create(
                user=other_user,
                name_account='Чужой счёт',
                currency='RUB',
                balance=Decimal('1000.00'),
            ),
            Account.objects.create(
                user=user,
                name_account='Валютный счёт',
                currency='USD',
                balance=Decimal('1000.00'),
            ),
        )

        for account in invalid_accounts:
            with (
                self.subTest(account=account.name_account),
                self.assertRaises(ValidationError),
            ):
                service.capitalize_interest(
                    CapitalizeInterestCommand(
                        user=user,
                        deposit_id=deposit.pk,
                        gross=Decimal('5000.00'),
                        withholding=Decimal('650.00'),
                        net=Decimal('4350.00'),
                        posting_on=date(2026, 6, 1),
                        value_on=date(2026, 6, 1),
                        reason='Недопустимый счёт.',
                        destination=(
                            DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
                        ),
                        destination_account_id=account.pk,
                    ),
                )

        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('100000.00'))
        self.assertIsNone(deposit.account.archived_at)
        self.assertFalse(
            DepositPrincipalEvent.objects.filter(
                deposit=deposit,
                type=DepositPrincipalEvent.Type.PLANNED_CLOSURE,
            ).exists(),
        )
        self.assertFalse(
            DepositCapitalizationEvent.objects.filter(
                deposit=deposit,
                is_final=True,
            ).exists(),
        )

        self.assertFalse(
            DepositCapitalizationEvent.objects.filter(deposit=deposit).exists(),
        )

    def test_internal_payout_rolls_back_destination_on_event_failure(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)
        destination = Account.objects.create(
            user=user,
            name_account='Счёт для процентов',
            currency='RUB',
            balance=Decimal('1000.00'),
        )

        with (
            patch.object(
                service.deposit_repository,
                'create_capitalization_event',
                side_effect=RuntimeError('event storage failed'),
            ),
            self.assertRaises(RuntimeError),
        ):
            service.capitalize_interest(
                CapitalizeInterestCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    gross=Decimal('5000.00'),
                    withholding=Decimal('650.00'),
                    net=Decimal('4350.00'),
                    posting_on=date(2026, 6, 1),
                    value_on=date(2026, 6, 1),
                    reason='Ошибка сохранения.',
                    destination=(
                        DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
                    ),
                    destination_account_id=destination.pk,
                ),
            )

        destination.refresh_from_db()
        self.assertEqual(destination.balance, Decimal('1000.00'))

    def test_capitalize_creates_immutable_event(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)

        event = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('5000.00'),
                withholding=Decimal('650.00'),
                net=Decimal('4350.00'),
                posting_on=date(2026, 6, 1),
                value_on=date(2026, 6, 1),
                reason='Плановая капитализация.',
            ),
        )

        self.assertEqual(
            DepositCapitalizationEvent.objects.filter(deposit=deposit).count(),
            1,
        )
        event.net = Decimal('1.00')
        with self.assertRaisesMessage(
            ValidationError,
            'Подтверждённую выплату процентов нельзя изменить.',
        ):
            event.save()
        with self.assertRaisesMessage(
            ValidationError,
            'Подтверждённую выплату процентов нельзя удалить.',
        ):
            event.delete()

    def test_capitalize_rejects_mismatched_net(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)

        with self.assertRaises(ValidationError):
            service.capitalize_interest(
                CapitalizeInterestCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    gross=Decimal('1000.00'),
                    withholding=Decimal('100.00'),
                    net=Decimal('800.00'),
                    posting_on=date(2026, 6, 1),
                    value_on=date(2026, 6, 1),
                    reason='Неверные суммы.',
                ),
            )

        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('100000.00'))
        self.assertFalse(
            DepositCapitalizationEvent.objects.filter(
                deposit=deposit,
            ).exists(),
        )

    def test_capitalize_rejects_negative_amounts(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)

        negative_cases = (
            (Decimal('-1000.00'), Decimal(0), Decimal('-1000.00')),
            (Decimal('1000.00'), Decimal('-100.00'), Decimal('1100.00')),
            (Decimal('1000.00'), Decimal(0), Decimal('-1000.00')),
        )
        for gross, withholding, net in negative_cases:
            with (
                self.subTest(
                    gross=gross,
                    withholding=withholding,
                    net=net,
                ),
                self.assertRaises(ValidationError),
            ):
                service.capitalize_interest(
                    CapitalizeInterestCommand(
                        user=user,
                        deposit_id=deposit.pk,
                        gross=gross,
                        withholding=withholding,
                        net=net,
                        posting_on=date(2026, 6, 1),
                        value_on=date(2026, 6, 1),
                        reason='Отрицательные суммы.',
                    ),
                )

    def test_capitalize_rejects_zero_net(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)

        with self.assertRaises(ValidationError):
            service.capitalize_interest(
                CapitalizeInterestCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    gross=Decimal(0),
                    withholding=Decimal(0),
                    net=Decimal(0),
                    posting_on=date(2026, 6, 1),
                    value_on=date(2026, 6, 1),
                    reason='Нулевая капитализация.',
                ),
            )

    def test_capitalize_links_to_forecast_and_confirms_it(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)
        term = deposit.current_term
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        forecast = DepositInterestForecast.objects.get(term=term)
        forecast_amount_before = forecast.amount

        event = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=forecast.pk,
                gross=Decimal('12000.00'),
                withholding=Decimal('1560.00'),
                net=Decimal('10440.00'),
                posting_on=date(2026, 7, 1),
                value_on=date(2026, 7, 1),
            ),
        )

        forecast.refresh_from_db()
        self.assertEqual(event.forecast, forecast)
        self.assertTrue(forecast.confirmed)
        self.assertEqual(forecast.amount, forecast_amount_before)

    def test_capitalize_rejects_already_confirmed_forecast(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)
        term = deposit.current_term
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        forecast = DepositInterestForecast.objects.get(term=term)
        forecast.confirmed = True
        forecast.save(update_fields=['confirmed'])

        with self.assertRaises(ValidationError):
            service.capitalize_interest(
                CapitalizeInterestCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    forecast_id=forecast.pk,
                    gross=Decimal('12000.00'),
                    withholding=Decimal(0),
                    net=Decimal('12000.00'),
                    posting_on=date(2026, 7, 1),
                    value_on=date(2026, 7, 1),
                ),
            )

    def test_capitalize_rejects_foreign_forecast(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit_a = self._open_deposit(user)
        deposit_b = self._open_deposit(
            user,
            balance=Decimal('50000.00'),
        )
        term_b = deposit_b.current_term
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term_b.pk),
        )
        foreign_forecast = DepositInterestForecast.objects.get(term=term_b)

        with self.assertRaises(ValidationError):
            service.capitalize_interest(
                CapitalizeInterestCommand(
                    user=user,
                    deposit_id=deposit_a.pk,
                    forecast_id=foreign_forecast.pk,
                    gross=Decimal('1000.00'),
                    withholding=Decimal(0),
                    net=Decimal('1000.00'),
                    posting_on=date(2026, 7, 1),
                    value_on=date(2026, 7, 1),
                ),
            )

    def test_capitalize_off_schedule_requires_reason(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)

        with self.assertRaises(ValidationError):
            service.capitalize_interest(
                CapitalizeInterestCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    gross=Decimal('1000.00'),
                    withholding=Decimal(0),
                    net=Decimal('1000.00'),
                    posting_on=date(2026, 7, 1),
                    value_on=date(2026, 7, 1),
                ),
            )

    def test_capitalize_does_not_create_transactions(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)
        service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('5000.00'),
                withholding=Decimal('650.00'),
                net=Decimal('4350.00'),
                posting_on=timezone.localdate(),
                value_on=timezone.localdate(),
                reason='Плановая капитализация.',
            ),
        )

        self.assertFalse(Transaction.objects.filter(user=user).exists())
        self.assertFalse(TransferMoneyLog.objects.filter(user=user).exists())
        kpis = get_dashboard_month_kpis(user, currency='RUB')
        self.assertEqual(kpis['income'], Decimal('5000.00'))
        self.assertEqual(kpis['expenses'], Decimal('650.00'))
        self.assertEqual(kpis['net_result'], Decimal('4350.00'))
        self.assertEqual(kpis['savings_rate'], Decimal('87.00'))

    def test_capitalize_rolls_back_on_event_failure(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)
        balance_before = deposit.account.balance

        with (
            patch.object(
                service.deposit_repository,
                'create_capitalization_event',
                side_effect=RuntimeError('event storage failed'),
            ),
            self.assertRaises(RuntimeError),
        ):
            service.capitalize_interest(
                CapitalizeInterestCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    gross=Decimal('5000.00'),
                    withholding=Decimal(0),
                    net=Decimal('5000.00'),
                    posting_on=date(2026, 7, 1),
                    value_on=date(2026, 7, 1),
                    reason='Плановая капитализация.',
                ),
            )

        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, balance_before)
        self.assertFalse(
            DepositCapitalizationEvent.objects.filter(
                deposit=deposit,
            ).exists(),
        )

    def test_capitalization_affects_forecast_from_value_date(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(user)
        term = deposit.current_term
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        forecast_before = DepositInterestForecast.objects.get(term=term)

        service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('12000.00'),
                withholding=Decimal(0),
                net=Decimal('12000.00'),
                posting_on=date(2026, 6, 30),
                value_on=date(2026, 6, 30),
                reason='Полугодовая капитализация.',
            ),
        )

        forecast_after = DepositInterestForecast.objects.get(term=term)
        self.assertGreater(forecast_after.amount, forecast_before.amount)
        self.assertEqual(forecast_after.amount, Decimal('12696.99'))

    def test_capitalize_rejects_foreign_deposit(self) -> None:
        owner = cast('User', UserFactory())
        other_user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_deposit(owner)

        with self.assertRaises(ValidationError):
            service.capitalize_interest(
                CapitalizeInterestCommand(
                    user=other_user,
                    deposit_id=deposit.pk,
                    gross=Decimal('1000.00'),
                    withholding=Decimal(0),
                    net=Decimal('1000.00'),
                    posting_on=date(2026, 7, 1),
                    value_on=date(2026, 7, 1),
                    reason='Чужой вклад.',
                ),
            )


class RenewMaturedDepositServiceTests(TestCase):
    def _open_matured_deposit(self, user: 'User') -> Deposit:
        service = ApplicationContainer().deposits.deposit_service()
        return cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад для пролонгации',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('100000.00'),
                    opened_on=timezone.localdate() - timedelta(days=365),
                    matures_on=timezone.localdate(),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                ),
            ),
        )

    def _renewal_command(
        self,
        user: 'User',
        deposit: Deposit,
    ) -> RenewDepositCommand:
        opened_on = timezone.localdate() + timedelta(days=1)
        return RenewDepositCommand(
            user=user,
            deposit_id=deposit.pk,
            opened_on=opened_on,
            matures_on=opened_on + timedelta(days=180),
            annual_rate=Decimal('10.50'),
            rate_kind=DepositTerm.RateKind.FIXED,
        )

    def test_renew_creates_separate_term_rate_and_forecast(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_matured_deposit(user)
        old_term = deposit.current_term
        old_rate = old_term.rate_periods.get()
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(
                user=user,
                term_id=old_term.pk,
            ),
        )
        old_forecasts = list(
            old_term.interest_forecasts.values_list(
                'payout_on',
                'amount',
                'confirmed',
            ),
        )
        principal_event_ids = list(
            DepositPrincipalEvent.objects.filter(deposit=deposit).values_list(
                'pk',
                flat=True,
            ),
        )
        balance_before = deposit.account.balance
        kpis_before = get_dashboard_month_kpis(user, currency='RUB')
        command = self._renewal_command(user, deposit)
        custom_payout_on = command.opened_on + timedelta(days=90)
        command = replace(
            command,
            forecast_terms=ForecastTerms(
                payout_schedule_kind=(DepositTerm.PayoutScheduleKind.CUSTOM),
                custom_payout_dates=[custom_payout_on],
                interest_payout_destination=(
                    DepositTerm.PayoutDestination.EXTERNAL
                ),
            ),
            withdrawal_terms=WithdrawalTerms(
                withdrawal_allowed=True,
                minimum_balance=Decimal('50000.00'),
            ),
            top_up_terms=TopUpTerms(top_up_allowed=True),
        )

        new_term = service.renew_matured_deposit(command)

        old_term.refresh_from_db()
        old_rate.refresh_from_db()
        deposit.account.refresh_from_db()
        self.assertFalse(old_term.is_current)
        self.assertTrue(new_term.is_current)
        self.assertEqual(deposit.current_term, new_term)
        self.assertEqual(new_term.opened_on, command.opened_on)
        self.assertEqual(new_term.matures_on, command.matures_on)
        self.assertEqual(new_term.rate_kind, command.rate_kind)
        new_rate = new_term.rate_periods.get()
        self.assertEqual(new_rate.starts_on, command.opened_on)
        self.assertEqual(new_rate.ends_on, command.matures_on)
        self.assertEqual(new_rate.annual_rate, command.annual_rate)
        self.assertEqual(
            list(
                new_term.payout_schedule_dates.values_list(
                    'payout_on',
                    flat=True,
                ),
            ),
            [custom_payout_on],
        )
        self.assertEqual(new_term.interest_forecasts.count(), 2)
        self.assertTrue(new_term.withdrawal_allowed)
        self.assertEqual(new_term.minimum_balance, Decimal('50000.00'))
        self.assertTrue(new_term.top_up_allowed)
        self.assertEqual(old_rate.annual_rate, Decimal('12.00'))
        self.assertEqual(
            list(
                old_term.interest_forecasts.values_list(
                    'payout_on',
                    'amount',
                    'confirmed',
                ),
            ),
            old_forecasts,
        )
        self.assertEqual(
            list(
                DepositPrincipalEvent.objects.filter(
                    deposit=deposit,
                ).values_list('pk', flat=True),
            ),
            principal_event_ids,
        )
        self.assertEqual(deposit.account.balance, balance_before)
        self.assertFalse(Transaction.objects.filter(user=user).exists())
        self.assertFalse(TransferMoneyLog.objects.filter(user=user).exists())
        kpis_after = get_dashboard_month_kpis(user, currency='RUB')
        for field in ('income', 'expenses', 'net_result', 'savings_rate'):
            with self.subTest(field=field):
                self.assertEqual(kpis_after[field], kpis_before[field])

    def test_renew_rejects_overlap_repeat_and_zero_balance(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        overlap_deposit = self._open_matured_deposit(user)
        overlap_command = replace(
            self._renewal_command(user, overlap_deposit),
            opened_on=timezone.localdate(),
        )
        old_term = overlap_deposit.current_term
        backwards_command = replace(
            self._renewal_command(user, overlap_deposit),
            opened_on=old_term.opened_on - timedelta(days=180),
            matures_on=old_term.opened_on - timedelta(days=1),
        )
        invalid_schedule_command = replace(
            self._renewal_command(user, overlap_deposit),
            forecast_terms=ForecastTerms(
                payout_schedule_kind=DepositTerm.PayoutScheduleKind.CUSTOM,
                custom_payout_dates=[old_term.matures_on],
            ),
        )
        zero_deposit = self._open_matured_deposit(user)
        Account.objects.filter(pk=zero_deposit.account.pk).update(
            balance=Decimal(),
        )

        with self.assertRaises(ValidationError):
            service.renew_matured_deposit(overlap_command)
        with self.assertRaises(ValidationError):
            service.renew_matured_deposit(backwards_command)
        with self.assertRaises(ValidationError):
            service.renew_matured_deposit(invalid_schedule_command)
        self.assertEqual(overlap_deposit.terms.count(), 1)

        command = self._renewal_command(user, overlap_deposit)
        service.renew_matured_deposit(command)
        with self.assertRaises(ValidationError):
            service.renew_matured_deposit(command)
        self.assertEqual(overlap_deposit.terms.count(), 2)

        with self.assertRaises(ValidationError):
            service.renew_matured_deposit(
                self._renewal_command(user, zero_deposit),
            )
        self.assertEqual(zero_deposit.terms.count(), 1)

    def test_renew_rolls_back_term_switch_when_forecast_creation_fails(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_matured_deposit(user)
        old_term = deposit.current_term

        with (
            patch.object(
                service.deposit_repository,
                'create_forecast_lines',
                side_effect=RuntimeError('forecast storage failed'),
            ),
            self.assertRaises(RuntimeError),
        ):
            service.renew_matured_deposit(
                self._renewal_command(user, deposit),
            )

        old_term.refresh_from_db()
        self.assertTrue(old_term.is_current)
        self.assertEqual(deposit.terms.count(), 1)


class CloseMaturedDepositServiceTests(TestCase):
    def _open_matured_deposit(
        self,
        user: 'User',
        *,
        matures_on: date | None = None,
    ) -> Deposit:
        service = ApplicationContainer().deposits.deposit_service()
        deposit: Deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад к закрытию',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=timezone.localdate() - timedelta(days=365),
                matures_on=matures_on or timezone.localdate(),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        return deposit

    def test_close_to_owned_account_returns_principal_and_final_interest(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_matured_deposit(user)
        destination = Account.objects.create(
            user=user,
            name_account='Счёт возврата',
            currency='RUB',
            balance=Decimal('1000.00'),
        )

        result = service.close_matured_deposit(
            CloseMaturedDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                destination=(
                    DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
                ),
                destination_account_id=destination.pk,
                principal=Decimal('100000.00'),
                gross=Decimal('12000.00'),
                withholding=Decimal('1560.00'),
                net=Decimal('10440.00'),
                posting_on=timezone.localdate(),
                value_on=timezone.localdate(),
            ),
        )

        deposit.account.refresh_from_db()
        destination.refresh_from_db()
        term = deposit.current_term
        term.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal())
        self.assertIsNotNone(deposit.account.archived_at)
        self.assertFalse(
            Account.objects.available_for_operations()
            .filter(pk=deposit.account.pk)
            .exists(),
        )
        self.assertEqual(destination.balance, Decimal('111440.00'))
        self.assertEqual(term.state, DepositTerm.State.CLOSED)
        self.assertEqual(term.closed_on, timezone.localdate())
        self.assertEqual(
            result.principal_event.type,
            DepositPrincipalEvent.Type.PLANNED_CLOSURE,
        )
        self.assertEqual(result.principal_event.amount, Decimal('100000.00'))
        self.assertTrue(result.interest_event.is_final)
        self.assertEqual(result.interest_event.gross, Decimal('12000.00'))
        self.assertFalse(Transaction.objects.filter(user=user).exists())
        closure_log = TransferMoneyLog.objects.get(user=user)
        self.assertEqual(
            closure_log.deposit_principal_event,
            result.principal_event,
        )
        self.assertEqual(closure_log.from_account, deposit.account)
        self.assertEqual(closure_log.to_account, destination)
        self.assertEqual(closure_log.amount, Decimal('100000.00'))
        self.assertFalse(
            DepositInterestForecast.objects.filter(
                term=term,
                confirmed=False,
            ).exists(),
        )

    def test_close_to_external_recipient_changes_no_other_balance_and_reports(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_matured_deposit(user)
        ordinary_account = Account.objects.create(
            user=user,
            name_account='Обычный счёт',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        command = CloseMaturedDepositCommand(
            user=user,
            deposit_id=deposit.pk,
            destination=DepositCapitalizationEvent.Destination.EXTERNAL,
            destination_account_id=None,
            principal=Decimal('100000.00'),
            gross=Decimal('12000.00'),
            withholding=Decimal('1560.00'),
            net=Decimal('10440.00'),
            posting_on=timezone.localdate(),
            value_on=timezone.localdate(),
        )

        first_result = service.close_matured_deposit(command)
        replay_result = service.close_matured_deposit(command)

        deposit.account.refresh_from_db()
        ordinary_account.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal())
        self.assertEqual(ordinary_account.balance, Decimal('1000.00'))
        self.assertIsNone(first_result.principal_event.destination_account)
        self.assertIsNone(first_result.interest_event.destination_account)
        self.assertEqual(
            replay_result.principal_event.pk,
            first_result.principal_event.pk,
        )
        self.assertEqual(
            replay_result.interest_event.pk,
            first_result.interest_event.pk,
        )
        with self.assertRaises(ValidationError):
            service.close_matured_deposit(
                replace(
                    command,
                    posting_on=timezone.localdate() + timedelta(days=1),
                ),
            )
        kpis = get_dashboard_month_kpis(user, currency='RUB')
        self.assertEqual(kpis['income'], Decimal('12000.00'))
        self.assertEqual(kpis['expenses'], Decimal('1560.00'))
        self.assertEqual(kpis['net_result'], Decimal('10440.00'))
        self.assertFalse(TransferMoneyLog.objects.filter(user=user).exists())
        with self.assertRaises(ValidationError):
            service.confirm_interest_payment(
                CapitalizeInterestCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    gross=Decimal('100.00'),
                    withholding=Decimal(),
                    net=Decimal('100.00'),
                    posting_on=timezone.localdate(),
                    value_on=timezone.localdate(),
                    reason='Недопустимая выплата после закрытия.',
                    destination=(
                        DepositCapitalizationEvent.Destination.EXTERNAL
                    ),
                ),
            )
        self.assertEqual(
            DepositCapitalizationEvent.objects.filter(deposit=deposit).count(),
            1,
        )

    def test_close_rejects_active_term_and_principal_mismatch(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        active_deposit = self._open_matured_deposit(
            user,
            matures_on=timezone.localdate() + timedelta(days=1),
        )
        matured_deposit = self._open_matured_deposit(user)
        invalid_commands = (
            CloseMaturedDepositCommand(
                user=user,
                deposit_id=active_deposit.pk,
                destination=DepositCapitalizationEvent.Destination.EXTERNAL,
                destination_account_id=None,
                principal=Decimal('100000.00'),
                gross=Decimal(),
                withholding=Decimal(),
                net=Decimal(),
                posting_on=timezone.localdate(),
                value_on=timezone.localdate(),
            ),
            CloseMaturedDepositCommand(
                user=user,
                deposit_id=matured_deposit.pk,
                destination=DepositCapitalizationEvent.Destination.EXTERNAL,
                destination_account_id=None,
                principal=Decimal('99999.00'),
                gross=Decimal(),
                withholding=Decimal(),
                net=Decimal(),
                posting_on=timezone.localdate(),
                value_on=timezone.localdate(),
            ),
        )

        for command in invalid_commands:
            with (
                self.subTest(deposit_id=command.deposit_id),
                self.assertRaises(ValidationError),
            ):
                service.close_matured_deposit(command)

        for deposit in (active_deposit, matured_deposit):
            deposit.account.refresh_from_db()
            self.assertEqual(deposit.account.balance, Decimal('100000.00'))
            self.assertIsNone(deposit.account.archived_at)

    def test_close_rejects_foreign_and_wrong_currency_destination(self) -> None:
        user = cast('User', UserFactory())
        other_user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_matured_deposit(user)
        invalid_accounts = (
            Account.objects.create(
                user=other_user,
                name_account='Чужой счёт',
                currency='RUB',
                balance=Decimal(),
            ),
            Account.objects.create(
                user=user,
                name_account='Счёт в долларах',
                currency='USD',
                balance=Decimal(),
            ),
        )

        for account in invalid_accounts:
            with (
                self.subTest(account=account.pk),
                self.assertRaises(ValidationError),
            ):
                service.close_matured_deposit(
                    CloseMaturedDepositCommand(
                        user=user,
                        deposit_id=deposit.pk,
                        destination=(
                            DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
                        ),
                        destination_account_id=account.pk,
                        principal=Decimal('100000.00'),
                        gross=Decimal(),
                        withholding=Decimal(),
                        net=Decimal(),
                        posting_on=timezone.localdate(),
                        value_on=timezone.localdate(),
                    ),
                )

    def test_close_rolls_back_balance_and_events_on_interest_failure(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = self._open_matured_deposit(user)

        with (
            patch.object(
                service.deposit_repository,
                'create_capitalization_event',
                side_effect=RuntimeError('interest storage failed'),
            ),
            self.assertRaises(RuntimeError),
        ):
            service.close_matured_deposit(
                CloseMaturedDepositCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    destination=DepositCapitalizationEvent.Destination.EXTERNAL,
                    destination_account_id=None,
                    principal=Decimal('100000.00'),
                    gross=Decimal('1000.00'),
                    withholding=Decimal(),
                    net=Decimal('1000.00'),
                    posting_on=timezone.localdate(),
                    value_on=timezone.localdate(),
                ),
            )

        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('100000.00'))


class CloseDepositEarlyServiceTests(TestCase):
    def _open_active_deposit(self, user: 'User') -> Deposit:
        today = timezone.localdate()
        service = ApplicationContainer().deposits.deposit_service()
        return cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад для досрочного закрытия',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('100000.00'),
                    opened_on=today - timedelta(days=180),
                    matures_on=today + timedelta(days=180),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                    early_closure_terms=EarlyClosureTerms(
                        annual_rate=Decimal('1.00'),
                        recalculation_scope=(
                            DepositTerm.EarlyClosureRecalculationScope.WHOLE_TERM
                        ),
                    ),
                ),
            ),
        )

    def test_forecast_has_no_financial_effects(self) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_active_deposit(user)
        service = ApplicationContainer().deposits.deposit_service()
        balance_before = deposit.account.balance
        kpis_before = get_dashboard_month_kpis(user, currency='RUB')

        result = service.forecast_early_closure(
            ForecastEarlyClosureCommand(
                user=user,
                deposit_id=deposit.pk,
                closure_on=timezone.localdate(),
            ),
        )

        deposit.account.refresh_from_db()
        self.assertEqual(result.principal, Decimal('100000.00'))
        self.assertIsNotNone(result.gross)
        self.assertFalse(result.is_uncertain)
        self.assertEqual(deposit.account.balance, balance_before)
        self.assertEqual(
            get_dashboard_month_kpis(user, currency='RUB'),
            kpis_before,
        )
        self.assertFalse(Transaction.objects.filter(user=user).exists())

    def test_early_closure_to_own_account_returns_principal_as_transfer(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_active_deposit(user)
        destination = Account.objects.create(
            user=user,
            name_account='Счёт возврата',
            currency='RUB',
            balance=Decimal('0.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()

        result = service.close_deposit_early(
            CloseDepositEarlyCommand(
                user=user,
                deposit_id=deposit.pk,
                destination=(
                    DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
                ),
                destination_account_id=destination.pk,
                principal=Decimal('100000.00'),
                gross=Decimal('500.00'),
                withholding=Decimal('65.00'),
                net=Decimal('435.00'),
                prior_interest_adjustment=Decimal(),
                posting_on=timezone.localdate(),
                value_on=timezone.localdate(),
                closure_reason='Досрочное расторжение по заявлению клиента.',
            ),
        )

        closure_log = TransferMoneyLog.objects.get(user=user)
        self.assertEqual(
            closure_log.deposit_principal_event,
            result.principal_event,
        )
        self.assertEqual(closure_log.from_account, deposit.account)
        self.assertEqual(closure_log.to_account, destination)
        self.assertEqual(closure_log.amount, Decimal('100000.00'))

    def test_early_closure_to_external_recipient_creates_no_transfer(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_active_deposit(user)
        service = ApplicationContainer().deposits.deposit_service()

        service.close_deposit_early(
            CloseDepositEarlyCommand(
                user=user,
                deposit_id=deposit.pk,
                destination=DepositCapitalizationEvent.Destination.EXTERNAL,
                destination_account_id=None,
                principal=Decimal('100000.00'),
                gross=Decimal('500.00'),
                withholding=Decimal('65.00'),
                net=Decimal('435.00'),
                prior_interest_adjustment=Decimal(),
                posting_on=timezone.localdate(),
                value_on=timezone.localdate(),
                closure_reason='Досрочное расторжение по заявлению клиента.',
            ),
        )

        self.assertFalse(TransferMoneyLog.objects.filter(user=user).exists())

    def test_close_preserves_previous_payout_and_counts_adjustment_once(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_active_deposit(user)
        service = ApplicationContainer().deposits.deposit_service()
        previous = service.confirm_interest_payment(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('1000.00'),
                withholding=Decimal('130.00'),
                net=Decimal('870.00'),
                posting_on=timezone.localdate(),
                value_on=timezone.localdate(),
                reason='Промежуточная выплата.',
                destination=(DepositCapitalizationEvent.Destination.EXTERNAL),
            ),
        )

        result = service.close_deposit_early(
            CloseDepositEarlyCommand(
                user=user,
                deposit_id=deposit.pk,
                destination=(DepositCapitalizationEvent.Destination.EXTERNAL),
                destination_account_id=None,
                principal=Decimal('100000.00'),
                gross=Decimal('500.00'),
                withholding=Decimal('65.00'),
                net=Decimal('435.00'),
                prior_interest_adjustment=Decimal('-750.00'),
                posting_on=timezone.localdate(),
                value_on=timezone.localdate(),
                closure_reason='Досрочное расторжение по заявлению клиента.',
            ),
        )

        deposit.account.refresh_from_db()
        deposit.current_term.refresh_from_db()
        previous.refresh_from_db()
        self.assertEqual(
            result.principal_event.type,
            DepositPrincipalEvent.Type.EARLY_CLOSURE,
        )
        self.assertEqual(
            result.principal_event.exception_reason,
            'Досрочное расторжение по заявлению клиента.',
        )
        self.assertEqual(
            result.interest_event.prior_interest_adjustment,
            Decimal('-750.00'),
        )
        self.assertTrue(
            DepositCapitalizationEvent.objects.filter(pk=previous.pk).exists(),
        )
        self.assertEqual(previous.gross, Decimal('1000.00'))
        self.assertEqual(deposit.account.balance, Decimal())
        self.assertTrue(deposit.account.is_archived)
        self.assertEqual(deposit.current_term.state, DepositTerm.State.CLOSED)
        kpis = get_dashboard_month_kpis(user, currency='RUB')
        self.assertEqual(kpis['income'], Decimal('1500.00'))
        self.assertEqual(kpis['expenses'], Decimal('945.00'))
        self.assertEqual(kpis['net_result'], Decimal('555.00'))

        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='principal',
                event_id=result.principal_event.pk,
                reason='Досрочное закрытие отменено банком.',
                reversed_on=timezone.localdate(),
            ),
        )

        reversed_kpis = get_dashboard_month_kpis(user, currency='RUB')
        self.assertEqual(reversed_kpis['income'], Decimal('1750.00'))
        self.assertEqual(reversed_kpis['expenses'], Decimal('880.00'))
        self.assertEqual(reversed_kpis['net_result'], Decimal('870.00'))

    def test_close_rolls_back_when_final_event_storage_fails(self) -> None:
        user = cast('User', UserFactory())
        deposit = self._open_active_deposit(user)
        service = ApplicationContainer().deposits.deposit_service()

        with (
            patch.object(
                service.deposit_repository,
                'create_capitalization_event',
                side_effect=RuntimeError('interest storage failed'),
            ),
            self.assertRaises(RuntimeError),
        ):
            service.close_deposit_early(
                CloseDepositEarlyCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    destination=(
                        DepositCapitalizationEvent.Destination.EXTERNAL
                    ),
                    destination_account_id=None,
                    principal=Decimal('100000.00'),
                    gross=Decimal(),
                    withholding=Decimal(),
                    net=Decimal(),
                    prior_interest_adjustment=Decimal(),
                    posting_on=timezone.localdate(),
                    value_on=timezone.localdate(),
                    closure_reason='Закрытие с проверкой rollback.',
                ),
            )

        deposit.account.refresh_from_db()
        deposit.current_term.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('100000.00'))
        self.assertFalse(deposit.account.is_archived)
        self.assertEqual(deposit.current_term.state, DepositTerm.State.ACTIVE)
        self.assertFalse(
            DepositPrincipalEvent.objects.filter(
                deposit=deposit,
                type=DepositPrincipalEvent.Type.EARLY_CLOSURE,
            ).exists(),
        )


def _withdrawal_test_deposit(
    user: 'User',
    *,
    name: str = 'Вклад с частичным снятием',
    minimum_balance: Decimal = Decimal(),
) -> Deposit:
    service = ApplicationContainer().deposits.deposit_service()
    deposit = cast(
        'Deposit',
        service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name=name,
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        ),
    )
    term = deposit.current_term
    term.withdrawal_allowed = True
    term.minimum_balance = minimum_balance
    term.save(update_fields=['withdrawal_allowed', 'minimum_balance'])
    return deposit


class WithdrawDepositPrincipalServiceTests(TestCase):
    def test_exception_withdrawal_below_minimum_balance_succeeds(
        self,
    ) -> None:
        """Снятие с указанной причиной обходит проверку неснижаемого
        остатка и создаёт событие с exception_reason."""
        user = cast('User', UserFactory())
        destination = Account.objects.create(
            user=user,
            name_account='Получатель',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('0.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = _withdrawal_test_deposit(
            user,
            minimum_balance=Decimal('400.00'),
        )

        command = WithdrawDepositCommand(
            user=user,
            deposit_id=deposit.pk,
            destination_account_id=destination.pk,
            amount=Decimal('450.00'),
            effective_on=date(2026, 6, 1),
            exception_reason='Экстренная выплата по решению клиента.',
        )
        event = service.withdraw_deposit_principal(command)

        deposit.account.refresh_from_db()
        destination.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('50.00'))
        self.assertEqual(destination.balance, Decimal('450.00'))
        self.assertEqual(
            event.exception_reason,
            'Экстренная выплата по решению клиента.',
        )
        self.assertTrue(
            DepositAuditEvent.objects.filter(
                deposit=deposit,
                event_type=DepositAuditEvent.Type.EXCLUSION,
            ).exists(),
        )
        withdrawal_log = TransferMoneyLog.objects.get(user=user)
        self.assertEqual(withdrawal_log.deposit_principal_event, event)
        self.assertEqual(withdrawal_log.from_account, deposit.account)
        self.assertEqual(withdrawal_log.to_account, destination)
        self.assertEqual(withdrawal_log.amount, Decimal('450.00'))

    def test_withdrawal_below_minimum_balance_without_reason_fails(
        self,
    ) -> None:
        """Без exception_reason проверка неснижаемого остатка остаётся
        в силе и блокирует снятие."""
        user = cast('User', UserFactory())
        destination = Account.objects.create(
            user=user,
            name_account='Получатель',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('0.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = _withdrawal_test_deposit(
            user,
            minimum_balance=Decimal('400.00'),
        )

        command = WithdrawDepositCommand(
            user=user,
            deposit_id=deposit.pk,
            destination_account_id=destination.pk,
            amount=Decimal('450.00'),
            effective_on=date(2026, 6, 1),
        )
        with self.assertRaises(ValidationError):
            service.withdraw_deposit_principal(command)

        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('500.00'))

    def test_exception_withdrawal_cannot_go_negative(self) -> None:
        """Даже с exception_reason снятие не может увести баланс
        счёта вклада в отрицательное значение."""
        user = cast('User', UserFactory())
        destination = Account.objects.create(
            user=user,
            name_account='Получатель',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('0.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = _withdrawal_test_deposit(
            user,
            minimum_balance=Decimal('400.00'),
        )

        command = WithdrawDepositCommand(
            user=user,
            deposit_id=deposit.pk,
            destination_account_id=destination.pk,
            amount=Decimal('600.00'),
            effective_on=date(2026, 6, 1),
            exception_reason='Попытка увести в минус.',
        )
        with self.assertRaises(ValidationError):
            service.withdraw_deposit_principal(command)

        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('500.00'))

    def test_withdrawal_recalculates_future_unconfirmed_forecast(
        self,
    ) -> None:
        """Снятие тела вклада пересчитывает будущий непотверждённый
        прогноз выплат процентов в меньшую сторону."""
        user = cast('User', UserFactory())
        destination = Account.objects.create(
            user=user,
            name_account='Получатель',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('0.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = _withdrawal_test_deposit(
            user,
            name='Вклад с будущим прогнозом',
        )
        term = deposit.current_term
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        forecast_before = DepositInterestForecast.objects.get(term=term)

        service.withdraw_deposit_principal(
            WithdrawDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                destination_account_id=destination.pk,
                amount=Decimal('100.00'),
                effective_on=date(2026, 6, 1),
            ),
        )

        forecast_after = DepositInterestForecast.objects.get(term=term)
        self.assertLess(forecast_after.amount, forecast_before.amount)
        self.assertFalse(forecast_after.confirmed)


class WithdrawDepositPrincipalRollbackTransactionTests(TransactionTestCase):
    def test_withdrawal_rolls_back_on_failure_with_real_transactions(
        self,
    ) -> None:
        """При сбое записи события снятия внутри атомарной операции
        полностью откатываются баланс, событие и прогноз — без частичных
        записей."""
        user = cast('User', UserFactory())
        destination = Account.objects.create(
            user=user,
            name_account='Получатель',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('0.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = _withdrawal_test_deposit(
            user,
            name='Вклад с rollback в реальной транзакции',
        )
        term = deposit.current_term
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        forecast_before = DepositInterestForecast.objects.get(
            term=term,
        ).amount

        with (
            patch.object(
                service.deposit_repository,
                'create_principal_event',
                side_effect=RuntimeError('event storage failed'),
            ),
            self.assertRaises(RuntimeError),
        ):
            service.withdraw_deposit_principal(
                WithdrawDepositCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    destination_account_id=destination.pk,
                    amount=Decimal('100.00'),
                    effective_on=date(2026, 6, 1),
                ),
            )

        deposit.account.refresh_from_db()
        destination.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('500.00'))
        self.assertEqual(destination.balance, Decimal('0.00'))
        self.assertFalse(
            DepositPrincipalEvent.objects.filter(
                deposit=deposit,
                type=DepositPrincipalEvent.Type.WITHDRAWAL,
            ).exists(),
        )
        self.assertEqual(
            DepositInterestForecast.objects.get(term=term).amount,
            forecast_before,
        )


class ExternalIdIdempotencyTests(TestCase):
    def test_top_up_with_external_id_is_idempotent(self) -> None:
        user = cast('User', UserFactory())
        source = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с внешним ID',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.save(update_fields=['top_up_allowed'])

        command = TopUpDepositCommand(
            user=user,
            deposit_id=deposit.pk,
            source_account_id=source.pk,
            amount=Decimal('100.00'),
            effective_on=date(2026, 6, 1),
            external_id='bank-txn-001',
        )
        first = service.top_up_deposit_principal(command)
        second = service.top_up_deposit_principal(command)

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(
            DepositPrincipalEvent.objects.filter(
                deposit=deposit,
                type=DepositPrincipalEvent.Type.TOP_UP,
            ).count(),
            1,
        )
        self.assertEqual(
            DepositPrincipalEvent.objects.filter(deposit=deposit).count(),
            2,
        )
        source.refresh_from_db()
        deposit.account.refresh_from_db()
        self.assertEqual(source.balance, Decimal('900.00'))
        self.assertEqual(deposit.account.balance, Decimal('600.00'))
        self.assertEqual(first.external_id, 'bank-txn-001')

    def test_top_up_with_external_id_rejects_mismatch(self) -> None:
        user = cast('User', UserFactory())
        source = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с внешним ID',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.save(update_fields=['top_up_allowed'])

        service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                source_account_id=source.pk,
                amount=Decimal('100.00'),
                effective_on=date(2026, 6, 1),
                external_id='bank-txn-002',
            ),
        )

        with self.assertRaises(ValidationError):
            service.top_up_deposit_principal(
                TopUpDepositCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    source_account_id=source.pk,
                    amount=Decimal('200.00'),
                    effective_on=date(2026, 6, 1),
                    external_id='bank-txn-002',
                ),
            )

    def test_withdrawal_with_external_id_is_idempotent(self) -> None:
        user = cast('User', UserFactory())
        destination = Account.objects.create(
            user=user,
            name_account='Получатель',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('100.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с внешним ID',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.withdrawal_allowed = True
        term.save(update_fields=['withdrawal_allowed'])

        command = WithdrawDepositCommand(
            user=user,
            deposit_id=deposit.pk,
            destination_account_id=destination.pk,
            amount=Decimal('100.00'),
            effective_on=date(2026, 6, 1),
            external_id='wdrw-001',
        )
        first = service.withdraw_deposit_principal(command)
        second = service.withdraw_deposit_principal(command)

        self.assertEqual(first.pk, second.pk)
        deposit.account.refresh_from_db()
        destination.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('400.00'))
        self.assertEqual(destination.balance, Decimal('200.00'))

    def test_interest_payment_with_external_id_is_idempotent(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с внешним ID',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        command = CapitalizeInterestCommand(
            user=user,
            deposit_id=deposit.pk,
            gross=Decimal('100.00'),
            withholding=Decimal('10.00'),
            net=Decimal('90.00'),
            posting_on=date(2026, 7, 1),
            value_on=date(2026, 7, 1),
            reason='Выплата банка.',
            external_id='int-001',
        )
        first = service.confirm_interest_payment(command)
        second = service.confirm_interest_payment(command)

        self.assertEqual(first.pk, second.pk)
        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('590.00'))


class ReconciliationTests(TestCase):
    def test_reconcile_balance_matches_account(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Сверяемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        result = service.reconcile_deposit(deposit.pk, user)
        self.assertEqual(
            result['calculated_balance'],
            Decimal('500.00'),
        )
        self.assertEqual(result['account_balance'], Decimal('500.00'))
        self.assertEqual(result['discrepancy'], Decimal())
        self.assertIsNotNone(result['last_reconciled_at'])

    def test_reconcile_after_capitalization_matches(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Сверяемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        service.confirm_interest_payment(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('100.00'),
                withholding=Decimal('10.00'),
                net=Decimal('90.00'),
                posting_on=date(2026, 7, 1),
                value_on=date(2026, 7, 1),
                reason='Выплата.',
            ),
        )

        result = service.reconcile_deposit(deposit.pk, user)
        self.assertEqual(result['calculated_balance'], Decimal('590.00'))
        self.assertEqual(result['account_balance'], Decimal('590.00'))
        self.assertEqual(result['discrepancy'], Decimal())

    def test_reconcile_after_reversal_matches(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Сверяемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        event = service.confirm_interest_payment(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('100.00'),
                withholding=Decimal('10.00'),
                net=Decimal('90.00'),
                posting_on=date(2026, 7, 1),
                value_on=date(2026, 7, 1),
                reason='Выплата.',
            ),
        )
        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='interest',
                event_id=event.pk,
                reason='Ошибка.',
                reversed_on=date(2026, 7, 2),
            ),
        )

        result = service.reconcile_deposit(deposit.pk, user)
        self.assertEqual(result['calculated_balance'], Decimal('500.00'))
        self.assertEqual(result['account_balance'], Decimal('500.00'))
        self.assertEqual(result['discrepancy'], Decimal())


class AuditEventTests(TestCase):
    def test_renewal_creates_audit_event(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Пролонгируемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2025, 1, 1),
                matures_on=date(2025, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        service.renew_matured_deposit(
            RenewDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('11.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        audit = deposit.audit_events.get()
        self.assertEqual(
            audit.event_type,
            DepositAuditEvent.Type.RENEWAL,
        )

    def test_closure_creates_audit_event(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Закрываемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2025, 1, 1),
                matures_on=date(2025, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        service.close_matured_deposit(
            CloseMaturedDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                destination=(DepositCapitalizationEvent.Destination.EXTERNAL),
                destination_account_id=None,
                principal=Decimal('500.00'),
                gross=Decimal(),
                withholding=Decimal(),
                net=Decimal(),
                posting_on=date(2026, 1, 2),
                value_on=date(2026, 1, 2),
            ),
        )

        audit = deposit.audit_events.filter(
            event_type=DepositAuditEvent.Type.CLOSURE,
        ).first()
        if audit is None:
            self.fail('No closure audit event found')
        self.assertEqual(
            audit.event_type,
            DepositAuditEvent.Type.CLOSURE,
        )

    def test_reversal_creates_audit_event(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Аннулируемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        event = service.confirm_interest_payment(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('100.00'),
                withholding=Decimal('10.00'),
                net=Decimal('90.00'),
                posting_on=date(2026, 7, 1),
                value_on=date(2026, 7, 1),
                reason='Выплата.',
            ),
        )
        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='interest',
                event_id=event.pk,
                reason='Аннулирование.',
                reversed_on=date(2026, 7, 2),
            ),
        )

        audit = deposit.audit_events.filter(
            event_type=DepositAuditEvent.Type.CANCELLATION,
        ).first()
        if audit is None:
            self.fail('No cancellation audit event found')
        self.assertEqual(
            audit.event_type,
            DepositAuditEvent.Type.CANCELLATION,
        )

    def test_exclusion_top_up_creates_audit_event(self) -> None:
        user = cast('User', UserFactory())
        source = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с исключением',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                source_account_id=source.pk,
                amount=Decimal('100.00'),
                effective_on=date(2026, 6, 1),
                exception_reason='Банк принял пополнение вне условий.',
            ),
        )

        audit = deposit.audit_events.filter(
            event_type=DepositAuditEvent.Type.EXCLUSION,
        ).first()
        if audit is None:
            self.fail('No exclusion audit event found')
        self.assertEqual(
            audit.event_type,
            DepositAuditEvent.Type.EXCLUSION,
        )


class ConcurrentRatePeriodTests(TransactionTestCase):
    """Concurrent floating-rate period additions are serialized by term."""

    def setUp(self) -> None:
        super().setUp()
        freeze_today(self)

    def test_concurrent_rate_period_additions_are_serialized(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Конкурентный вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('50000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('10.00'),
                rate_kind=DepositTerm.RateKind.FLOATING,
            ),
        )
        term = deposit.current_term

        errors: list[Exception | None] = [None, None]
        barrier = Barrier(2, timeout=5)

        def add_period(
            starts_on: date,
            rate: Decimal,
            index: int,
        ) -> None:
            svc = ApplicationContainer().deposits.deposit_service()
            try:
                barrier.wait(timeout=3)
                svc.add_floating_rate_period(
                    AddFloatingRatePeriodCommand(
                        user=user,
                        term_id=term.pk,
                        starts_on=starts_on,
                        annual_rate=rate,
                        note=f'конкурентная ставка {index}',
                    ),
                )
            except Exception as exc:
                errors[index] = exc
            finally:
                connections.close_all()

        t1 = Thread(
            target=add_period,
            args=(date(2026, 4, 1), Decimal('12.00'), 0),
        )
        t2 = Thread(
            target=add_period,
            args=(date(2026, 4, 15), Decimal('13.00'), 1),
        )

        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

        successes = sum(1 for error in errors if error is None)
        failures = [error for error in errors if error is not None]

        if successes < 1:
            self.fail(
                'At least one concurrent addition must succeed, '
                f'got errors: {errors}',
            )
        for error in failures:
            if not isinstance(error, ValidationError):
                self.fail(
                    'Rejected concurrent addition must fail with '
                    f'ValidationError, got: {error!r}',
                )

        term.refresh_from_db()
        periods = list(term.rate_periods.order_by('starts_on'))
        for i in range(len(periods) - 1):
            if periods[i].ends_on >= periods[i + 1].starts_on:
                self.fail(
                    f'Overlapping periods detected: '
                    f'{periods[i].starts_on}–{periods[i].ends_on} and '
                    f'{periods[i + 1].starts_on}–{periods[i + 1].ends_on}',
                )


class ConcurrentTopUpTests(TransactionTestCase):
    """Two simultaneous top-ups must both be applied — no lost updates."""

    def test_concurrent_top_ups_sum_without_lost_updates(self) -> None:
        user = cast('User', UserFactory())
        source = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('10000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Конкурентное пополнение',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.save(update_fields=['top_up_allowed'])

        barrier = Barrier(2, timeout=5)
        errors: list[Exception | None] = [None, None]

        def make_top_up(index: int) -> None:
            svc = ApplicationContainer().deposits.deposit_service()
            try:
                barrier.wait(timeout=3)
                svc.top_up_deposit_principal(
                    TopUpDepositCommand(
                        user=user,
                        deposit_id=deposit.pk,
                        source_account_id=source.pk,
                        amount=Decimal('100.00'),
                        effective_on=date(2026, 6, 1),
                        external_id=f'concurrent-top-up-{index}',
                    ),
                )
            except Exception as exc:
                errors[index] = exc
            finally:
                connections.close_all()

        t1 = Thread(target=make_top_up, args=(0,))
        t2 = Thread(target=make_top_up, args=(1,))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

        for error in errors:
            if error is not None:
                self.fail(f'Concurrent top-up failed unexpectedly: {error}')

        deposit.account.refresh_from_db()
        source.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('700.00'))
        self.assertEqual(source.balance, Decimal('9800.00'))
        self.assertEqual(
            DepositPrincipalEvent.objects.filter(
                deposit=deposit,
                type=DepositPrincipalEvent.Type.TOP_UP,
            ).count(),
            2,
        )


class ConcurrentWithdrawalTests(TransactionTestCase):
    """Only one of two concurrent withdrawals may pass the minimum-balance
    check when both would drive the balance below it."""

    def test_concurrent_withdrawals_only_one_passes_minimum_balance(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        destination = Account.objects.create(
            user=user,
            name_account='Получатель',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('0.00'),
        )
        deposit = _withdrawal_test_deposit(
            user,
            name='Вклад с конкурентным снятием',
            minimum_balance=Decimal('400.00'),
        )

        barrier = Barrier(2, timeout=5)
        errors: list[Exception | None] = [None, None]

        def withdraw(index: int) -> None:
            svc = ApplicationContainer().deposits.deposit_service()
            try:
                barrier.wait(timeout=3)
                svc.withdraw_deposit_principal(
                    WithdrawDepositCommand(
                        user=user,
                        deposit_id=deposit.pk,
                        destination_account_id=destination.pk,
                        amount=Decimal('80.00'),
                        effective_on=date(2026, 6, 1),
                        external_id=f'concurrent-withdrawal-{index}',
                    ),
                )
            except Exception as exc:
                errors[index] = exc
            finally:
                connections.close_all()

        t1 = Thread(target=withdraw, args=(0,))
        t2 = Thread(target=withdraw, args=(1,))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

        successes = sum(1 for e in errors if e is None)
        failures = [e for e in errors if e is not None]

        if successes != 1:
            self.fail(
                'Exactly one concurrent withdrawal must pass the '
                f'minimum-balance check, got {successes} successes, '
                f'errors: {errors}',
            )
        for error in failures:
            if not isinstance(error, ValidationError):
                self.fail(
                    'Rejected withdrawal must fail with ValidationError, '
                    f'got: {error!r}',
                )

        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('420.00'))
        self.assertGreaterEqual(
            deposit.account.balance,
            Decimal('400.00'),
        )


class ConcurrentInterestConfirmationTests(TransactionTestCase):
    """Two concurrent confirmations of the same payout (same external_id)
    must never create a duplicate capitalization event."""

    def test_concurrent_duplicate_confirmation_creates_single_event(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с конкурентной выплатой',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        barrier = Barrier(2, timeout=5)
        errors: list[Exception | None] = [None, None]

        def confirm(index: int) -> None:
            svc = ApplicationContainer().deposits.deposit_service()
            try:
                barrier.wait(timeout=3)
                svc.confirm_interest_payment(
                    CapitalizeInterestCommand(
                        user=user,
                        deposit_id=deposit.pk,
                        gross=Decimal('100.00'),
                        withholding=Decimal('10.00'),
                        net=Decimal('90.00'),
                        posting_on=date(2026, 7, 1),
                        value_on=date(2026, 7, 1),
                        reason='Конкурентная выплата.',
                        external_id='concurrent-payout-001',
                    ),
                )
            except Exception as exc:
                errors[index] = exc
            finally:
                connections.close_all()

        t1 = Thread(target=confirm, args=(0,))
        t2 = Thread(target=confirm, args=(1,))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

        for error in errors:
            if error is not None and not isinstance(
                error,
                ValidationError | IntegrityError,
            ):
                self.fail(
                    'Duplicate confirmation must fail idempotently or '
                    f'with a uniqueness violation, got: {error!r}',
                )

        self.assertEqual(
            DepositCapitalizationEvent.objects.filter(
                deposit=deposit,
                external_id='concurrent-payout-001',
            ).count(),
            1,
        )
        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, Decimal('590.00'))


class ConcurrentClosureTests(TransactionTestCase):
    """Only one of two concurrent closure requests for the same matured
    deposit may succeed; the other must fail without double-crediting the
    destination account."""

    def test_concurrent_closure_only_one_succeeds(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад к конкурентному закрытию',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=timezone.localdate() - timedelta(days=365),
                matures_on=timezone.localdate(),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        destination = Account.objects.create(
            user=user,
            name_account='Счёт возврата',
            currency='RUB',
            balance=Decimal('1000.00'),
        )

        barrier = Barrier(2, timeout=5)
        errors: list[Exception | None] = [None, None]
        # Two conflicting closure requests for the same matured deposit:
        # different actual net figures, as would happen if two operators
        # submitted the same closure with mismatched bank confirmations.
        nets = (Decimal('10440.00'), Decimal('10500.00'))

        def close(index: int) -> None:
            svc = ApplicationContainer().deposits.deposit_service()
            try:
                barrier.wait(timeout=3)
                svc.close_matured_deposit(
                    CloseMaturedDepositCommand(
                        user=user,
                        deposit_id=deposit.pk,
                        destination=(
                            DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
                        ),
                        destination_account_id=destination.pk,
                        principal=Decimal('100000.00'),
                        gross=Decimal('12000.00'),
                        withholding=Decimal('1560.00'),
                        net=nets[index],
                        posting_on=timezone.localdate(),
                        value_on=timezone.localdate(),
                    ),
                )
            except Exception as exc:
                errors[index] = exc
            finally:
                connections.close_all()

        t1 = Thread(target=close, args=(0,))
        t2 = Thread(target=close, args=(1,))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

        successes = sum(1 for e in errors if e is None)
        if successes != 1:
            self.fail(
                'Exactly one concurrent closure must succeed, got '
                f'{successes} successes, errors: {errors}',
            )
        for error in errors:
            if error is not None and not isinstance(error, ValidationError):
                self.fail(
                    'Rejected closure must fail with ValidationError, '
                    f'got: {error!r}',
                )

        destination.refresh_from_db()
        self.assertIn(
            destination.balance,
            (Decimal('111440.00'), Decimal('111500.00')),
        )
        self.assertEqual(
            DepositPrincipalEvent.objects.filter(
                deposit=deposit,
                type=DepositPrincipalEvent.Type.PLANNED_CLOSURE,
            ).count(),
            1,
        )


class LockOrderingDeadlockTests(TransactionTestCase):
    """Concurrent calls that touch the same two accounts in opposite
    argument order must not deadlock, because BalanceService always
    locks affected accounts in ascending pk order."""

    def test_reversed_account_order_does_not_deadlock(self) -> None:
        user = cast('User', UserFactory())
        account_a = Account.objects.create(
            user=user,
            name_account='Счёт A',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        account_b = Account.objects.create(
            user=user,
            name_account='Счёт B',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        assert account_a.pk < account_b.pk

        barrier = Barrier(2, timeout=5)
        errors: list[Exception | None] = [None, None]

        def transfer(deltas: dict[int, Decimal], index: int) -> None:
            try:
                barrier.wait(timeout=3)
                balance_service = BalanceService()
                balance_service.apply_account_deltas(deltas)
            except Exception as exc:
                errors[index] = exc
            finally:
                connections.close_all()

        t1 = Thread(
            target=transfer,
            args=(
                {
                    account_a.pk: Decimal('-10.00'),
                    account_b.pk: Decimal('10.00'),
                },
                0,
            ),
        )
        t2 = Thread(
            target=transfer,
            args=(
                {
                    account_b.pk: Decimal('-5.00'),
                    account_a.pk: Decimal('5.00'),
                },
                1,
            ),
        )
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

        for error in errors:
            if error is not None:
                self.fail(f'Unexpected deadlock or error: {error}')

        account_a.refresh_from_db()
        account_b.refresh_from_db()
        self.assertEqual(account_a.balance, Decimal('995.00'))
        self.assertEqual(account_b.balance, Decimal('1005.00'))


class CorrectPayoutScheduleServiceTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        freeze_today(self)

    def _active_deposit(self, user: 'User') -> Deposit:
        service = ApplicationContainer().deposits.deposit_service()
        return cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Легаси-мигрированный вклад',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('75000.00'),
                    opened_on=date(2026, 1, 1),
                    matures_on=date(2026, 12, 31),
                    annual_rate=Decimal('14.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                ),
            ),
        )

    def test_corrects_schedule_and_destination_in_place(self) -> None:
        user = cast('User', UserFactory())
        deposit = self._active_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        result = service.correct_payout_schedule(
            CorrectPayoutScheduleCommand(
                user=user,
                term_id=term.pk,
                payout_schedule_kind=DepositTerm.PayoutScheduleKind.MONTHLY,
                interest_payout_destination='internal_account',
            ),
        )

        self.assertEqual(result.term.pk, term.pk)
        self.assertTrue(result.forecast_recalculated)
        term.refresh_from_db()
        self.assertEqual(
            term.payout_schedule_kind,
            DepositTerm.PayoutScheduleKind.MONTHLY,
        )
        self.assertEqual(
            term.interest_payout_destination,
            'internal_account',
        )
        self.assertEqual(
            DepositTerm.objects.filter(deposit=deposit).count(),
            1,
        )

    def test_correction_is_not_blocked_by_confirmed_interest_events(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        deposit = self._active_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()
        service.confirm_interest_payment(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('100.00'),
                withholding=Decimal('10.00'),
                net=Decimal('90.00'),
                posting_on=date(2026, 6, 1),
                value_on=date(2026, 6, 1),
                reason='Промежуточная выплата.',
            ),
        )

        service.correct_payout_schedule(
            CorrectPayoutScheduleCommand(
                user=user,
                term_id=term.pk,
                payout_schedule_kind=DepositTerm.PayoutScheduleKind.MONTHLY,
                interest_payout_destination='internal_account',
            ),
        )

        term.refresh_from_db()
        self.assertEqual(
            term.payout_schedule_kind,
            DepositTerm.PayoutScheduleKind.MONTHLY,
        )
        self.assertEqual(
            DepositCapitalizationEvent.objects.filter(
                deposit=deposit,
            ).count(),
            1,
        )

    def test_recalculates_only_unconfirmed_forecast_rows(self) -> None:
        user = cast('User', UserFactory())
        deposit = self._active_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()
        service.confirm_interest_payment(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('100.00'),
                withholding=Decimal('10.00'),
                net=Decimal('90.00'),
                posting_on=date(2026, 6, 1),
                value_on=date(2026, 6, 1),
                reason='Промежуточная выплата.',
            ),
        )
        confirmed_forecast_count_before = term.interest_forecasts.filter(
            confirmed=True,
        ).count()

        service.correct_payout_schedule(
            CorrectPayoutScheduleCommand(
                user=user,
                term_id=term.pk,
                payout_schedule_kind=DepositTerm.PayoutScheduleKind.MONTHLY,
                interest_payout_destination='internal_account',
            ),
        )

        confirmed_forecast_count_after = term.interest_forecasts.filter(
            confirmed=True,
        ).count()
        self.assertEqual(
            confirmed_forecast_count_before,
            confirmed_forecast_count_after,
        )
        self.assertTrue(
            term.interest_forecasts.filter(confirmed=False).exists(),
        )

    def test_creates_schedule_correction_audit_event_with_before_after(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        deposit = self._active_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        service.correct_payout_schedule(
            CorrectPayoutScheduleCommand(
                user=user,
                term_id=term.pk,
                payout_schedule_kind=DepositTerm.PayoutScheduleKind.MONTHLY,
                interest_payout_destination='internal_account',
            ),
        )

        audit = deposit.audit_events.get()
        self.assertEqual(
            audit.event_type,
            DepositAuditEvent.Type.SCHEDULE_CORRECTION,
        )
        self.assertIn('В конце срока', audit.description)
        self.assertIn('Ежемесячно', audit.description)
        self.assertIn('Капитализация', audit.description)
        self.assertIn('На собственный счёт', audit.description)

    def test_correction_succeeds_but_reports_stale_forecast_for_custom(
        self,
    ) -> None:
        """Choosing CUSTOM without configured payout dates still saves the
        schedule and audit event — the forecast just can't be rebuilt yet,
        and the caller is told so via `forecast_recalculated`."""
        user = cast('User', UserFactory())
        deposit = self._active_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        result = service.correct_payout_schedule(
            CorrectPayoutScheduleCommand(
                user=user,
                term_id=term.pk,
                payout_schedule_kind=DepositTerm.PayoutScheduleKind.CUSTOM,
                interest_payout_destination='internal_account',
            ),
        )

        self.assertFalse(result.forecast_recalculated)
        term.refresh_from_db()
        self.assertEqual(
            term.payout_schedule_kind,
            DepositTerm.PayoutScheduleKind.CUSTOM,
        )
        self.assertEqual(
            deposit.audit_events.get().event_type,
            DepositAuditEvent.Type.SCHEDULE_CORRECTION,
        )

    def test_rejects_correction_of_matured_term(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Уже завершившийся вклад',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('500.00'),
                    opened_on=date(2025, 1, 1),
                    matures_on=date(2025, 12, 31),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                ),
            ),
        )
        term = deposit.current_term

        with self.assertRaises(ValidationError):
            service.correct_payout_schedule(
                CorrectPayoutScheduleCommand(
                    user=user,
                    term_id=term.pk,
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.MONTHLY
                    ),
                    interest_payout_destination='internal_account',
                ),
            )

    def test_rejects_foreign_term(self) -> None:
        user = cast('User', UserFactory())
        foreign_user = cast('User', UserFactory())
        deposit = self._active_deposit(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.correct_payout_schedule(
                CorrectPayoutScheduleCommand(
                    user=foreign_user,
                    term_id=term.pk,
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.MONTHLY
                    ),
                    interest_payout_destination='internal_account',
                ),
            )


class ReversePrincipalEventOrderTests(TestCase):
    def test_reversal_succeeds_when_all_later_events_are_reversed(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с несколькими событиями',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        opening = deposit.principal_events.get()
        term = deposit.current_term
        term.top_up_allowed = True
        term.save(update_fields=['top_up_allowed'])
        top_up = service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                source_account_id=source_account.pk,
                amount=Decimal('250.00'),
                effective_on=date(2026, 6, 1),
            ),
        )

        with self.assertRaises(ValidationError):
            service.reverse_deposit_event(
                ReverseDepositEventCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    event_kind='principal',
                    event_id=opening.pk,
                    reason='Начальная позиция указана ошибочно.',
                    reversed_on=date(2026, 6, 2),
                ),
            )

        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='principal',
                event_id=top_up.pk,
                reason='Ошибочное пополнение.',
                reversed_on=date(2026, 6, 2),
            ),
        )

        reversal = service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='principal',
                event_id=opening.pk,
                reason='Начальная позиция указана ошибочно.',
                reversed_on=date(2026, 6, 3),
            ),
        )

        self.assertEqual(reversal.reversal_of_id, opening.pk)

    def test_reversal_rejected_when_later_interest_event_is_unreversed(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с процентной выплатой',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        opening = deposit.principal_events.get()
        service.confirm_interest_payment(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('100.00'),
                withholding=Decimal('10.00'),
                net=Decimal('90.00'),
                posting_on=date(2026, 6, 1),
                value_on=date(2026, 6, 1),
                reason='Промежуточная выплата.',
            ),
        )

        with self.assertRaises(ValidationError):
            service.reverse_deposit_event(
                ReverseDepositEventCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    event_kind='principal',
                    event_id=opening.pk,
                    reason='Начальная позиция указана ошибочно.',
                    reversed_on=date(2026, 6, 2),
                ),
            )

    def test_reversal_rejected_when_later_renewal_across_terms_is_unreversed(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Пролонгируемый вклад с ошибкой',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2025, 1, 1),
                matures_on=date(2025, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        opening = deposit.principal_events.get()
        service.renew_matured_deposit(
            RenewDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('11.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        with self.assertRaises(ValidationError):
            service.reverse_deposit_event(
                ReverseDepositEventCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    event_kind='principal',
                    event_id=opening.pk,
                    reason='Начальная позиция указана ошибочно.',
                    reversed_on=date(2025, 1, 2),
                ),
            )


class ForecastCreationAndReversalTests(TestCase):
    """Forecast is built on creation and stays consistent after reversals."""

    def _service(self) -> Any:
        return ApplicationContainer().deposits.deposit_service()

    def _create_deposit(
        self,
        user: 'User',
        *,
        name: str = 'Вклад для прогноза',
        **overrides: Any,
    ) -> Deposit:
        data: dict[str, Any] = {
            'user': user,
            'name': name,
            'bank': _sberbank(),
            'currency': 'RUB',
            'balance': Decimal('100000.00'),
            'opened_on': date(2026, 1, 1),
            'matures_on': date(2026, 12, 31),
            'annual_rate': Decimal('12.00'),
            'rate_kind': DepositTerm.RateKind.FIXED,
        }
        data.update(overrides)
        return cast(
            'Deposit',
            self._service().create_term_deposit(CreateDepositCommand(**data)),
        )

    @staticmethod
    def _forecast_total(term: DepositTerm) -> Decimal:
        return sum(
            (forecast.amount for forecast in term.interest_forecasts.all()),
            Decimal(),
        )

    def test_create_term_deposit_builds_forecast_automatically(self) -> None:
        user = cast('User', UserFactory())
        deposit = self._create_deposit(user)

        self.assertTrue(deposit.current_term.interest_forecasts.exists())

    def test_create_funded_term_deposit_builds_forecast_automatically(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        source = Account.objects.create(
            user=user,
            name_account='Источник',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('100000.00'),
        )

        deposit = self._service().create_funded_term_deposit(
            FundDepositCommand(
                user=user,
                name='Финансируемый вклад',
                bank=_sberbank(),
                currency='RUB',
                amount=Decimal('50000.00'),
                source_account_id=source.pk,
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        self.assertTrue(deposit.current_term.interest_forecasts.exists())

    def test_open_existing_term_deposit_builds_forecast_automatically(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        deposit = self._service().open_existing_term_deposit(
            OpenExistingDepositCommand(
                user=user,
                name='Уже открытый вклад',
                bank=_sberbank(),
                currency='RUB',
                current_balance=Decimal('50000.00'),
                tracking_started_on=date(2026, 1, 1),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        self.assertTrue(deposit.current_term.interest_forecasts.exists())

    def test_recalculation_does_not_duplicate_confirmed_payout_dates(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        deposit = self._create_deposit(
            user,
            forecast_terms=ForecastTerms(
                payout_schedule_kind=(DepositTerm.PayoutScheduleKind.MONTHLY),
            ),
        )
        term = deposit.current_term
        service = self._service()
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        confirmed = term.interest_forecasts.order_by('payout_on').first()
        if confirmed is None:
            self.fail('Forecast must contain at least one line.')
        confirmed.confirmed = True
        confirmed.save(update_fields=['confirmed'])
        dates_before = list(
            term.interest_forecasts.order_by('payout_on').values_list(
                'payout_on',
                flat=True,
            ),
        )

        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )

        dates_after = list(
            term.interest_forecasts.order_by('payout_on').values_list(
                'payout_on',
                flat=True,
            ),
        )
        self.assertEqual(dates_after, dates_before)
        self.assertEqual(len(dates_after), len(set(dates_after)))
        self.assertEqual(dates_after.count(confirmed.payout_on), 1)

    def test_recalculation_ignores_annulled_principal_events(self) -> None:
        user = cast('User', UserFactory())
        service = self._service()
        deposit = self._create_deposit(user, name='Вклад с пополнением')
        term = deposit.current_term
        term.top_up_allowed = True
        term.save(update_fields=['top_up_allowed'])
        source = Account.objects.create(
            user=user,
            name_account='Источник пополнения',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('100000.00'),
        )
        top_up = service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                source_account_id=source.pk,
                amount=Decimal('50000.00'),
                effective_on=date(2026, 3, 1),
            ),
        )
        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='principal',
                event_id=top_up.pk,
                reason='Пополнение проведено ошибочно.',
                reversed_on=date(2026, 4, 1),
            ),
        )
        baseline = self._create_deposit(user, name='Вклад без пополнения')

        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(
                user=user,
                term_id=baseline.current_term.pk,
            ),
        )

        self.assertEqual(
            self._forecast_total(term),
            self._forecast_total(baseline.current_term),
        )

    def test_annulled_interest_payout_frees_forecast_and_ignores_capitalization(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = self._service()
        deposit = self._create_deposit(user, name='Вклад с капитализацией')
        term = deposit.current_term
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        forecast = term.interest_forecasts.get()
        payout = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=forecast.pk,
                gross=Decimal('1000.00'),
                withholding=Decimal('0.00'),
                net=Decimal('1000.00'),
                posting_on=date(2026, 6, 1),
                value_on=date(2026, 6, 1),
                reason='Ошибочная капитализация.',
            ),
        )
        forecast.refresh_from_db()
        self.assertTrue(forecast.confirmed)

        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='interest',
                event_id=payout.pk,
                reason='Выплата проведена дважды.',
                reversed_on=date(2026, 6, 2),
            ),
        )
        forecast.refresh_from_db()
        self.assertFalse(forecast.confirmed)

        baseline = self._create_deposit(user, name='Вклад без капитализации')
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(
                user=user,
                term_id=baseline.current_term.pk,
            ),
        )
        self.assertEqual(
            self._forecast_total(term),
            self._forecast_total(baseline.current_term),
        )

        repeated = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=forecast.pk,
                gross=Decimal('1000.00'),
                withholding=Decimal('0.00'),
                net=Decimal('1000.00'),
                posting_on=date(2026, 6, 3),
                value_on=date(2026, 6, 3),
                reason='Повторное подтверждение.',
            ),
        )
        self.assertEqual(repeated.forecast_id, forecast.pk)


class ForecastPeriodIdentityTests(TestCase):
    def test_two_banked_dates_keep_both_accrual_periods(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с двойным переносом',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.CUSTOM
                    ),
                    custom_payout_dates=[
                        date(2026, 7, 4),
                        date(2026, 7, 5),
                    ],
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.FOLLOWING
                    ),
                ),
            ),
        )
        term = deposit.current_term
        first = term.interest_forecasts.get(
            period_starts_on=date(2026, 1, 1),
            period_ends_on=date(2026, 7, 4),
        )
        second = term.interest_forecasts.get(
            period_starts_on=date(2026, 7, 5),
            period_ends_on=date(2026, 7, 5),
        )
        self.assertEqual(first.payout_on, date(2026, 7, 6))
        self.assertEqual(second.payout_on, date(2026, 7, 6))
        rows_before = term.interest_forecasts.count()

        service.confirm_interest_payment(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=first.pk,
                gross=Decimal('100.00'),
                withholding=Decimal('0.00'),
                net=Decimal('100.00'),
                posting_on=date(2026, 7, 6),
                value_on=date(2026, 7, 6),
                reason='Первая перенесённая выплата.',
            ),
        )
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )

        first.refresh_from_db()
        second = term.interest_forecasts.get(
            period_starts_on=date(2026, 7, 5),
            period_ends_on=date(2026, 7, 5),
        )
        self.assertTrue(first.confirmed)
        self.assertFalse(second.confirmed)
        self.assertEqual(term.interest_forecasts.count(), rows_before)
        self.assertEqual(
            term.interest_forecasts.filter(
                payout_on=date(2026, 7, 6),
            ).count(),
            2,
        )


class ForecastPeriodUniquenessTests(TestCase):
    def test_duplicate_accrual_period_is_rejected_by_db(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с ограничением периода',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('1000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        kwargs = {
            'term': term,
            'payout_on': date(2026, 6, 1),
            'amount': Decimal('10.00'),
            'period_starts_on': date(2026, 5, 1),
            'period_ends_on': date(2026, 5, 31),
        }
        DepositInterestForecast.objects.create(**kwargs)

        with (
            self.assertRaises(IntegrityError),
            transaction.atomic(),
        ):
            DepositInterestForecast.objects.create(**kwargs)


class ConcurrentForecastWriteTests(TransactionTestCase):
    def test_recalculation_waits_for_deposit_lock(self) -> None:
        user = cast('User', UserFactory())
        deposit = (
            ApplicationContainer()
            .deposits.deposit_service()
            .create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад для блокировки прогноза',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('1000.00'),
                    opened_on=date(2026, 1, 1),
                    matures_on=date(2026, 12, 31),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                ),
            )
        )
        term = deposit.current_term
        locked = Event()
        release = Event()
        errors: list[Exception] = []

        def hold_deposit_lock() -> None:
            try:
                with transaction.atomic():
                    Deposit.objects.select_for_update().get(pk=deposit.pk)
                    locked.set()
                    release.wait(timeout=10)
            except Exception as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        def recalculate() -> None:
            try:
                if not locked.wait(timeout=10):
                    errors.append(TimeoutError('Deposit lock was not taken'))
                    return
                ApplicationContainer().deposits.deposit_service().recalculate_forecast(
                    RecalculateInterestForecastCommand(
                        user=user,
                        term_id=term.pk,
                    ),
                )
            except Exception as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        lock_thread = Thread(target=hold_deposit_lock)
        recalc_thread = Thread(target=recalculate)
        lock_thread.start()
        self.assertTrue(locked.wait(timeout=5))
        recalc_thread.start()
        recalc_thread.join(timeout=0.5)
        self.assertTrue(
            recalc_thread.is_alive(),
            'Recalculation must wait for the deposit row lock.',
        )
        release.set()
        lock_thread.join(timeout=10)
        recalc_thread.join(timeout=10)
        self.assertFalse(lock_thread.is_alive())
        self.assertFalse(recalc_thread.is_alive())
        self.assertEqual(errors, [])


class AnnulledCapitalizationForecastTests(TestCase):
    def test_reversals_refresh_later_periods_in_place(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с капитализациями',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.MONTHLY
                    ),
                ),
            ),
        )
        term = deposit.current_term

        def amount_for(period_ends_on: date) -> Decimal:
            return cast(
                'Decimal',
                term.interest_forecasts.get(
                    period_ends_on=period_ends_on,
                ).amount,
            )

        january = term.interest_forecasts.get(
            period_ends_on=date(2026, 2, 1),
        )
        february_before = amount_for(date(2026, 3, 1))
        january_event = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=january.pk,
                gross=Decimal('1000.00'),
                withholding=Decimal('0.00'),
                net=Decimal('1000.00'),
                posting_on=date(2026, 2, 1),
                value_on=date(2026, 2, 1),
                reason='Январская капитализация.',
            ),
        )
        self.assertGreater(amount_for(date(2026, 3, 1)), february_before)

        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='interest',
                event_id=january_event.pk,
                reason='Январская капитализация ошибочна.',
                reversed_on=date(2026, 2, 2),
            ),
        )

        january.refresh_from_db()
        self.assertFalse(january.confirmed)
        self.assertEqual(amount_for(date(2026, 3, 1)), february_before)

        february = term.interest_forecasts.get(
            period_ends_on=date(2026, 3, 1),
        )
        march_before = amount_for(date(2026, 4, 1))
        february_event = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=february.pk,
                gross=Decimal('500.00'),
                withholding=Decimal('0.00'),
                net=Decimal('500.00'),
                posting_on=date(2026, 3, 1),
                value_on=date(2026, 3, 1),
                reason='Февральская капитализация.',
            ),
        )
        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='interest',
                event_id=february_event.pk,
                reason='Февральская капитализация ошибочна.',
                reversed_on=date(2026, 3, 2),
            ),
        )

        february.refresh_from_db()
        self.assertFalse(february.confirmed)
        self.assertEqual(amount_for(date(2026, 4, 1)), march_before)


class ClosureForecastReleaseTests(TestCase):
    def _closed_deposit(self, user: 'User') -> tuple[Deposit, Any, Any]:
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад к закрытию и отмене',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=date(2025, 1, 1),
                matures_on=date(2025, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        forecast = term.interest_forecasts.get()
        service.close_matured_deposit(
            CloseMaturedDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                destination=DepositTerm.PayoutDestination.EXTERNAL,
                destination_account_id=None,
                principal=Decimal('100000.00'),
                gross=Decimal('12000.00'),
                withholding=Decimal('1560.00'),
                net=Decimal('10440.00'),
                posting_on=date(2025, 12, 31),
                value_on=date(2025, 12, 31),
                forecast_id=forecast.pk,
            ),
        )
        closure_event = deposit.principal_events.get(
            type=DepositPrincipalEvent.Type.PLANNED_CLOSURE,
        )
        final_event = deposit.capitalization_events.get(is_final=True)
        return deposit, closure_event, final_event

    def test_closure_reversal_releases_final_forecast(self) -> None:
        user = cast('User', UserFactory())
        deposit, closure_event, final_event = self._closed_deposit(user)
        service = ApplicationContainer().deposits.deposit_service()
        forecast = cast('DepositInterestForecast', final_event.forecast)

        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='principal',
                event_id=closure_event.pk,
                reason='Закрытие проведено ошибочно.',
                reversed_on=date(2026, 1, 1),
            ),
        )

        forecast.refresh_from_db()
        final_event.refresh_from_db()
        self.assertFalse(forecast.confirmed)
        self.assertIsNone(final_event.forecast_id)
        self.assertTrue(
            deposit.capitalization_events.filter(
                reversal_of=final_event,
                forecast=forecast,
            ).exists(),
        )
        self.assertIsNone(deposit.current_term.closed_on)

    def test_separate_final_interest_reversal_is_rejected(self) -> None:
        user = cast('User', UserFactory())
        deposit, _, final_event = self._closed_deposit(user)
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.reverse_deposit_event(
                ReverseDepositEventCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    event_kind='interest',
                    event_id=final_event.pk,
                    reason='Попытка частичного отката.',
                    reversed_on=date(2026, 1, 2),
                ),
            )


class ForecastInputValidationTests(TestCase):
    def _command(self, user: 'User', **overrides: Any) -> CreateDepositCommand:
        values: dict[str, Any] = {
            'user': user,
            'name': 'Вклад с неверным сроком',
            'bank': _sberbank(),
            'currency': 'RUB',
            'balance': Decimal('1000.00'),
            'opened_on': date(2026, 1, 1),
            'matures_on': date(2026, 12, 31),
            'annual_rate': Decimal('12.00'),
            'rate_kind': DepositTerm.RateKind.FIXED,
        }
        values.update(overrides)
        return CreateDepositCommand(**values)

    def test_equal_dates_with_monthly_schedule_fail_before_creation(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.create_term_deposit(
                self._command(
                    user,
                    matures_on=date(2026, 1, 1),
                    forecast_terms=ForecastTerms(
                        payout_schedule_kind=(
                            DepositTerm.PayoutScheduleKind.MONTHLY
                        ),
                    ),
                ),
            )

        self.assertFalse(Deposit.objects.filter(account__user=user).exists())

    def test_custom_date_after_maturity_fails_before_creation(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.create_term_deposit(
                self._command(
                    user,
                    forecast_terms=ForecastTerms(
                        payout_schedule_kind=(
                            DepositTerm.PayoutScheduleKind.CUSTOM
                        ),
                        custom_payout_dates=[date(2027, 1, 1)],
                    ),
                ),
            )

        self.assertFalse(Deposit.objects.filter(account__user=user).exists())


class EarlyClosureAfterReversalTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        freeze_today(self)

    def test_reversed_payout_does_not_start_current_period(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с отменённой выплатой',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                early_closure_terms=EarlyClosureTerms(
                    annual_rate=Decimal('1.00'),
                    recalculation_scope=(
                        DepositTerm.EarlyClosureRecalculationScope.CURRENT_PERIOD
                    ),
                ),
            ),
        )
        payment = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('100.00'),
                withholding=Decimal('0.00'),
                net=Decimal('100.00'),
                posting_on=date(2026, 5, 10),
                value_on=date(2026, 5, 10),
                reason='Выплата за апрель.',
            ),
        )
        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='interest',
                event_id=payment.pk,
                reason='Выплата отменена банком.',
                reversed_on=date(2026, 5, 11),
            ),
        )

        forecast = service.forecast_early_closure(
            ForecastEarlyClosureCommand(
                user=user,
                deposit_id=deposit.pk,
                closure_on=date(2026, 5, 15),
            ),
        )

        expected = forecast_early_closure(
            scope=EarlyClosureRecalculationScope.CURRENT_PERIOD,
            closure_on=date(2026, 5, 15),
            term_opened_on=date(2026, 1, 1),
            current_period_opened_on=date(2026, 1, 1),
            principal=Decimal('100000.00'),
            withdrawn_amount=Decimal('100000.00'),
            annual_rate=Decimal('1.00'),
            day_count_convention=(DepositTerm.DayCountConvention.ACTUAL_ACTUAL),
            accrual_start_included=False,
            accrual_end_included=True,
        )
        self.assertEqual(
            forecast.gross,
            cast('Decimal', expected.gross).quantize(Decimal('0.01')),
        )


class PrecedingPayoutRecalculationTests(TestCase):
    def test_preceding_payout_keeps_period_when_effective_date_is_later(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        source = Account.objects.create(
            user=user,
            name_account='Источник пополнения',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('100000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с переносом назад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 2, 1),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.CUSTOM
                    ),
                    custom_payout_dates=[date(2026, 1, 4)],
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.PRECEDING
                    ),
                ),
                top_up_terms=TopUpTerms(top_up_allowed=True),
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.save(update_fields=['top_up_allowed'])
        forecast = term.interest_forecasts.get(
            period_starts_on=date(2026, 1, 1),
            period_ends_on=date(2026, 1, 4),
        )
        self.assertEqual(forecast.payout_on, date(2026, 1, 2))
        amount_before = forecast.amount

        service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                source_account_id=source.pk,
                amount=Decimal('10000.00'),
                effective_on=date(2026, 1, 3),
            ),
        )

        refreshed = term.interest_forecasts.get(
            period_starts_on=date(2026, 1, 1),
            period_ends_on=date(2026, 1, 4),
        )
        self.assertGreater(refreshed.amount, amount_before)


class PrincipalReversalRecalculationTests(TestCase):
    def test_reversal_recalculates_from_original_effective_date(self) -> None:
        user = cast('User', UserFactory())
        source = Account.objects.create(
            user=user,
            name_account='Источник пополнения',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('100000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()

        def create_deposit(name: str) -> Deposit:
            return cast(
                'Deposit',
                service.create_term_deposit(
                    CreateDepositCommand(
                        user=user,
                        name=name,
                        bank=_sberbank(),
                        currency='RUB',
                        balance=Decimal('100000.00'),
                        opened_on=date(2026, 1, 1),
                        matures_on=date(2026, 6, 1),
                        annual_rate=Decimal('12.00'),
                        rate_kind=DepositTerm.RateKind.FIXED,
                        forecast_terms=ForecastTerms(
                            payout_schedule_kind=(
                                DepositTerm.PayoutScheduleKind.MONTHLY
                            ),
                        ),
                        top_up_terms=TopUpTerms(top_up_allowed=True),
                    ),
                ),
            )

        reversed_deposit = create_deposit('Вклад с отменённым пополнением')
        reversed_term = reversed_deposit.current_term
        reversed_term.top_up_allowed = True
        reversed_term.save(update_fields=['top_up_allowed'])
        baseline = create_deposit('Вклад без пополнения')

        top_up = service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=reversed_deposit.pk,
                source_account_id=source.pk,
                amount=Decimal('10000.00'),
                effective_on=date(2026, 1, 10),
            ),
        )
        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=reversed_deposit.pk,
                event_kind='principal',
                event_id=top_up.pk,
                reason='Пополнение ошибочно.',
                reversed_on=date(2026, 2, 10),
            ),
        )

        reversed_february = reversed_term.interest_forecasts.get(
            period_ends_on=date(2026, 2, 1),
        )
        baseline_february = baseline.current_term.interest_forecasts.get(
            period_ends_on=date(2026, 2, 1),
        )
        self.assertEqual(reversed_february.amount, baseline_february.amount)


class ScheduleCorrectionCoverageTests(TestCase):
    def test_confirmed_month_is_not_covered_by_new_maturity_forecast(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад со сменой графика',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2027, 6, 1),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.MONTHLY
                    ),
                ),
            ),
        )
        term = deposit.current_term
        january = term.interest_forecasts.get(
            period_ends_on=date(2026, 2, 1),
        )
        service.confirm_interest_payment(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=january.pk,
                gross=Decimal('1000.00'),
                withholding=Decimal('0.00'),
                net=Decimal('1000.00'),
                posting_on=date(2026, 2, 1),
                value_on=date(2026, 2, 1),
                reason='Январская выплата.',
                destination=(DepositCapitalizationEvent.Destination.EXTERNAL),
            ),
        )

        service.correct_payout_schedule(
            CorrectPayoutScheduleCommand(
                user=user,
                term_id=term.pk,
                payout_schedule_kind=(DepositTerm.PayoutScheduleKind.MATURITY),
                interest_payout_destination=(
                    DepositTerm.PayoutDestination.CAPITALIZATION
                ),
            ),
        )

        unconfirmed = list(
            term.interest_forecasts.filter(confirmed=False).order_by(
                'period_starts_on',
            ),
        )
        self.assertEqual(len(unconfirmed), 1)
        self.assertEqual(unconfirmed[0].period_starts_on, date(2026, 2, 2))
        self.assertEqual(unconfirmed[0].period_ends_on, date(2027, 6, 1))


class ForecastValidationEdgeTests(TestCase):
    def _command(self, user: 'User', **overrides: Any) -> CreateDepositCommand:
        values: dict[str, Any] = {
            'user': user,
            'name': 'Вклад с граничными сроками',
            'bank': _sberbank(),
            'currency': 'RUB',
            'balance': Decimal('1000.00'),
            'opened_on': date(2026, 1, 1),
            'matures_on': date(2026, 12, 31),
            'annual_rate': Decimal('12.00'),
            'rate_kind': DepositTerm.RateKind.FIXED,
        }
        values.update(overrides)
        return CreateDepositCommand(**values)

    def test_custom_date_before_accrual_date_is_rejected(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.create_term_deposit(
                self._command(
                    user,
                    forecast_terms=ForecastTerms(
                        payout_schedule_kind=(
                            DepositTerm.PayoutScheduleKind.CUSTOM
                        ),
                        custom_payout_dates=[date(2026, 2, 1)],
                        interest_accrual_starts_on=date(2026, 3, 1),
                    ),
                ),
            )

        self.assertFalse(Deposit.objects.filter(account__user=user).exists())

    def test_monthly_term_over_hundred_years_returns_validation_error(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.create_term_deposit(
                self._command(
                    user,
                    matures_on=date(2127, 1, 1),
                    forecast_terms=ForecastTerms(
                        payout_schedule_kind=(
                            DepositTerm.PayoutScheduleKind.MONTHLY
                        ),
                    ),
                ),
            )

        self.assertFalse(Deposit.objects.filter(account__user=user).exists())


class EarlyClosureTermOwnershipTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        freeze_today(self)

    def test_old_term_payout_does_not_start_new_term_current_period(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Пролонгируемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=date(2024, 1, 1),
                matures_on=date(2025, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        old_term = deposit.current_term
        old_forecast = old_term.interest_forecasts.get()
        service.confirm_interest_payment(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=old_forecast.pk,
                gross=Decimal('1000.00'),
                withholding=Decimal('0.00'),
                net=Decimal('1000.00'),
                posting_on=date(2026, 4, 1),
                value_on=date(2026, 4, 1),
                reason='Выплата старого срока.',
                destination=DepositCapitalizationEvent.Destination.EXTERNAL,
            ),
        )
        new_term = service.renew_matured_deposit(
            RenewDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    interest_accrual_starts_on=date(2026, 3, 1),
                ),
                early_closure_terms=EarlyClosureTerms(
                    annual_rate=Decimal('1.00'),
                    recalculation_scope=(
                        DepositTerm.EarlyClosureRecalculationScope.CURRENT_PERIOD
                    ),
                ),
            ),
        )
        self.assertNotEqual(old_term.pk, new_term.pk)

        forecast = service.forecast_early_closure(
            ForecastEarlyClosureCommand(
                user=user,
                deposit_id=deposit.pk,
                closure_on=date(2026, 4, 15),
            ),
        )
        expected = forecast_early_closure(
            scope=EarlyClosureRecalculationScope.CURRENT_PERIOD,
            closure_on=date(2026, 4, 15),
            term_opened_on=date(2026, 3, 1),
            current_period_opened_on=date(2026, 3, 1),
            principal=Decimal('100000.00'),
            withdrawn_amount=Decimal('100000.00'),
            annual_rate=Decimal('1.00'),
            day_count_convention=(DepositTerm.DayCountConvention.ACTUAL_ACTUAL),
            accrual_start_included=False,
            accrual_end_included=True,
        )
        self.assertEqual(
            forecast.gross,
            cast('Decimal', expected.gross).quantize(Decimal('0.01')),
        )


class ConcurrentConfirmationLockTests(TransactionTestCase):
    def test_confirmation_waits_for_deposit_lock(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад для блокировки выплаты',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('1000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        forecast = deposit.current_term.interest_forecasts.get()
        locked = Event()
        release = Event()
        errors: list[Exception] = []

        def hold_deposit_lock() -> None:
            try:
                with transaction.atomic():
                    Deposit.objects.select_for_update().get(pk=deposit.pk)
                    locked.set()
                    release.wait(timeout=10)
            except Exception as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        def confirm() -> None:
            try:
                if not locked.wait(timeout=10):
                    errors.append(TimeoutError('Deposit lock was not taken'))
                    return
                ApplicationContainer().deposits.deposit_service().confirm_interest_payment(
                    CapitalizeInterestCommand(
                        user=user,
                        deposit_id=deposit.pk,
                        forecast_id=forecast.pk,
                        gross=Decimal('100.00'),
                        withholding=Decimal('0.00'),
                        net=Decimal('100.00'),
                        posting_on=date(2026, 6, 1),
                        value_on=date(2026, 6, 1),
                    ),
                )
            except Exception as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        lock_thread = Thread(target=hold_deposit_lock)
        confirm_thread = Thread(target=confirm)
        lock_thread.start()
        self.assertTrue(locked.wait(timeout=5))
        confirm_thread.start()
        confirm_thread.join(timeout=0.5)
        self.assertTrue(
            confirm_thread.is_alive(),
            'Confirmation must wait for the deposit row lock.',
        )
        release.set()
        lock_thread.join(timeout=10)
        confirm_thread.join(timeout=10)
        self.assertFalse(confirm_thread.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(
            DepositCapitalizationEvent.objects.filter(
                deposit=deposit,
            ).exists(),
        )


class ConfirmedPeriodTrimmingTests(TestCase):
    def _monthly_deposit(self, user: 'User') -> tuple[Deposit, Any]:
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с подтверждёнными месяцами',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 6, 1),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.MONTHLY
                    ),
                ),
            ),
        )
        return deposit, service

    def _confirm(
        self,
        deposit: Deposit,
        service: Any,
        *,
        period_ends_on: date,
        value_on: date,
        user: 'User',
    ) -> DepositCapitalizationEvent:
        forecast = deposit.current_term.interest_forecasts.get(
            period_ends_on=period_ends_on,
        )
        return cast(
            'DepositCapitalizationEvent',
            service.confirm_interest_payment(
                CapitalizeInterestCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    forecast_id=forecast.pk,
                    gross=Decimal('1000.00'),
                    withholding=Decimal('0.00'),
                    net=Decimal('1000.00'),
                    posting_on=value_on,
                    value_on=value_on,
                    destination=(
                        DepositCapitalizationEvent.Destination.EXTERNAL
                    ),
                ),
            ),
        )

    def test_only_february_confirmed_keeps_january_forecast(self) -> None:
        user = cast('User', UserFactory())
        deposit, service = self._monthly_deposit(user)
        term = deposit.current_term
        self._confirm(
            deposit,
            service,
            period_ends_on=date(2026, 3, 1),
            value_on=date(2026, 3, 1),
            user=user,
        )

        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )

        january = term.interest_forecasts.get(
            period_starts_on=date(2026, 1, 1),
            period_ends_on=date(2026, 2, 1),
        )
        self.assertFalse(january.confirmed)

    def test_cancelling_january_keeps_its_freed_forecast_row(self) -> None:
        user = cast('User', UserFactory())
        deposit, service = self._monthly_deposit(user)
        term = deposit.current_term
        january_event = self._confirm(
            deposit,
            service,
            period_ends_on=date(2026, 2, 1),
            value_on=date(2026, 2, 1),
            user=user,
        )
        self._confirm(
            deposit,
            service,
            period_ends_on=date(2026, 3, 1),
            value_on=date(2026, 3, 1),
            user=user,
        )

        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='interest',
                event_id=january_event.pk,
                reason='Январская выплата ошибочна.',
                reversed_on=date(2026, 2, 2),
            ),
        )

        january = term.interest_forecasts.get(
            period_starts_on=date(2026, 1, 1),
            period_ends_on=date(2026, 2, 1),
        )
        self.assertFalse(january.confirmed)


class EarlyClosureAccrualStartTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        freeze_today(self)

    def test_payout_before_accrual_date_does_not_start_current_period(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с поздним началом начисления',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    interest_accrual_starts_on=date(2026, 3, 1),
                ),
                early_closure_terms=EarlyClosureTerms(
                    annual_rate=Decimal('1.00'),
                    recalculation_scope=(
                        DepositTerm.EarlyClosureRecalculationScope.CURRENT_PERIOD
                    ),
                ),
            ),
        )
        service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                gross=Decimal('100.00'),
                withholding=Decimal('0.00'),
                net=Decimal('100.00'),
                posting_on=date(2026, 2, 1),
                value_on=date(2026, 2, 1),
                reason='Выплата до начала начисления.',
                destination=DepositCapitalizationEvent.Destination.EXTERNAL,
            ),
        )

        forecast = service.forecast_early_closure(
            ForecastEarlyClosureCommand(
                user=user,
                deposit_id=deposit.pk,
                closure_on=date(2026, 4, 1),
            ),
        )
        expected = forecast_early_closure(
            scope=EarlyClosureRecalculationScope.CURRENT_PERIOD,
            closure_on=date(2026, 4, 1),
            term_opened_on=date(2026, 3, 1),
            current_period_opened_on=date(2026, 3, 1),
            principal=Decimal('100000.00'),
            withdrawn_amount=Decimal('100000.00'),
            annual_rate=Decimal('1.00'),
            day_count_convention=(DepositTerm.DayCountConvention.ACTUAL_ACTUAL),
            accrual_start_included=False,
            accrual_end_included=True,
        )
        self.assertEqual(
            forecast.gross,
            cast('Decimal', expected.gross).quantize(Decimal('0.01')),
        )


class ForecastFragmentBusinessDayTests(TestCase):
    def test_rolled_fragment_uses_business_day_convention(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с переносом фрагмента',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.FOLLOWING
                    ),
                ),
            ),
        )
        term = deposit.current_term
        DepositInterestForecast.objects.create(
            term=term,
            payout_on=date(2026, 3, 2),
            amount=Decimal('100.00'),
            period_starts_on=date(2026, 2, 1),
            period_ends_on=date(2026, 3, 1),
            confirmed=True,
        )

        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )

        january_fragment = term.interest_forecasts.get(
            period_starts_on=date(2026, 1, 1),
            period_ends_on=date(2026, 1, 31),
        )
        self.assertEqual(january_fragment.payout_on, date(2026, 2, 2))
        self.assertTrue(january_fragment.is_date_tentative)


class CorrectForecastAmountServiceTests(TestCase):
    def setUp(self) -> None:
        super().setUp()
        freeze_today(self)

    def _deposit_with_forecast(
        self,
        user: 'User',
    ) -> tuple[Deposit, DepositInterestForecast]:
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад с ручной правкой прогноза',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('100000.00'),
                    opened_on=date(2026, 1, 1),
                    matures_on=date(2026, 12, 31),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                ),
            ),
        )
        term = deposit.current_term
        service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )
        forecast = term.interest_forecasts.get(confirmed=False)
        return deposit, forecast

    def test_user_corrects_unconfirmed_forecast_amount(self) -> None:
        user = cast('User', UserFactory())
        deposit, forecast = self._deposit_with_forecast(user)
        service = ApplicationContainer().deposits.deposit_service()

        corrected = service.correct_forecast_amount(
            CorrectForecastAmountCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=forecast.pk,
                amount=Decimal('6543.21'),
            ),
        )

        self.assertEqual(corrected.amount, Decimal('6543.21'))
        self.assertTrue(corrected.amount_adjusted_manually)
        forecast.refresh_from_db()
        self.assertEqual(forecast.amount, Decimal('6543.21'))
        self.assertFalse(forecast.confirmed)

    def test_correction_is_purely_projective(self) -> None:
        user = cast('User', UserFactory())
        deposit, forecast = self._deposit_with_forecast(user)
        balance_before = deposit.account.balance
        service = ApplicationContainer().deposits.deposit_service()

        service.correct_forecast_amount(
            CorrectForecastAmountCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=forecast.pk,
                amount=Decimal('1.00'),
            ),
        )

        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, balance_before)
        self.assertFalse(Transaction.objects.filter(user=user).exists())

    def test_recalculate_preserves_manual_amount_for_same_period(self) -> None:
        user = cast('User', UserFactory())
        deposit, forecast = self._deposit_with_forecast(user)
        term = deposit.current_term
        service = ApplicationContainer().deposits.deposit_service()
        service.correct_forecast_amount(
            CorrectForecastAmountCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=forecast.pk,
                amount=Decimal('7777.00'),
            ),
        )

        lines = service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )

        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].amount, Decimal('7777.00'))
        self.assertTrue(lines[0].amount_adjusted_manually)

    def test_cannot_correct_confirmed_forecast(self) -> None:
        user = cast('User', UserFactory())
        deposit, forecast = self._deposit_with_forecast(user)
        forecast.confirmed = True
        forecast.save(update_fields=['confirmed'])
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.correct_forecast_amount(
                CorrectForecastAmountCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    forecast_id=forecast.pk,
                    amount=Decimal('100.00'),
                ),
            )

        forecast.refresh_from_db()
        self.assertNotEqual(forecast.amount, Decimal('100.00'))

    def test_cannot_correct_negative_amount(self) -> None:
        user = cast('User', UserFactory())
        deposit, forecast = self._deposit_with_forecast(user)
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.correct_forecast_amount(
                CorrectForecastAmountCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    forecast_id=forecast.pk,
                    amount=Decimal('-1.00'),
                ),
            )

    def test_foreign_user_cannot_correct_forecast(self) -> None:
        owner = cast('User', UserFactory())
        stranger = cast('User', UserFactory())
        deposit, forecast = self._deposit_with_forecast(owner)
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.correct_forecast_amount(
                CorrectForecastAmountCommand(
                    user=stranger,
                    deposit_id=deposit.pk,
                    forecast_id=forecast.pk,
                    amount=Decimal('100.00'),
                ),
            )

    def test_forecast_of_another_deposit_is_rejected(self) -> None:
        user = cast('User', UserFactory())
        deposit, _forecast = self._deposit_with_forecast(user)
        _other_deposit, foreign_forecast = self._deposit_with_forecast(user)
        service = ApplicationContainer().deposits.deposit_service()

        with self.assertRaises(ValidationError):
            service.correct_forecast_amount(
                CorrectForecastAmountCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    forecast_id=foreign_forecast.pk,
                    amount=Decimal('100.00'),
                ),
            )

    def test_rate_change_preserves_manual_amount(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Плавающий вклад с ручной суммой',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('100000.00'),
                    opened_on=date(2026, 1, 1),
                    matures_on=date(2026, 12, 31),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FLOATING,
                ),
            ),
        )
        term = deposit.current_term
        forecast = term.interest_forecasts.get(confirmed=False)
        service.correct_forecast_amount(
            CorrectForecastAmountCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=forecast.pk,
                amount=Decimal('3333.00'),
            ),
        )

        service.add_floating_rate_period(
            AddFloatingRatePeriodCommand(
                user=user,
                term_id=term.pk,
                starts_on=date(2026, 7, 1),
                annual_rate=Decimal('15.00'),
                note='Новая ставка по договору.',
            ),
        )

        preserved = term.interest_forecasts.get(confirmed=False)
        self.assertEqual(preserved.amount, Decimal('3333.00'))
        self.assertTrue(preserved.amount_adjusted_manually)

    def test_top_up_preserves_manual_amount(self) -> None:
        user = cast('User', UserFactory())
        source = Account.objects.create(
            user=user,
            name_account='Счёт для пополнения',
            type_account=ACCOUNT_TYPE_DEBIT,
            currency='RUB',
            balance=Decimal('50000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Пополняемый вклад с ручной суммой',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('100000.00'),
                    opened_on=date(2026, 1, 1),
                    matures_on=date(2026, 12, 31),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                    top_up_terms=TopUpTerms(top_up_allowed=True),
                ),
            ),
        )
        term = deposit.current_term
        forecast = term.interest_forecasts.get(confirmed=False)
        service.correct_forecast_amount(
            CorrectForecastAmountCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=forecast.pk,
                amount=Decimal('4444.00'),
            ),
        )

        service.top_up_deposit_principal(
            TopUpDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                source_account_id=source.pk,
                amount=Decimal('1000.00'),
                effective_on=date(2026, 6, 1),
            ),
        )

        preserved = term.interest_forecasts.get(confirmed=False)
        self.assertEqual(preserved.amount, Decimal('4444.00'))
        self.assertTrue(preserved.amount_adjusted_manually)

    def test_reversal_preserves_manual_amount(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад с ежемесячными выплатами',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('100000.00'),
                    opened_on=date(2026, 1, 1),
                    matures_on=date(2026, 12, 31),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                    forecast_terms=ForecastTerms(
                        payout_schedule_kind=(
                            DepositTerm.PayoutScheduleKind.MONTHLY
                        ),
                    ),
                ),
            ),
        )
        term = deposit.current_term
        forecasts = list(term.interest_forecasts.order_by('payout_on'))
        self.assertGreater(len(forecasts), 1)
        first, last = forecasts[0], forecasts[-1]
        service.correct_forecast_amount(
            CorrectForecastAmountCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=last.pk,
                amount=Decimal('5555.00'),
            ),
        )
        event = service.confirm_interest_payment(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=first.pk,
                gross=first.amount,
                withholding=Decimal(),
                net=first.amount,
                posting_on=first.payout_on,
                value_on=first.payout_on,
            ),
        )

        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='interest',
                event_id=event.pk,
                reason='Банк отменил выплату.',
                reversed_on=first.payout_on,
            ),
        )

        preserved = term.interest_forecasts.get(
            period_starts_on=last.period_starts_on,
            confirmed=False,
        )
        self.assertEqual(preserved.amount, Decimal('5555.00'))
        self.assertTrue(preserved.amount_adjusted_manually)

    def test_period_boundary_change_resets_manual_amount(self) -> None:
        user = cast('User', UserFactory())
        deposit, forecast = self._deposit_with_forecast(user)
        service = ApplicationContainer().deposits.deposit_service()
        term = deposit.current_term
        service.correct_forecast_amount(
            CorrectForecastAmountCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=forecast.pk,
                amount=Decimal('9999.00'),
            ),
        )
        DepositTerm.objects.filter(pk=term.pk).update(
            matures_on=date(2027, 6, 30),
        )

        lines = service.recalculate_forecast(
            RecalculateInterestForecastCommand(user=user, term_id=term.pk),
        )

        self.assertEqual(len(lines), 1)
        self.assertNotEqual(lines[0].amount, Decimal('9999.00'))
        self.assertFalse(lines[0].amount_adjusted_manually)


class CloseMaturedPrecedingServiceTests(TestCase):
    def test_close_accepts_rolled_final_payout_date(self) -> None:
        user = cast('User', UserFactory())
        today = timezone.localdate()
        matures_on = today - timedelta(days=(today.weekday() - 5) % 7)
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад с переносом даты назад',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('100000.00'),
                    opened_on=matures_on - timedelta(days=365),
                    matures_on=matures_on,
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                    forecast_terms=ForecastTerms(
                        business_day_convention=(
                            DepositTerm.BusinessDayConvention.PRECEDING
                        ),
                    ),
                ),
            ),
        )
        term = deposit.current_term
        forecast = term.interest_forecasts.get(confirmed=False)
        self.assertLess(forecast.payout_on, term.matures_on)

        result = service.close_matured_deposit(
            CloseMaturedDepositCommand(
                user=user,
                deposit_id=deposit.pk,
                destination=DepositCapitalizationEvent.Destination.EXTERNAL,
                destination_account_id=None,
                principal=deposit.account.balance,
                gross=forecast.amount,
                withholding=Decimal(),
                net=forecast.amount,
                posting_on=forecast.payout_on,
                value_on=forecast.payout_on,
                forecast_id=forecast.pk,
            ),
        )

        term.refresh_from_db()
        self.assertEqual(term.closed_on, forecast.payout_on)
        self.assertEqual(
            result.interest_event.posting_on,
            forecast.payout_on,
        )


class MonthlyFirstDayAndTopUpServiceTests(TestCase):
    def test_top_ups_respect_accrual_start_included_flag(self) -> None:
        user = cast('User', UserFactory())
        source = Account.objects.create(
            user=user,
            name_account='Счёт списания',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('100000.00'),
        )
        service = ApplicationContainer().deposits.deposit_service()

        for include_start, expected_november in (
            (False, Decimal('3601.64')),
            (True, Decimal('3609.32')),
        ):
            with self.subTest(accrual_start_included=include_start):
                deposit = cast(
                    'Deposit',
                    service.create_term_deposit(
                        CreateDepositCommand(
                            user=user,
                            name=f'Вклад start={include_start}',
                            bank=_sberbank(),
                            currency='RUB',
                            balance=Decimal('300000.00'),
                            opened_on=date(2026, 10, 30),
                            matures_on=date(2027, 1, 29),
                            annual_rate=Decimal('14.00'),
                            rate_kind=DepositTerm.RateKind.FIXED,
                            forecast_terms=ForecastTerms(
                                day_count_convention=(
                                    DepositTerm.DayCountConvention.ACTUAL_ACTUAL
                                ),
                                accrual_start_included=include_start,
                                accrual_end_included=True,
                                payout_schedule_kind=(
                                    DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                                ),
                            ),
                            top_up_terms=TopUpTerms(top_up_allowed=True),
                        ),
                    ),
                )
                service.top_up_deposit_principal(
                    TopUpDepositCommand(
                        user=user,
                        deposit_id=deposit.pk,
                        source_account_id=source.pk,
                        amount=Decimal('10000.00'),
                        effective_on=date(2026, 11, 2),
                    ),
                )
                service.top_up_deposit_principal(
                    TopUpDepositCommand(
                        user=user,
                        deposit_id=deposit.pk,
                        source_account_id=source.pk,
                        amount=Decimal('10000.00'),
                        effective_on=date(2026, 11, 19),
                    ),
                )

                november = deposit.current_term.interest_forecasts.get(
                    period_starts_on=date(2026, 11, 1),
                    period_ends_on=date(2026, 11, 30),
                )
                self.assertEqual(november.payout_on, date(2026, 12, 1))
                self.assertEqual(november.amount, expected_november)


class SkipForecastAndAccrualStartServiceTests(TestCase):
    def test_correct_schedule_updates_accrual_start_and_drops_october(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад с поздним началом начисления',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('300000.00'),
                    opened_on=date(2026, 10, 30),
                    matures_on=date(2027, 1, 29),
                    annual_rate=Decimal('14.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                    forecast_terms=ForecastTerms(
                        payout_schedule_kind=(
                            DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                        ),
                    ),
                ),
            ),
        )
        term = deposit.current_term
        self.assertEqual(term.interest_forecasts.count(), 4)

        service.correct_payout_schedule(
            CorrectPayoutScheduleCommand(
                user=user,
                term_id=term.pk,
                payout_schedule_kind=(
                    DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                ),
                interest_payout_destination=term.interest_payout_destination,
                interest_accrual_starts_on=date(2026, 10, 31),
            ),
        )

        term.refresh_from_db()
        self.assertEqual(term.interest_accrual_starts_on, date(2026, 10, 31))
        payout_dates = list(
            term.interest_forecasts.order_by('payout_on').values_list(
                'payout_on',
                flat=True,
            ),
        )
        self.assertEqual(
            payout_dates,
            [date(2026, 12, 1), date(2027, 1, 1), date(2027, 1, 29)],
        )
        audit = (
            deposit.audit_events.filter(
                event_type=DepositAuditEvent.Type.SCHEDULE_CORRECTION,
            )
            .order_by('-pk')
            .first()
        )
        if audit is None:
            self.fail('Expected a schedule correction audit event')
        self.assertIn('дата открытия', audit.description)
        self.assertIn('31.10.2026', audit.description)

        service.correct_payout_schedule(
            CorrectPayoutScheduleCommand(
                user=user,
                term_id=term.pk,
                payout_schedule_kind=(
                    DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                ),
                interest_payout_destination=term.interest_payout_destination,
                interest_accrual_starts_on=None,
            ),
        )

        clearing_audit = (
            deposit.audit_events.filter(
                event_type=DepositAuditEvent.Type.SCHEDULE_CORRECTION,
            )
            .order_by('-pk')
            .first()
        )
        if clearing_audit is None:
            self.fail('Expected a second schedule correction audit event')
        self.assertIn('31.10.2026', clearing_audit.description)
        self.assertIn('дата открытия', clearing_audit.description)

    def test_correct_schedule_rejects_accrual_start_after_custom_payout(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад с индивидуальным графиком',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('300000.00'),
                    opened_on=date(2026, 10, 30),
                    matures_on=date(2027, 1, 29),
                    annual_rate=Decimal('14.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                    forecast_terms=ForecastTerms(
                        payout_schedule_kind=(
                            DepositTerm.PayoutScheduleKind.CUSTOM
                        ),
                        custom_payout_dates=[date(2026, 11, 5)],
                    ),
                ),
            ),
        )
        term = deposit.current_term
        periods_before = list(
            term.interest_forecasts.order_by('pk').values_list(
                'period_starts_on',
                'period_ends_on',
            ),
        )

        with self.assertRaises(ValidationError):
            service.correct_payout_schedule(
                CorrectPayoutScheduleCommand(
                    user=user,
                    term_id=term.pk,
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.CUSTOM
                    ),
                    interest_payout_destination=(
                        term.interest_payout_destination
                    ),
                    interest_accrual_starts_on=date(2026, 11, 8),
                ),
            )

        term.refresh_from_db()
        self.assertIsNone(term.interest_accrual_starts_on)
        self.assertEqual(
            list(
                term.interest_forecasts.order_by('pk').values_list(
                    'period_starts_on',
                    'period_ends_on',
                ),
            ),
            periods_before,
        )

    def test_confirmed_middle_period_keeps_first_day_and_calendar_payout(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад с подтверждённым периодом',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('300000.00'),
                    opened_on=date(2026, 10, 31),
                    matures_on=date(2027, 1, 29),
                    annual_rate=Decimal('14.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                    forecast_terms=ForecastTerms(
                        payout_schedule_kind=(
                            DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                        ),
                    ),
                ),
            ),
        )
        term = deposit.current_term
        DepositInterestForecast.objects.create(
            term=term,
            payout_on=date(2026, 11, 20),
            amount=Decimal('1000.00'),
            period_starts_on=date(2026, 11, 11),
            period_ends_on=date(2026, 11, 20),
            confirmed=True,
        )

        service.recalculate_forecast(
            RecalculateInterestForecastCommand(
                user=user,
                term_id=term.pk,
            ),
        )

        remainder = term.interest_forecasts.get(
            period_starts_on=date(2026, 11, 1),
            period_ends_on=date(2026, 11, 10),
        )
        self.assertEqual(remainder.payout_on, date(2026, 12, 1))
        self.assertEqual(remainder.amount, Decimal('1150.68'))

    def test_correct_schedule_keeps_unpaid_first_day_of_confirmed_period(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад с подтверждённой первой выплатой',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('300000.00'),
                    opened_on=date(2026, 11, 5),
                    matures_on=date(2027, 3, 1),
                    annual_rate=Decimal('14.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                    forecast_terms=ForecastTerms(
                        payout_schedule_kind=(
                            DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                        ),
                        interest_payout_destination=(
                            DepositTerm.PayoutDestination.EXTERNAL
                        ),
                        interest_accrual_starts_on=date(2026, 11, 10),
                    ),
                ),
            ),
        )
        term = deposit.current_term
        confirmed_period = (date(2026, 11, 10), date(2026, 11, 30))
        first = term.interest_forecasts.get(
            period_starts_on=confirmed_period[0],
            period_ends_on=confirmed_period[1],
        )
        service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=first.pk,
                gross=Decimal('2301.37'),
                withholding=Decimal(0),
                net=Decimal('2301.37'),
                posting_on=date(2026, 12, 1),
                value_on=date(2026, 12, 1),
                destination=DepositCapitalizationEvent.Destination.EXTERNAL,
            ),
        )

        service.recalculate_forecast(
            RecalculateInterestForecastCommand(
                user=user,
                term_id=term.pk,
            ),
        )
        self.assertEqual(
            list(
                term.interest_forecasts.filter(
                    period_ends_on__lte=confirmed_period[1],
                ).values_list(
                    'period_starts_on',
                    'period_ends_on',
                ),
            ),
            [confirmed_period],
        )

        service.correct_payout_schedule(
            CorrectPayoutScheduleCommand(
                user=user,
                term_id=term.pk,
                payout_schedule_kind=(
                    DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                ),
                interest_payout_destination=(
                    DepositTerm.PayoutDestination.EXTERNAL
                ),
                interest_accrual_starts_on=date(2026, 11, 8),
            ),
        )

        remainder = term.interest_forecasts.get(
            period_starts_on=date(2026, 11, 8),
            period_ends_on=date(2026, 11, 10),
        )
        self.assertFalse(remainder.confirmed)
        self.assertEqual(remainder.amount, Decimal('230.14'))

    def test_skipped_forecast_cannot_be_confirmed_as_payment(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад с пропущенной выплатой',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('100000.00'),
                    opened_on=date(2026, 1, 1),
                    matures_on=date(2026, 12, 31),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                ),
            ),
        )
        term = deposit.current_term
        forecast = term.interest_forecasts.get()
        service.set_forecast_skipped(
            SetForecastSkippedCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=forecast.pk,
                skipped=True,
            ),
        )
        balance_before = deposit.account.balance

        with self.assertRaises(ValidationError):
            service.capitalize_interest(
                CapitalizeInterestCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    forecast_id=forecast.pk,
                    gross=Decimal('12000.00'),
                    withholding=Decimal(0),
                    net=Decimal('12000.00'),
                    posting_on=date(2026, 12, 31),
                    value_on=date(2026, 12, 31),
                ),
            )

        self.assertFalse(
            DepositCapitalizationEvent.objects.filter(
                deposit=deposit,
            ).exists(),
        )
        deposit.account.refresh_from_db()
        self.assertEqual(deposit.account.balance, balance_before)

    def test_skipped_final_forecast_cannot_close_deposit(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад к закрытию с пропуском',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('100000.00'),
                    opened_on=timezone.localdate() - timedelta(days=365),
                    matures_on=timezone.localdate(),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                ),
            ),
        )
        term = deposit.current_term
        forecast = term.interest_forecasts.get(
            period_ends_on=term.matures_on,
        )
        service.set_forecast_skipped(
            SetForecastSkippedCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=forecast.pk,
                skipped=True,
            ),
        )
        balance_before = deposit.account.balance

        with self.assertRaises(ValidationError):
            service.close_matured_deposit(
                CloseMaturedDepositCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    destination=DepositCapitalizationEvent.Destination.EXTERNAL,
                    destination_account_id=None,
                    principal=Decimal('100000.00'),
                    gross=Decimal('12000.00'),
                    withholding=Decimal('1560.00'),
                    net=Decimal('10440.00'),
                    posting_on=timezone.localdate(),
                    value_on=timezone.localdate(),
                    forecast_id=forecast.pk,
                ),
            )

        deposit.account.refresh_from_db()
        term.refresh_from_db()
        self.assertEqual(deposit.account.balance, balance_before)
        self.assertNotEqual(term.state, DepositTerm.State.CLOSED)
        self.assertFalse(
            deposit.principal_events.filter(
                type=DepositPrincipalEvent.Type.PLANNED_CLOSURE,
            ).exists(),
        )

    def test_skip_forecast_persists_across_recalculation_and_hides_from_next(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад с пропуском строки',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('300000.00'),
                    opened_on=date(2026, 10, 30),
                    matures_on=date(2027, 1, 29),
                    annual_rate=Decimal('14.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                    forecast_terms=ForecastTerms(
                        payout_schedule_kind=(
                            DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                        ),
                    ),
                ),
            ),
        )
        term = deposit.current_term
        first = term.interest_forecasts.order_by('payout_on').first()
        if first is None:
            self.fail('Expected at least one forecast line')

        updated = service.set_forecast_skipped(
            SetForecastSkippedCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=first.pk,
                skipped=True,
            ),
        )
        self.assertTrue(updated.skipped)

        service.recalculate_forecast(
            RecalculateInterestForecastCommand(
                user=user,
                term_id=term.pk,
            ),
        )
        recalculated_first = term.interest_forecasts.get(
            period_starts_on=first.period_starts_on,
            period_ends_on=first.period_ends_on,
        )
        self.assertTrue(recalculated_first.skipped)

        restored = service.set_forecast_skipped(
            SetForecastSkippedCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=recalculated_first.pk,
                skipped=False,
            ),
        )
        self.assertFalse(restored.skipped)

    def test_cannot_skip_confirmed_forecast(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Подтверждённый прогноз',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('100000.00'),
                    opened_on=date(2026, 1, 1),
                    matures_on=date(2026, 3, 1),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                ),
            ),
        )
        forecast = deposit.current_term.interest_forecasts.get()
        forecast.confirmed = True
        forecast.save(update_fields=['confirmed'])

        with self.assertRaises(ValidationError):
            service.set_forecast_skipped(
                SetForecastSkippedCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    forecast_id=forecast.pk,
                    skipped=True,
                ),
            )

    def test_reversing_confirmed_payout_after_schedule_change_recalculates_all(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = cast(
            'Deposit',
            service.create_term_deposit(
                CreateDepositCommand(
                    user=user,
                    name='Вклад с отменой после смены графика',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('300000.00'),
                    opened_on=date(2026, 10, 31),
                    matures_on=date(2027, 1, 29),
                    annual_rate=Decimal('14.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                    forecast_terms=ForecastTerms(
                        payout_schedule_kind=(
                            DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                        ),
                        interest_payout_destination=(
                            DepositTerm.PayoutDestination.EXTERNAL
                        ),
                    ),
                ),
            ),
        )
        term = deposit.current_term
        november = term.interest_forecasts.get(
            period_starts_on=date(2026, 11, 1),
            period_ends_on=date(2026, 11, 30),
        )
        payout = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                destination=DepositCapitalizationEvent.Destination.EXTERNAL,
                destination_account_id=None,
                gross=november.amount,
                withholding=Decimal('0.00'),
                net=november.amount,
                posting_on=date(2026, 12, 1),
                value_on=date(2026, 12, 1),
                forecast_id=november.pk,
            ),
        )
        service.correct_payout_schedule(
            CorrectPayoutScheduleCommand(
                user=user,
                term_id=term.pk,
                payout_schedule_kind=DepositTerm.PayoutScheduleKind.MATURITY,
                interest_payout_destination=(
                    DepositTerm.PayoutDestination.EXTERNAL
                ),
            ),
        )
        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='interest',
                event_id=payout.pk,
                reason='Ошибка подтверждения.',
                reversed_on=date(2026, 12, 2),
            ),
        )

        remaining = list(term.interest_forecasts.order_by('payout_on'))
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].period_starts_on, date(2026, 10, 31))
        self.assertEqual(remaining[0].period_ends_on, date(2027, 1, 29))


class _RecordingCalendar:
    """Calendar stub recording the warm-up that a service performs."""

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.spans: list[tuple[date, date]] = []
        self.atomic_flags: list[bool] = []

    def is_working_day(self, day: date) -> bool:
        return day.weekday() not in {5, 6}

    def is_complete_on(self, day: date) -> bool:
        return True

    def prepare(self, first_day: date, last_day: date) -> None:
        self.events.append('calendar-prepared')
        self.spans.append((first_day, last_day))
        self.atomic_flags.append(connection.in_atomic_block)


class DepositCalendarPreparationTests(TestCase):
    def test_calendar_is_prepared_before_accounts_are_locked(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        events: list[str] = []
        calendar = _RecordingCalendar(events)
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )
        apply_deltas = BalanceService.apply_account_deltas

        def recording_apply(
            balance_service: BalanceService,
            deltas: dict[int, Decimal],
            *,
            check_funds: bool = True,
        ) -> dict[int, Account]:
            events.append('accounts-locked')
            return apply_deltas(
                balance_service,
                deltas,
                check_funds=check_funds,
            )

        with patch.object(
            BalanceService,
            'apply_account_deltas',
            recording_apply,
        ):
            service.create_funded_term_deposit(
                FundDepositCommand(
                    user=user,
                    name='Вклад с прогревом календаря',
                    bank=_sberbank(),
                    currency='RUB',
                    amount=Decimal('400.00'),
                    source_account_id=source_account.pk,
                    opened_on=date(2026, 3, 1),
                    matures_on=date(2026, 9, 1),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                    forecast_terms=ForecastTerms(
                        business_day_convention=(
                            DepositTerm.BusinessDayConvention.FOLLOWING
                        ),
                    ),
                ),
            )

        self.assertIn('calendar-prepared', events)
        self.assertLess(
            events.index('calendar-prepared'),
            events.index('accounts-locked'),
        )
        self.assertEqual(
            calendar.spans[0],
            (date(2026, 9, 1), date(2026, 9, 11)),
        )

    def test_calendar_is_not_loaded_without_a_business_day_rule(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        calendar = _RecordingCalendar([])
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        service.create_funded_term_deposit(
            FundDepositCommand(
                user=user,
                name='Вклад без переноса дат',
                bank=_sberbank(),
                currency='RUB',
                amount=Decimal('400.00'),
                source_account_id=source_account.pk,
                opened_on=date(2026, 3, 1),
                matures_on=date(2026, 9, 1),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        self.assertEqual(calendar.spans, [])

    def test_maturity_payout_past_the_accrual_limit_warms_its_year(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        calendar = _RecordingCalendar([])
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        service.create_funded_term_deposit(
            FundDepositCommand(
                user=user,
                name='Вклад на два века с выплатой в конце',
                bank=_sberbank(),
                currency='RUB',
                amount=Decimal('400.00'),
                source_account_id=source_account.pk,
                opened_on=date(2000, 1, 1),
                matures_on=date(2200, 1, 1),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.FOLLOWING
                    ),
                ),
            ),
        )

        self.assertEqual(
            calendar.spans,
            [(date(2200, 1, 1), date(2200, 1, 11))],
        )

    def test_span_beyond_the_accrual_limit_is_not_warmed(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        calendar = _RecordingCalendar([])
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        with self.assertRaises(ValidationError):
            service.create_funded_term_deposit(
                FundDepositCommand(
                    user=user,
                    name='Вклад на два века',
                    bank=_sberbank(),
                    currency='RUB',
                    amount=Decimal('400.00'),
                    source_account_id=source_account.pk,
                    opened_on=date(2000, 1, 1),
                    matures_on=date(2200, 1, 1),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                    forecast_terms=ForecastTerms(
                        payout_schedule_kind=(
                            DepositTerm.PayoutScheduleKind.MONTHLY
                        ),
                        business_day_convention=(
                            DepositTerm.BusinessDayConvention.FOLLOWING
                        ),
                    ),
                ),
            )

        self.assertEqual(calendar.spans, [])

    def test_roll_search_never_overflows_at_the_calendar_edges(self) -> None:
        calendar = _RecordingCalendar([])
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        service._prepare_calendar_dates(
            date(9999, 1, 1),
            date(9999, 12, 31),
            DepositTerm.BusinessDayConvention.FOLLOWING,
            DepositTerm.PayoutScheduleKind.MATURITY,
        )
        service._prepare_calendar_dates(
            date.min,
            date(1, 1, 5),
            DepositTerm.BusinessDayConvention.PRECEDING,
            DepositTerm.PayoutScheduleKind.MATURITY,
        )

        self.assertEqual(
            calendar.spans[0],
            (date(9999, 12, 31), date.max),
        )
        self.assertEqual(
            calendar.spans[1],
            (date.min, date(1, 1, 5)),
        )

    def test_calendar_preparation_covers_the_neighbouring_year(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        calendar = _RecordingCalendar([])
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        service.create_funded_term_deposit(
            FundDepositCommand(
                user=user,
                name='Вклад с переносом через Новый год',
                bank=_sberbank(),
                currency='RUB',
                amount=Decimal('400.00'),
                source_account_id=source_account.pk,
                opened_on=date(2026, 1, 5),
                matures_on=date(2026, 3, 5),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.MONTHLY
                    ),
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.PRECEDING
                    ),
                ),
            ),
        )

        self.assertEqual(calendar.spans[0][0], date(2025, 12, 26))
        self.assertEqual(calendar.spans[0][0].year, 2025)


class DepositCalendarTransactionTests(TransactionTestCase):
    def test_calendar_is_prepared_before_the_transaction_opens(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        events: list[str] = []
        calendar = _RecordingCalendar(events)
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        service.create_funded_term_deposit(
            FundDepositCommand(
                user=user,
                name='Вклад с прогревом до транзакции',
                bank=_sberbank(),
                currency='RUB',
                amount=Decimal('400.00'),
                source_account_id=source_account.pk,
                opened_on=date(2026, 3, 1),
                matures_on=date(2026, 9, 1),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.FOLLOWING
                    ),
                ),
            ),
        )

        self.assertTrue(events)
        self.assertFalse(calendar.atomic_flags[0])


class DepositCalendarTermChangeTests(TestCase):
    def test_retries_once_when_the_current_term_changed_after_warm_up(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        created = ApplicationContainer().deposits.deposit_service()
        deposit = created.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Пополняемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.business_day_convention = (
            DepositTerm.BusinessDayConvention.FOLLOWING
        )
        term.save()
        stale_term = DepositTerm(
            opened_on=date(2020, 1, 1),
            matures_on=date(2020, 6, 1),
            business_day_convention=(
                DepositTerm.BusinessDayConvention.FOLLOWING
            ),
        )
        calendar = _RecordingCalendar([])
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        with patch.object(
            DepositRepository,
            'get_current_term_for_preparation',
            side_effect=[stale_term, term],
        ):
            event = service.top_up_deposit_principal(
                TopUpDepositCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    source_account_id=source_account.pk,
                    amount=Decimal('250.00'),
                    effective_on=date(2026, 6, 30),
                ),
            )

        self.assertEqual(len(calendar.spans), 2)
        self.assertEqual(calendar.spans[0][0].year, 2020)
        self.assertEqual(calendar.spans[1][0].year, 2026)
        self.assertEqual(event.deposit_id, deposit.pk)


class DepositCalendarWeekendOnlySwitchTests(TestCase):
    def test_retries_when_the_term_switches_to_a_business_day_rule(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        created = ApplicationContainer().deposits.deposit_service()
        deposit = created.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Пополняемый вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        term = deposit.current_term
        term.top_up_allowed = True
        term.business_day_convention = (
            DepositTerm.BusinessDayConvention.FOLLOWING
        )
        term.save()
        stale_term = DepositTerm(
            opened_on=date(2026, 1, 1),
            matures_on=date(2026, 12, 31),
            business_day_convention=(DepositTerm.BusinessDayConvention.NONE),
        )
        calendar = _RecordingCalendar([])
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        with patch.object(
            DepositRepository,
            'get_current_term_for_preparation',
            side_effect=[stale_term, term],
        ):
            event = service.top_up_deposit_principal(
                TopUpDepositCommand(
                    user=user,
                    deposit_id=deposit.pk,
                    source_account_id=source_account.pk,
                    amount=Decimal('250.00'),
                    effective_on=date(2026, 6, 30),
                ),
            )

        self.assertEqual(
            calendar.spans,
            [(date(2026, 12, 31), date(2027, 1, 10))],
        )
        self.assertEqual(event.deposit_id, deposit.pk)


class DepositCalendarScheduleTests(TransactionTestCase):
    def setUp(self) -> None:
        super().setUp()
        freeze_today(self)

    def test_correction_warms_by_the_new_schedule_outside_the_transaction(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        created = ApplicationContainer().deposits.deposit_service()
        deposit = created.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с выплатой в конце',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.FOLLOWING
                    ),
                ),
            ),
        )
        calendar = _RecordingCalendar([])
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        service.correct_payout_schedule(
            CorrectPayoutScheduleCommand(
                user=user,
                term_id=deposit.current_term.pk,
                payout_schedule_kind=DepositTerm.PayoutScheduleKind.MONTHLY,
                interest_payout_destination=(
                    DepositTerm.PayoutDestination.CAPITALIZATION
                ),
            ),
        )

        self.assertEqual(
            calendar.spans,
            [(date(2026, 1, 1), date(2027, 1, 10))],
        )
        self.assertFalse(calendar.atomic_flags[0])


class DepositCalendarCustomScheduleTests(TestCase):
    def test_custom_schedule_past_the_accrual_limit_warms_its_years(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        calendar = _RecordingCalendar([])
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        service.create_funded_term_deposit(
            FundDepositCommand(
                user=user,
                name='Вклад на два века с ручными выплатами',
                bank=_sberbank(),
                currency='RUB',
                amount=Decimal('400.00'),
                source_account_id=source_account.pk,
                opened_on=date(2000, 1, 1),
                matures_on=date(2200, 1, 1),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.CUSTOM
                    ),
                    custom_payout_dates=[date(2150, 6, 1)],
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.FOLLOWING
                    ),
                ),
            ),
        )

        self.assertEqual(
            calendar.spans,
            [
                (date(2150, 6, 1), date(2150, 6, 11)),
                (date(2200, 1, 1), date(2200, 1, 11)),
            ],
        )


class DepositCalendarConfirmedPayoutTests(TestCase):
    def test_maturity_term_also_warms_the_confirmed_payout_year(self) -> None:
        user = cast('User', UserFactory())
        created = ApplicationContainer().deposits.deposit_service()
        deposit = created.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с подтверждённой выплатой',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2024, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.FOLLOWING
                    ),
                ),
            ),
        )
        term = deposit.current_term
        DepositInterestForecast.objects.create(
            term=term,
            payout_on=date(2025, 1, 31),
            amount=Decimal('100.00'),
            period_starts_on=date(2025, 1, 1),
            period_ends_on=date(2025, 1, 31),
            paid_starts_on=date(2025, 1, 1),
            paid_ends_on=date(2025, 1, 31),
            confirmed=True,
        )
        calendar = _RecordingCalendar([])
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        service.recalculate_forecast(
            RecalculateInterestForecastCommand(
                user=user,
                term_id=term.pk,
            ),
        )

        prepared_years = {
            day.year
            for first_day, last_day in calendar.spans
            for day in (first_day, last_day)
        }
        self.assertIn(2024, prepared_years)
        self.assertIn(2025, prepared_years)
        self.assertIn(2026, prepared_years)


class DepositCalendarAccrualStartTests(TestCase):
    def test_accrual_start_after_a_century_is_warmed(self) -> None:
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account='Debit',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        calendar = _RecordingCalendar([])
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        service.create_funded_term_deposit(
            FundDepositCommand(
                user=user,
                name='Вклад с начислением через сто лет',
                bank=_sberbank(),
                currency='RUB',
                amount=Decimal('400.00'),
                source_account_id=source_account.pk,
                opened_on=date(1925, 1, 1),
                matures_on=date(2026, 6, 1),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                    ),
                    interest_accrual_starts_on=date(2025, 1, 1),
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.FOLLOWING
                    ),
                ),
            ),
        )

        self.assertEqual(
            calendar.spans,
            [(date(2025, 1, 1), date(2026, 6, 11))],
        )


class DepositCalendarCorrectionAccrualStartTests(TransactionTestCase):
    def test_correction_warms_the_year_of_the_new_accrual_start(self) -> None:
        user = cast('User', UserFactory())
        created = ApplicationContainer().deposits.deposit_service()
        deposit = created.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Вклад с началом начисления в феврале',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('500.00'),
                opened_on=date(2024, 1, 1),
                matures_on=date(2028, 6, 1),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                    ),
                    interest_accrual_starts_on=date(2025, 2, 1),
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.PRECEDING
                    ),
                ),
            ),
        )
        calendar = _RecordingCalendar([])
        service = DepositService(
            deposit_repository=DepositRepository(),
            account_repository=AccountRepository(),
            transfer_money_log_repository=TransferMoneyLogRepository(),
            calendar=calendar,
        )

        service.correct_payout_schedule(
            CorrectPayoutScheduleCommand(
                user=user,
                term_id=deposit.current_term.pk,
                payout_schedule_kind=(
                    DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                ),
                interest_payout_destination=(
                    DepositTerm.PayoutDestination.CAPITALIZATION
                ),
                interest_accrual_starts_on=date(2024, 12, 15),
            ),
        )

        self.assertEqual(
            calendar.spans,
            [(date(2024, 12, 5), date(2028, 6, 1))],
        )
        self.assertFalse(calendar.atomic_flags[0])

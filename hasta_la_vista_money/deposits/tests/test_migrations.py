import importlib
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, cast

from django.apps import apps
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from config.containers import ApplicationContainer
from hasta_la_vista_money.deposits.commands import (
    CapitalizeInterestCommand,
    CreateDepositCommand,
    ForecastTerms,
    ReverseDepositEventCommand,
)
from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositCapitalizationEvent,
    DepositInterestForecast,
    DepositRatePeriod,
    DepositTerm,
)
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.users.factories import UserFactory

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User

MIGRATION_MODULE = (
    'hasta_la_vista_money.deposits.migrations.'
    '0020_deposit_forecast_period_identity'
)


def _sberbank() -> Bank:
    bank, _ = Bank.objects.get_or_create(
        code='SBERBANK',
        defaults={'name': 'Сбербанк', 'is_system': True},
    )
    return bank


class LegacyAnnulledForecastMigrationTests(TestCase):
    def test_migration_frees_forecast_for_legacy_annulled_pair(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Легаси-аннулирование',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        forecast = deposit.current_term.interest_forecasts.get()
        original = service.capitalize_interest(
            CapitalizeInterestCommand(
                user=user,
                deposit_id=deposit.pk,
                forecast_id=forecast.pk,
                gross=Decimal('1000.00'),
                withholding=Decimal('0.00'),
                net=Decimal('1000.00'),
                posting_on=date(2026, 6, 1),
                value_on=date(2026, 6, 1),
                reason='Выплата.',
            ),
        )
        service.reverse_deposit_event(
            ReverseDepositEventCommand(
                user=user,
                deposit_id=deposit.pk,
                event_kind='interest',
                event_id=original.pk,
                reason='Ошибочная выплата.',
                reversed_on=date(2026, 6, 2),
            ),
        )
        reversal = deposit.capitalization_events.get(reversal_of=original)

        # Restore the pre-fix state: the annulled original still owns the
        # forecast link, the compensation row has none, and the row is
        # still marked as confirmed.
        DepositCapitalizationEvent._base_manager.filter(
            pk=original.pk,
        ).update(forecast_id=forecast.pk)
        DepositCapitalizationEvent._base_manager.filter(
            pk=reversal.pk,
        ).update(forecast_id=None)
        DepositInterestForecast.objects.filter(pk=forecast.pk).update(
            confirmed=True,
        )

        migration = importlib.import_module(MIGRATION_MODULE)
        migration.free_annulled_forecasts(apps, None)

        forecast.refresh_from_db()
        original.refresh_from_db()
        reversal.refresh_from_db()
        self.assertFalse(forecast.confirmed)
        self.assertIsNone(original.forecast_id)
        self.assertEqual(reversal.forecast_id, forecast.pk)


class ForecastPeriodMigrationExecutorTests(TransactionTestCase):
    migrate_to = [
        ('deposits', '0020_deposit_forecast_period_identity'),
    ]

    def setUp(self) -> None:
        self._prepare_0019_schema()
        self.addCleanup(self._ensure_latest)
        self._create_legacy_data()
        self._migrate(self.migrate_to)

    @staticmethod
    def _prepare_0019_schema() -> None:
        """Emulate the 0019 schema because 0020 is intentionally irreversible.

        The test database is created at the latest schema. Drop the new
        constraints, restore the old capitalization uniqueness constraint and
        old boolean defaults, then mark 0020 unapplied so MigrationExecutor
        performs the real forward PostgreSQL migration below.
        """
        with connection.cursor() as cursor:
            cursor.execute(
                'ALTER TABLE deposits_depositinterestforecast '
                'DROP CONSTRAINT IF EXISTS '
                'deposit_interest_forecast_period_unique',
            )
            cursor.execute(
                'DROP INDEX IF EXISTS one_actual_interest_event_per_forecast',
            )
            cursor.execute(
                'CREATE UNIQUE INDEX '
                'one_actual_interest_event_per_forecast '
                'ON deposits_depositcapitalizationevent (forecast_id) '
                'WHERE forecast_id IS NOT NULL',
            )
            cursor.execute(
                'ALTER TABLE deposits_depositterm '
                'ALTER COLUMN accrual_start_included SET DEFAULT true',
            )
            cursor.execute(
                'ALTER TABLE deposits_depositterm '
                'ALTER COLUMN accrual_end_included SET DEFAULT false',
            )
            cursor.execute(
                'DELETE FROM django_migrations '
                "WHERE app = 'deposits' AND name = "
                "'0020_deposit_forecast_period_identity'",
            )

    @staticmethod
    def _migrate(targets: list[tuple[str, str]]) -> None:
        executor = MigrationExecutor(connection)
        executor.migrate(targets)

    def _ensure_latest(self) -> None:
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        if self.migrate_to[0] not in executor.loader.applied_migrations:
            executor.migrate(self.migrate_to)

    def _create_deposit(
        self,
        user: 'User',
        name: str,
    ) -> tuple[Deposit, DepositTerm]:
        bank = _sberbank()
        account = Account.objects.create_deposit(
            user=user,
            name_account=name,
            bank=bank,
            currency='RUB',
            balance=Decimal('100000.00'),
        )
        deposit = Deposit.objects.create(
            account=account,
            name=name,
            bank=bank,
        )
        term = DepositTerm.objects.create(
            deposit=deposit,
            opened_on=date(2026, 1, 1),
            matures_on=date(2026, 12, 31),
            is_current=True,
            rate_kind=DepositTerm.RateKind.FIXED,
        )
        DepositRatePeriod.objects.create(
            term=term,
            starts_on=date(2026, 1, 1),
            ends_on=date(2026, 12, 31),
            annual_rate=Decimal('12.00'),
        )
        return deposit, term

    def _create_legacy_data(self) -> None:
        self.user = cast('User', UserFactory())
        annulled_deposit, annulled_term = self._create_deposit(
            self.user,
            'Вклад с аннулированной выплатой',
        )
        self.annulled_forecast = DepositInterestForecast.objects.create(
            term=annulled_term,
            payout_on=date(2026, 12, 31),
            amount=Decimal('1000.00'),
            period_starts_on=date(2026, 1, 1),
            period_ends_on=date(2026, 12, 31),
            confirmed=True,
        )
        self.original_event = DepositCapitalizationEvent.objects.create(
            deposit=annulled_deposit,
            forecast=self.annulled_forecast,
            destination=DepositCapitalizationEvent.Destination.CAPITALIZATION,
            gross=Decimal('1000.00'),
            withholding=Decimal('0.00'),
            net=Decimal('1000.00'),
            posting_on=date(2026, 6, 1),
            value_on=date(2026, 6, 1),
        )
        self.reversal_event = DepositCapitalizationEvent.objects.create(
            deposit=annulled_deposit,
            forecast=None,
            destination=DepositCapitalizationEvent.Destination.CAPITALIZATION,
            gross=Decimal('1000.00'),
            withholding=Decimal('0.00'),
            net=Decimal('1000.00'),
            posting_on=date(2026, 6, 2),
            value_on=date(2026, 6, 2),
            reversal_of=self.original_event,
            reversal_reason='Ошибочная выплата.',
        )

        self.duplicate_deposit, duplicate_term = self._create_deposit(
            self.user,
            'Вклад с дублем периода',
        )
        self.duplicate_period = {
            'period_starts_on': date(2026, 1, 1),
            'period_ends_on': date(2026, 6, 1),
        }
        self.duplicate_forecast_a = DepositInterestForecast.objects.create(
            term=duplicate_term,
            payout_on=date(2026, 6, 1),
            amount=Decimal('500.00'),
            confirmed=True,
            **self.duplicate_period,
        )
        self.duplicate_forecast_b = DepositInterestForecast.objects.create(
            term=duplicate_term,
            payout_on=date(2026, 6, 1),
            amount=Decimal('500.00'),
            confirmed=True,
            **self.duplicate_period,
        )
        self.duplicate_event_a = DepositCapitalizationEvent.objects.create(
            deposit=self.duplicate_deposit,
            forecast=self.duplicate_forecast_a,
            destination=DepositCapitalizationEvent.Destination.CAPITALIZATION,
            gross=Decimal('500.00'),
            withholding=Decimal('0.00'),
            net=Decimal('500.00'),
            posting_on=date(2026, 6, 1),
            value_on=date(2026, 6, 1),
        )
        self.duplicate_event_b = DepositCapitalizationEvent.objects.create(
            deposit=self.duplicate_deposit,
            forecast=self.duplicate_forecast_b,
            destination=DepositCapitalizationEvent.Destination.CAPITALIZATION,
            gross=Decimal('500.00'),
            withholding=Decimal('0.00'),
            net=Decimal('500.00'),
            posting_on=date(2026, 6, 1),
            value_on=date(2026, 6, 1),
        )

    def test_forward_migration_repairs_legacy_rows_and_adds_constraints(
        self,
    ) -> None:
        self.annulled_forecast.refresh_from_db()
        self.original_event.refresh_from_db()
        self.reversal_event.refresh_from_db()
        self.assertFalse(self.annulled_forecast.confirmed)
        self.assertIsNone(self.original_event.forecast_id)
        self.assertEqual(
            self.reversal_event.forecast_id,
            self.annulled_forecast.pk,
        )

        duplicates = DepositInterestForecast.objects.filter(
            term=self.duplicate_deposit.current_term,
            **self.duplicate_period,
        )
        self.assertEqual(duplicates.count(), 1)
        self.assertEqual(
            DepositCapitalizationEvent.objects.filter(
                deposit=self.duplicate_deposit,
            ).count(),
            2,
        )
        active_events = DepositCapitalizationEvent.objects.filter(
            deposit=self.duplicate_deposit,
            reversal_of__isnull=True,
            reversal__isnull=True,
        )
        self.assertEqual(
            active_events.exclude(forecast__isnull=True).count(),
            1,
        )

        with (
            self.assertRaises(IntegrityError),
            transaction.atomic(),
        ):
            DepositInterestForecast.objects.create(
                term=self.duplicate_deposit.current_term,
                payout_on=date(2026, 6, 2),
                amount=Decimal('1.00'),
                **self.duplicate_period,
            )


BACKFILL_MIGRATION_MODULE = (
    'hasta_la_vista_money.deposits.migrations.'
    '0024_depositinterestforecast_paid_day_bounds'
)


class ConfirmedPaidDayBoundsMigrationTests(TestCase):
    def test_backfill_records_days_actually_paid_for_legacy_rows(self) -> None:
        user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=user,
                name='Легаси-подтверждение первой выплаты',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('300000.00'),
                opened_on=date(2026, 11, 10),
                matures_on=date(2027, 3, 1),
                annual_rate=Decimal('14.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                    ),
                ),
            ),
        )
        term = deposit.current_term
        forecast = term.interest_forecasts.get(
            period_starts_on=date(2026, 11, 10),
            period_ends_on=date(2026, 11, 30),
        )
        DepositInterestForecast.objects.filter(pk=forecast.pk).update(
            confirmed=True,
        )

        migration = importlib.import_module(BACKFILL_MIGRATION_MODULE)
        migration.backfill_paid_day_bounds(apps, None)

        forecast.refresh_from_db()
        self.assertEqual(forecast.paid_starts_on, date(2026, 11, 11))
        self.assertEqual(forecast.paid_ends_on, date(2026, 11, 30))

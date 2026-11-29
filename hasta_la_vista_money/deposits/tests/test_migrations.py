import importlib
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, cast

from django.apps import apps
from django.test import TestCase

from config.containers import ApplicationContainer
from hasta_la_vista_money.deposits.commands import (
    CapitalizeInterestCommand,
    CreateDepositCommand,
    ReverseDepositEventCommand,
)
from hasta_la_vista_money.deposits.models import (
    DepositCapitalizationEvent,
    DepositInterestForecast,
    DepositTerm,
)
from hasta_la_vista_money.finance_account.models import Bank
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

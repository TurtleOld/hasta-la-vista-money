import importlib
from datetime import date, timedelta
from decimal import Decimal
from typing import ClassVar, cast

from django.apps import apps
from django.test import TestCase
from django.utils import timezone

from hasta_la_vista_money.deposits.models import Deposit, DepositTerm
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User

MIGRATION_MODULE = (
    'hasta_la_vista_money.finance_account.migrations.'
    '0031_archive_accounts_of_closed_deposits'
)


class ClosedDepositAccountArchivingMigrationTests(TestCase):
    """Closed deposits' accounts are archived by the data migration."""

    user: ClassVar[User]
    bank: ClassVar[Bank]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        cls.bank = Bank.objects.create(
            code='MIGRATION-BANK',
            name='Банк миграции',
        )

    def setUp(self) -> None:
        self.migration = importlib.import_module(MIGRATION_MODULE)

    def _deposit(
        self,
        name: str,
        *,
        closed_on: date | None,
        is_current: bool = True,
    ) -> Deposit:
        account = Account.objects.create_deposit(
            user=self.user,
            name_account=name,
            balance=Decimal('0.00'),
            currency='RUB',
            bank=self.bank,
        )
        deposit = Deposit.objects.create(
            account=account,
            name=name,
            bank=self.bank,
        )
        DepositTerm.objects.create(
            deposit=deposit,
            opened_on=date(2025, 1, 1),
            matures_on=date(2025, 12, 31),
            is_current=is_current,
            closed_on=closed_on,
        )
        return deposit

    def _archive_missing_accounts(self) -> None:
        self.migration.archive_accounts_of_closed_deposits(apps, None)

    def test_closed_deposit_account_is_archived(self) -> None:
        closed = self._deposit('Закрытый вклад', closed_on=date(2025, 6, 30))

        self._archive_missing_accounts()

        closed.account.refresh_from_db()
        self.assertIsNotNone(closed.account.archived_at)

    def test_open_deposit_account_stays_active(self) -> None:
        open_deposit = self._deposit('Открытый вклад', closed_on=None)
        closed_old_term = self._deposit(
            'Продлённый вклад',
            closed_on=date(2025, 6, 30),
            is_current=False,
        )

        self._archive_missing_accounts()

        open_deposit.account.refresh_from_db()
        closed_old_term.account.refresh_from_db()
        self.assertIsNone(open_deposit.account.archived_at)
        self.assertIsNone(closed_old_term.account.archived_at)

    def test_already_archived_account_keeps_its_timestamp(self) -> None:
        closed = self._deposit('Закрытый вклад', closed_on=date(2025, 6, 30))
        stamp = timezone.now() - timedelta(days=30)
        Account.objects.filter(pk=closed.account_id).update(archived_at=stamp)

        self._archive_missing_accounts()

        closed.account.refresh_from_db()
        self.assertEqual(closed.account.archived_at, stamp)

    def test_second_run_changes_nothing(self) -> None:
        closed = self._deposit('Закрытый вклад', closed_on=date(2025, 6, 30))

        self._archive_missing_accounts()
        closed.account.refresh_from_db()
        first_stamp = closed.account.archived_at
        self._archive_missing_accounts()

        closed.account.refresh_from_db()
        self.assertEqual(closed.account.archived_at, first_stamp)
        self.assertEqual(
            Account.objects.filter(
                archived_at__isnull=False,
                user=self.user,
            ).count(),
            1,
        )

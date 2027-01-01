"""Statement import stays fast on large files and holds no extra locks."""

import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Thread
from typing import Any, ClassVar, cast
from unittest import mock

from django.db import OperationalError, connections, transaction
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext

from config.containers import ApplicationContainer
from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositPrincipalEvent,
)
from hasta_la_vista_money.finance_account.models import (
    Account,
    Bank,
    TransferMoneyLog,
)
from hasta_la_vista_money.finance_account.services.balance_service import (
    BalanceService,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import (
    BankStatementRow,
    BankStatementUpload,
    User,
)
from hasta_la_vista_money.users.repositories.transfer_matching import (
    find_mirroring_transfers,
)
from hasta_la_vista_money.users.services import (
    bank_statement_import as import_module,
)
from hasta_la_vista_money.users.services.bank_statement import (
    StatementParseResult,
)

WHEN = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
CRASH_AT_CALL = 2


def _row_is_locked(model: Any, pk: int) -> bool:
    """Return whether another connection holds a lock on the row."""
    locked: list[bool] = []

    def probe() -> None:
        try:
            with transaction.atomic():
                model.objects.select_for_update(nowait=True).get(pk=pk)
        except OperationalError:
            locked.append(True)
        else:
            locked.append(False)
        finally:
            connections.close_all()

    thread = Thread(target=probe)
    thread.start()
    thread.join(timeout=10)
    if thread.is_alive():
        raise AssertionError('lock probe did not finish')
    return locked[0]


def _transactions(count: int) -> list[dict[str, Any]]:
    return [
        {
            'date': WHEN + timedelta(minutes=index),
            'amount': Decimal('-100.00'),
            'description': f'Покупка {index}',
            'row_position': index,
        }
        for index in range(count)
    ]


class StatementImportPerformanceTest(TestCase):
    fixtures: ClassVar[list[str]] = ['users.yaml']  # type: ignore[misc]

    user: ClassVar[User]
    account: ClassVar[Account]
    upload: ClassVar[BankStatementUpload]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.get(pk=1)
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Счёт',
            balance=Decimal('10000.00'),
            currency='RUB',
        )
        cls.upload = BankStatementUpload.objects.create(
            user=cls.user,
            account=cls.account,
            pdf_file='statement.pdf',
            celery_task_id='run-1',
        )

    def setUp(self) -> None:
        self.service = (
            ApplicationContainer().users.bank_statement_import_service()
        )

    def test_crash_mid_batch_keeps_counters_consistent(self) -> None:
        transactions = [
            {**row, 'category_name': 'Продукты'} for row in _transactions(25)
        ]
        parse_result = StatementParseResult(
            transactions=transactions,
            bank='synthetic-test',
        )
        real_apply = BalanceService.apply_balance_delta
        applied = 0

        def apply(
            service: BalanceService,
            account: Account,
            delta: Decimal,
            *,
            check_funds: bool = True,
        ) -> Account:
            nonlocal applied
            applied += 1
            if applied == CRASH_AT_CALL:
                raise RuntimeError('batch crashed')
            return real_apply(
                service,
                account,
                delta,
                check_funds=check_funds,
            )

        with (
            mock.patch.object(
                BalanceService,
                'apply_balance_delta',
                new=apply,
            ),
            self.assertRaises(RuntimeError),
        ):
            self.service._process_transactions(
                upload=self.upload,
                transactions=transactions,
                parse_result=parse_result,
                run_id='run-1',
            )

        self.upload.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            Transaction.objects.filter(account=self.account).count(),
            10,
        )
        self.assertEqual(self.account.balance, Decimal('9000.00'))
        self.assertEqual(self.upload.processed_transactions, 10)
        self.assertEqual(self.upload.income_count, 0)
        self.assertEqual(self.upload.expense_count, 10)
        self.assertEqual(self.upload.skipped_count, 0)

        result = self.service._process_transactions(
            upload=self.upload,
            transactions=transactions,
            parse_result=parse_result,
            run_id='run-1',
        )

        self.upload.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(result, (0, 25, 0, 0, False))
        self.assertEqual(
            Transaction.objects.filter(account=self.account).count(),
            25,
        )
        self.assertEqual(self.account.balance, Decimal('7500.00'))
        self.assertEqual(self.upload.processed_transactions, 25)
        self.assertEqual(self.upload.income_count, 0)
        self.assertEqual(self.upload.expense_count, 25)
        self.assertEqual(self.upload.skipped_count, 0)
        self.assertEqual(self.upload.progress, 100)

    def test_local_category_bank_looks_up_each_row_once(self) -> None:
        transactions = _transactions(4)
        parse_result = StatementParseResult(
            transactions=transactions,
            bank='generic',
        )

        with mock.patch.object(
            self.service,
            '_find_exact_observation',
            wraps=self.service._find_exact_observation,
        ) as find_exact:
            self.service._process_transactions(
                upload=self.upload,
                transactions=transactions,
                parse_result=parse_result,
                run_id='run-1',
            )

        self.assertEqual(
            find_exact.call_count,
            len(transactions),
        )

    def test_progress_is_saved_in_batches(self) -> None:
        transactions = _transactions(25)
        parse_result = StatementParseResult(
            transactions=transactions,
            bank='generic',
        )
        saved_progress: list[int] = []
        real_save = BankStatementUpload.save

        def save(
            upload: BankStatementUpload,
            *args: Any,
            **kwargs: Any,
        ) -> None:
            update_fields = kwargs.get('update_fields') or []
            if 'progress' in update_fields:
                saved_progress.append(upload.progress)
            real_save(upload, *args, **kwargs)

        with mock.patch.object(BankStatementUpload, 'save', new=save):
            self.service._process_transactions(
                upload=self.upload,
                transactions=transactions,
                parse_result=parse_result,
                run_id='run-1',
            )

        self.assertEqual(saved_progress, [40, 80, 100])


class MirroringTransferQueryTest(TestCase):
    fixtures: ClassVar[list[str]] = ['users.yaml']  # type: ignore[misc]

    user: ClassVar[User]
    source: ClassVar[Account]
    target: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.get(pk=1)
        cls.source = Account.objects.create(
            user=cls.user,
            name_account='Дебет',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        cls.target = Account.objects.create(
            user=cls.user,
            name_account='Накопительный',
            balance=Decimal('0.00'),
            currency='RUB',
        )
        for minute in (0, 10):
            TransferMoneyLog.objects.create(
                user=cls.user,
                from_account=cls.source,
                to_account=cls.target,
                amount=Decimal('100.00'),
                exchange_date=WHEN + timedelta(minutes=minute),
            )

    def test_accounts_of_mirroring_transfers_load_in_one_query(self) -> None:
        with self.assertNumQueries(1):
            transfers = list(
                find_mirroring_transfers(
                    account=self.source,
                    user=self.user,
                    transaction_type=TransactionType.EXPENSE,
                    amount=Decimal('100.00'),
                    row_date=WHEN.date(),
                ),
            )
            for transfer in transfers:
                source = transfer.from_account
                target = transfer.to_account
                if source is None or target is None:
                    self.fail('transfer lost its account')
                self.assertEqual(source.name_account, 'Дебет')
                self.assertEqual(
                    target.name_account,
                    'Накопительный',
                )

        self.assertEqual(len(transfers), 2)


class MarkupAccountLockTest(TransactionTestCase):
    """Saving markup rows must leave the account lockable by other work."""

    def setUp(self) -> None:
        self.user = cast('User', UserFactory())
        self.account = Account.objects.create(
            user=self.user,
            name_account='Счёт',
            balance=Decimal('10000.00'),
            currency='RUB',
        )
        self.upload = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='statement.pdf',
            celery_task_id='run-1',
        )
        self.service = (
            ApplicationContainer().users.bank_statement_import_service()
        )

    def test_markup_rows_do_not_lock_the_account(self) -> None:
        transactions = _transactions(3)
        parse_result = StatementParseResult(
            transactions=transactions,
            bank='generic',
            requires_markup=True,
        )
        original = import_module._is_unparsed
        observations: list[tuple[bool, bool]] = []

        def probe_once(trans: dict[str, Any]) -> bool:
            if not observations:
                observations.append(
                    (
                        _row_is_locked(
                            BankStatementUpload,
                            self.upload.pk,
                        ),
                        _row_is_locked(Account, self.account.pk),
                    ),
                )
            return original(trans)

        with mock.patch.object(
            import_module,
            '_is_unparsed',
            new=probe_once,
        ):
            stopped = self.service._save_markup_rows(
                self.upload,
                transactions,
                parse_result,
                recognize_known=False,
                run_id='run-1',
            )

        self.assertFalse(stopped)
        self.assertEqual(observations, [(True, False)])
        self.assertEqual(BankStatementRow.objects.count(), 3)


class MarkupLegacyBackfillTest(TransactionTestCase):
    """A markup stamps shared legacy records after its own row pass."""

    def setUp(self) -> None:
        self.user = cast('User', UserFactory())
        self.account = Account.objects.create(
            user=self.user,
            name_account='Счёт',
            balance=Decimal('10000.00'),
            currency='RUB',
        )
        self.upload = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='statement.pdf',
            celery_task_id='run-1',
        )
        self.service = (
            ApplicationContainer().users.bank_statement_import_service()
        )
        category = Category.objects.create(
            user=self.user,
            name='Продукты',
            type=TransactionType.EXPENSE,
        )
        self.first = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=WHEN,
            source_ref='legacy-first',
        )
        self.second = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal('200.00'),
            date=WHEN + timedelta(minutes=1),
            source_ref='legacy-second',
        )

    def test_legacy_backfill_waits_for_the_row_pass(self) -> None:
        transactions = [
            {
                'date': WHEN + timedelta(minutes=1),
                'amount': Decimal('-200.00'),
                'description': 'Второй',
                'source_ref': 'legacy-second',
                'source_ref_strength': 'strong',
                'row_position': 0,
            },
            {
                'date': WHEN,
                'amount': Decimal('-100.00'),
                'description': 'Первый',
                'source_ref': 'legacy-first',
                'source_ref_strength': 'strong',
                'row_position': 1,
            },
        ]
        parse_result = StatementParseResult(
            transactions=transactions,
            bank='synthetic-test',
            requires_markup=True,
        )
        original = self.service._find_exact_observation
        probes: list[tuple[bool, int]] = []

        def probe(*args: Any, **kwargs: Any) -> Any:
            if not probes:
                probes.append(
                    (
                        _row_is_locked(Account, self.account.pk),
                        Transaction.objects.filter(
                            pk__in=(self.first.pk, self.second.pk),
                            source_fingerprint='',
                        ).count(),
                    ),
                )
            return original(*args, **kwargs)

        with mock.patch.object(
            self.service,
            '_find_exact_observation',
            side_effect=probe,
        ):
            stopped = self.service._save_markup_rows(
                self.upload,
                transactions,
                parse_result,
                recognize_known=True,
                run_id='run-1',
            )

        self.assertFalse(stopped)
        self.assertEqual(probes, [(False, 2)])
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertTrue(self.first.source_fingerprint)
        self.assertTrue(self.second.source_fingerprint)
        rows = BankStatementRow.objects.filter(upload=self.upload)
        self.assertEqual(rows.count(), 2)
        self.assertEqual(
            set(rows.values_list('decision', flat=True)),
            {BankStatementRow.Decision.LINKED},
        )


class LegacyBackfillOrderTest(TransactionTestCase):
    """Autoimport and markup stamp legacy movements in one pk order."""

    MOVEMENT_TABLE = 'transactions_transaction'

    def setUp(self) -> None:
        self.user = cast('User', UserFactory())
        self.service = (
            ApplicationContainer().users.bank_statement_import_service()
        )

    def _account(self, name: str) -> Account:
        return Account.objects.create(
            user=self.user,
            name_account=name,
            balance=Decimal('10000.00'),
            currency='RUB',
        )

    def _upload(self, account: Account) -> BankStatementUpload:
        return BankStatementUpload.objects.create(
            user=self.user,
            account=account,
            pdf_file='statement.pdf',
            celery_task_id='run-1',
        )

    def _legacy_pair(
        self,
        account: Account,
    ) -> tuple[Transaction, Transaction]:
        category = Category.objects.create(
            user=self.user,
            name=f'Продукты {account.pk}',
            type=TransactionType.EXPENSE,
        )
        first = Transaction.objects.create(
            user=self.user,
            account=account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=WHEN,
            source_ref='legacy-first',
        )
        second = Transaction.objects.create(
            user=self.user,
            account=account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal('200.00'),
            date=WHEN + timedelta(minutes=1),
            source_ref='legacy-second',
        )
        return first, second

    @staticmethod
    def _reversed_rows() -> list[dict[str, Any]]:
        """Return rows whose legacy movements appear in reverse pk order."""
        return [
            {
                'date': WHEN + timedelta(minutes=1),
                'amount': Decimal('-200.00'),
                'description': 'Второй',
                'source_ref': 'legacy-second',
                'source_ref_strength': 'strong',
                'row_position': 0,
            },
            {
                'date': WHEN,
                'amount': Decimal('-100.00'),
                'description': 'Первый',
                'source_ref': 'legacy-first',
                'source_ref_strength': 'strong',
                'row_position': 1,
            },
        ]

    def _stamped_order(
        self,
        captured: list[dict[str, Any]],
    ) -> list[int]:
        """Return legacy movement pks in the order of their updates."""
        order: list[int] = []
        for query in captured:
            sql = str(query['sql'])
            if not sql.startswith('UPDATE'):
                continue
            if f'"{self.MOVEMENT_TABLE}"' not in sql:
                continue
            match = re.search(r'"id" = (\d+)', sql)
            if match is not None:
                order.append(int(match.group(1)))
        return order

    def test_both_paths_stamp_legacy_movements_in_pk_order(self) -> None:
        autoimport_upload = self._upload(self._account('Автоимпорт'))
        autoimport_first, autoimport_second = self._legacy_pair(
            autoimport_upload.account,
        )
        with CaptureQueriesContext(connections['default']) as imported:
            self.service._process_transactions(
                upload=autoimport_upload,
                transactions=self._reversed_rows(),
                parse_result=StatementParseResult(
                    transactions=self._reversed_rows(),
                    bank='synthetic-test',
                ),
                run_id='run-1',
            )

        markup_upload = self._upload(self._account('Разметка'))
        markup_first, markup_second = self._legacy_pair(
            markup_upload.account,
        )
        with CaptureQueriesContext(connections['default']) as marked_up:
            stopped = self.service._save_markup_rows(
                markup_upload,
                self._reversed_rows(),
                StatementParseResult(
                    transactions=self._reversed_rows(),
                    bank='synthetic-test',
                    requires_markup=True,
                ),
                recognize_known=True,
                run_id='run-1',
            )

        self.assertFalse(stopped)
        imported_order = self._stamped_order(imported.captured_queries)
        markup_order = self._stamped_order(marked_up.captured_queries)
        self.assertEqual(
            imported_order,
            [autoimport_first.pk, autoimport_second.pk],
        )
        self.assertEqual(
            markup_order,
            [markup_first.pk, markup_second.pk],
        )
        autoimport_first.refresh_from_db()
        autoimport_second.refresh_from_db()
        self.assertTrue(autoimport_first.source_fingerprint)
        self.assertTrue(autoimport_second.source_fingerprint)

    def test_autoimport_backfill_does_not_hold_the_account_lock(self) -> None:
        """A legacy stamp must not run under the batch account lock."""
        upload = self._upload(self._account('Без блокировки'))
        first, second = self._legacy_pair(upload.account)
        account_id = upload.account_id
        real = import_module.BankStatementImportService._apply_legacy_backfills
        probes: list[bool] = []

        def stamp(backfills: list[Any]) -> None:
            probes.append(_row_is_locked(Account, account_id))
            real(backfills)

        with mock.patch.object(
            import_module.BankStatementImportService,
            '_apply_legacy_backfills',
            new=staticmethod(stamp),
        ):
            self.service._process_transactions(
                upload=upload,
                transactions=self._reversed_rows(),
                parse_result=StatementParseResult(
                    transactions=self._reversed_rows(),
                    bank='synthetic-test',
                ),
                run_id='run-1',
            )

        self.assertEqual(probes, [False])
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertTrue(first.source_fingerprint)
        self.assertTrue(second.source_fingerprint)


class DepositPrincipalMirrorCandidateTest(TestCase):
    """A statement row mirrors the deposit move it records (ADR-0012)."""

    fixtures: ClassVar[list[str]] = ['users.yaml']  # type: ignore[misc]

    user: ClassVar[User]
    wallet: ClassVar[Account]
    deposit_account: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.get(pk=1)
        cls.wallet = Account.objects.create(
            user=cls.user,
            name_account='Дебет',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        bank, _ = Bank.objects.get_or_create(
            code='SBERBANK',
            defaults={'name': 'Сбербанк', 'is_system': True},
        )
        cls.deposit_account = Account.objects.create_deposit(
            user=cls.user,
            name_account='Вклад',
            bank=bank,
            currency='RUB',
            balance=Decimal('0.00'),
        )
        deposit = Deposit.objects.create(
            account=cls.deposit_account,
            name='Вклад',
            bank=bank,
        )
        funding = DepositPrincipalEvent.objects.create(
            deposit=deposit,
            type=DepositPrincipalEvent.Type.FUNDING,
            amount=Decimal('400.00'),
            effective_on=WHEN.date(),
            source_account=cls.wallet,
        )
        TransferMoneyLog.objects.create(
            user=cls.user,
            from_account=cls.wallet,
            to_account=cls.deposit_account,
            amount=Decimal('400.00'),
            exchange_date=WHEN,
            deposit_principal_event=funding,
        )

    def test_expense_row_on_source_account_offers_the_deposit_transfer(
        self,
    ) -> None:
        transfers = find_mirroring_transfers(
            account=self.wallet,
            user=self.user,
            transaction_type=TransactionType.EXPENSE,
            amount=Decimal('400.00'),
            row_date=WHEN.date(),
        )

        self.assertEqual(len(transfers), 1)
        self.assertEqual(transfers[0].to_account, self.deposit_account)

    def test_income_row_on_deposit_account_offers_the_deposit_transfer(
        self,
    ) -> None:
        transfers = find_mirroring_transfers(
            account=self.deposit_account,
            user=self.user,
            transaction_type=TransactionType.INCOME,
            amount=Decimal('400.00'),
            row_date=WHEN.date(),
        )

        self.assertEqual(len(transfers), 1)
        self.assertEqual(transfers[0].from_account, self.wallet)

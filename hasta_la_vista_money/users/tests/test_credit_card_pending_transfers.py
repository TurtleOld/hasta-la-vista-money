"""Tests for credit-card income ban and unperformed statement repayments."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

import pandas as pd
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.constants import (
    ACCOUNT_TYPE_CREDIT_CARD,
    ACCOUNT_TYPE_DEBIT_CARD,
)
from hasta_la_vista_money.finance_account.models import (
    Account,
    TransferMoneyLog,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import (
    BankStatementDecisionAudit,
    BankStatementRow,
    BankStatementUpload,
    User,
)
from hasta_la_vista_money.users.services.bank_statement import (
    StatementParseResult,
)
from hasta_la_vista_money.users.services.bank_statement_reconciliation import (
    BankStatementReconciliationService,
    InvalidReconciliationDecisionError,
    ReconciliationDecisionConflictError,
    ReconciliationExpiredError,
    StaleStatementCandidateError,
)
from hasta_la_vista_money.users.services.bank_statement_retention import (
    BankStatementRetentionService,
)
from hasta_la_vista_money.users.services.detailed_statistics import (
    StatisticsFilters,
    get_user_detailed_statistics,
)
from hasta_la_vista_money.users.tasks import process_bank_statement_task

SBERBANK_FIXTURE = Path(__file__).parent / 'fixtures' / 'sberbank_statement.pdf'


class CreditCardStatementBaseTest(TestCase):
    """Shared setup for credit-card statement tests."""

    user: ClassVar[User]
    card: ClassVar[Account]
    debit: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='cardowner',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.card = Account.objects.create(
            user=cls.user,
            name_account='Кредитка',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance=Decimal('1000.00'),
            limit_credit=Decimal('100000.00'),
            currency='RUB',
        )
        cls.debit = Account.objects.create(
            user=cls.user,
            name_account='Дебет',
            type_account=ACCOUNT_TYPE_DEBIT_CARD,
            balance=Decimal('1000.00'),
            currency='RUB',
        )

    def setUp(self) -> None:
        cache.clear()
        self.service = BankStatementReconciliationService()
        self.link_service = (
            ApplicationContainer().users.statement_row_link_service()
        )

    def tearDown(self) -> None:
        cache.clear()
        super().tearDown()

    @classmethod
    def _create_upload(
        cls,
        account: Account | None = None,
    ) -> BankStatementUpload:
        return BankStatementUpload.objects.create(
            user=cls.user,
            account=account or cls.card,
            pdf_file=SimpleUploadedFile(
                'pending.pdf',
                b'%PDF-1.4 mock pdf',
                content_type='application/pdf',
            ),
        )

    @classmethod
    def _create_pending_row(
        cls,
        *,
        upload: BankStatementUpload,
        amount: Decimal,
        when: datetime,
        position: int = 0,
    ) -> BankStatementRow:
        return BankStatementRow.objects.create(
            upload=upload,
            source_row_position=position,
            transaction_type=BankStatementRow.TransactionType.INCOME,
            transaction_date=when,
            amount=amount,
            description='Перевод на карту',
            decision=BankStatementRow.Decision.NEEDS_TRANSFER,
        )


class CreditCardStatementImportTest(CreditCardStatementBaseTest):
    """Positive credit-card statement rows become unperformed repayments."""

    @patch(
        'hasta_la_vista_money.users.services.bank_statement.'
        '_extract_pdf_text_for_detection',
        return_value='Выписка по счёту кредитной карты',
    )
    @patch('hasta_la_vista_money.users.services.bank_statement.camelot')
    def test_credit_deposit_becomes_needs_transfer_row(
        self,
        mock_camelot: MagicMock,
        mock_detect: MagicMock,
    ) -> None:
        mock_df = pd.DataFrame(
            [
                ['18.02.2026 17:11', 'Транспорт', '-85,13 ₽', '914,87 ₽'],
                ['18.02.2026 / 869838', 'MAGNIT', '', ''],
                ['09.02.2026 15:50', 'Перевод на карту', '+199,00 ₽', ''],
                ['09.02.2026 / 552183', 'Перевод от П.', '', ''],
            ],
        )
        mock_table = MagicMock()
        mock_table.df = mock_df
        mock_camelot.read_pdf.return_value = [mock_table]
        upload = self._create_upload()

        result = process_bank_statement_task.apply(args=[upload.pk]).get()

        self.assertEqual(result['income_count'], 0)
        self.assertEqual(result['expense_count'], 1)
        self.assertEqual(result['needs_transfer_count'], 1)
        upload.refresh_from_db()
        self.assertEqual(upload.needs_transfer_count, 1)
        self.assertFalse(
            Transaction.objects.filter(
                account=self.card,
                type=TransactionType.INCOME,
            ).exists(),
        )
        row = BankStatementRow.objects.get(
            upload=upload,
            decision=BankStatementRow.Decision.NEEDS_TRANSFER,
        )
        self.assertEqual(row.amount, Decimal('199.00'))
        self.card.refresh_from_db()
        self.assertEqual(self.card.balance, Decimal('914.87'))


class ClosedRepaymentReimportTest(CreditCardStatementBaseTest):
    """A re-uploaded credit statement recognises a closed repayment."""

    def _import_repayment(
        self,
        *,
        when: datetime,
        amount: Decimal,
        source_ref: str,
        file_hash: str,
        source_ref_strength: str = 'weak',
    ) -> tuple[BankStatementUpload, dict[str, int]]:
        upload = BankStatementUpload.objects.create(
            user=self.user,
            account=self.card,
            pdf_file=SimpleUploadedFile(
                f'{source_ref}.pdf',
                b'%PDF-1.4 mock pdf',
                content_type='application/pdf',
            ),
            file_hash=file_hash,
        )
        with patch(
            'hasta_la_vista_money.users.services.bank_statement_import.'
            'BankStatementParser',
        ) as parser:
            parser.return_value.parse.return_value = StatementParseResult(
                bank='testbank',
                format_version=2,
                transactions=[
                    {
                        'date': when,
                        'amount': amount,
                        'description': 'Перевод на карту',
                        'source_ref': source_ref,
                        'source_ref_strength': source_ref_strength,
                        'row_position': 0,
                    },
                ],
            )
            result = process_bank_statement_task.apply(args=[upload.pk]).get()
        return upload, result

    def test_closed_repayment_is_duplicate_on_reimport(self) -> None:
        when = datetime(2026, 2, 9, 12, 0, tzinfo=UTC)
        amount = Decimal('199.00')
        first_upload, first_result = self._import_repayment(
            when=when,
            amount=amount,
            source_ref='closed-repayment',
            file_hash='closed-repayment-file',
            source_ref_strength='strong',
        )
        self.assertEqual(first_result['needs_transfer_count'], 1)
        closed_row = BankStatementRow.objects.get(upload=first_upload)
        transfer_service = (
            ApplicationContainer().finance_account.transfer_service()
        )
        transfer_service.transfer_money(
            from_account=self.debit,
            to_account=self.card,
            amount=amount,
            user=self.user,
            exchange_date=when,
            statement_row_id=closed_row.pk,
        )
        closed_row.refresh_from_db()
        self.assertEqual(
            closed_row.decision,
            BankStatementRow.Decision.TRANSFERRED,
        )

        second_upload, second_result = self._import_repayment(
            when=when,
            amount=amount,
            source_ref='closed-repayment',
            file_hash='closed-repayment-second-file',
            source_ref_strength='strong',
        )

        self.assertEqual(second_result['needs_transfer_count'], 0)
        self.assertEqual(second_result['skipped_count'], 1)
        self.assertFalse(
            BankStatementRow.objects.filter(
                upload=second_upload,
                decision=BankStatementRow.Decision.NEEDS_TRANSFER,
            ).exists(),
        )
        duplicate = BankStatementRow.objects.get(upload=second_upload)
        self.assertEqual(
            duplicate.decision,
            BankStatementRow.Decision.DUPLICATE,
        )
        self.assertEqual(duplicate.canonical_row, closed_row)
        self.assertEqual(TransferMoneyLog.objects.count(), 1)


class KnownFileRepaymentReplayTest(CreditCardStatementBaseTest):
    """The upload entry point keeps a closed repayment closed on replay."""

    def setUp(self) -> None:
        super().setUp()
        self.client.force_login(self.user)
        self.upload_url = reverse('finance_account:bank_statement_upload')

    def _post_statement(self) -> BankStatementUpload:
        def run_task(upload_id: int, run_id: str) -> MagicMock:
            process_bank_statement_task.apply(args=[upload_id, run_id]).get()
            return MagicMock(id='task-id')

        with patch(
            'hasta_la_vista_money.finance_account.bank_statement_views.'
            'process_bank_statement_task',
        ) as task:
            task.delay.side_effect = run_task
            response = self.client.post(
                self.upload_url,
                {
                    'account': self.card.pk,
                    'pdf_file': SimpleUploadedFile(
                        'statement.pdf',
                        SBERBANK_FIXTURE.read_bytes(),
                        content_type='application/pdf',
                    ),
                },
            )
        task.delay.assert_called_once()
        self.assertEqual(response.status_code, 302)
        upload = BankStatementUpload.objects.get(account=self.card)
        upload.refresh_from_db()
        return upload

    def test_same_bytes_do_not_reopen_a_closed_repayment(self) -> None:
        """A weak-reference re-upload links to the closed repayment once."""
        upload = self._post_statement()
        closed_row = BankStatementRow.objects.get(
            upload=upload,
            decision=BankStatementRow.Decision.NEEDS_TRANSFER,
            amount=Decimal('199.00'),
        )
        transfer = (
            ApplicationContainer().finance_account.transfer_service()
        ).transfer_money(
            from_account=self.debit,
            to_account=self.card,
            amount=Decimal('199.00'),
            user=self.user,
            exchange_date=closed_row.transaction_date,
            statement_row_id=closed_row.pk,
        )
        rows_before = upload.statement_rows.count()

        replay = self._post_statement()

        self.assertEqual(replay.pk, upload.pk)
        self.assertEqual(
            replay.processing_mode,
            BankStatementUpload.ProcessingMode.RECONCILIATION,
        )
        self.assertEqual(replay.statement_rows.count(), rows_before)
        self.assertEqual(replay.progress, 100)
        self.assertGreater(replay.processed_transactions, 0)
        closed_row.refresh_from_db()
        self.assertEqual(
            closed_row.decision,
            BankStatementRow.Decision.TRANSFERRED,
        )
        self.assertEqual(closed_row.transfer_id, transfer.pk)
        self.assertEqual(
            replay.statement_rows.filter(
                decision=BankStatementRow.Decision.NEEDS_TRANSFER,
            ).count(),
            1,
        )
        self.assertFalse(
            replay.statement_rows.filter(
                decision=BankStatementRow.Decision.DUPLICATE,
            ).exists(),
        )
        self.assertEqual(TransferMoneyLog.objects.count(), 1)


class PendingTransferDismissTest(CreditCardStatementBaseTest):
    """The owner can close a reminder as not a repayment."""

    def test_mark_not_payment_closes_row_without_movement(self) -> None:
        upload = self._create_upload()
        upload.status = BankStatementUpload.Status.AWAITING_CONFIRMATION
        upload.save(update_fields=['status'])
        row = self._create_pending_row(
            upload=upload,
            amount=Decimal('199.00'),
            when=datetime(2026, 2, 9, 12, 0, tzinfo=UTC),
        )
        self.service.mark_not_payment(row.pk, self.user.pk)

        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.NOT_A_PAYMENT,
        )
        self.assertFalse(
            Transaction.objects.filter(account=self.card).exists(),
        )
        self.card.refresh_from_db()
        self.assertEqual(self.card.balance, Decimal('1000.00'))
        upload.refresh_from_db()
        self.assertEqual(upload.needs_transfer_count, 0)
        self.assertEqual(upload.status, BankStatementUpload.Status.COMPLETED)

    def test_mark_not_payment_checks_the_completed_statement_balance(
        self,
    ) -> None:
        """Closing the last open row still verifies the statement balance."""
        upload = self._create_upload()
        moment = timezone.now()
        upload.status = BankStatementUpload.Status.AWAITING_CONFIRMATION
        upload.statement_closing_balance = Decimal('1000.00')
        upload.balance_currency = 'RUB'
        upload.balance_type = BankStatementUpload.BalanceType.EXACT_MOMENT
        upload.balance_moment = moment
        upload.balance_bank_date = timezone.localdate()
        upload.save(
            update_fields=[
                'status',
                'statement_closing_balance',
                'balance_currency',
                'balance_type',
                'balance_moment',
                'balance_bank_date',
            ],
        )
        row = self._create_pending_row(
            upload=upload,
            amount=Decimal('199.00'),
            when=datetime(2026, 2, 9, 12, 0, tzinfo=UTC),
        )
        service = (
            ApplicationContainer().users.bank_statement_reconciliation_service()
        )

        service.mark_not_payment(row.pk, self.user.pk)

        upload.refresh_from_db()
        self.assertEqual(
            upload.balance_result,
            BankStatementUpload.BalanceResult.MATCHED,
        )
        self.assertTrue(upload.balance_is_actual)
        self.assertEqual(
            upload.account_balance_after,
            Decimal('1000.00'),
        )


class ExpiredRepaymentRowRejectionTest(CreditCardStatementBaseTest):
    """Retention is enforced before the background cleanup runs."""

    ROW_DATE = datetime(2026, 2, 9, 12, 0, tzinfo=UTC)

    def _row_on_expired_upload(
        self,
        *,
        cleaned: bool = False,
    ) -> tuple[
        BankStatementUpload,
        BankStatementRow,
    ]:
        upload = self._create_upload()
        if cleaned:
            upload.expires_at = timezone.now() + timedelta(days=1)
        else:
            upload.expires_at = timezone.now() - timedelta(seconds=1)
        update_fields = ['expires_at']
        if cleaned:
            upload.retention_cleaned_at = timezone.now()
            update_fields.append('retention_cleaned_at')
        upload.save(update_fields=update_fields)
        row = self._create_pending_row(
            upload=upload,
            amount=Decimal('199.00'),
            when=self.ROW_DATE,
        )
        return upload, row

    def _transfer(self) -> TransferMoneyLog:
        return TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.debit,
            to_account=self.card,
            amount=Decimal('199.00'),
            exchange_date=self.ROW_DATE,
        )

    def _assert_untouched(self, row: BankStatementRow) -> None:
        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.NEEDS_TRANSFER,
        )
        self.assertIsNone(row.transfer_id)
        self.assertFalse(
            BankStatementDecisionAudit.objects.filter(row=row).exists(),
        )

    def test_mark_not_payment_rejects_expired_row(self) -> None:
        _, row = self._row_on_expired_upload()

        with self.assertRaises(ReconciliationExpiredError):
            self.service.mark_not_payment(row.pk, self.user.pk)

        self._assert_untouched(row)

    def test_mark_not_payment_rejects_cleaned_row(self) -> None:
        _, row = self._row_on_expired_upload(cleaned=True)

        with self.assertRaises(ReconciliationExpiredError):
            self.service.mark_not_payment(row.pk, self.user.pk)

        self._assert_untouched(row)

    def test_link_repayment_rejects_expired_row(self) -> None:
        _, row = self._row_on_expired_upload()
        transfer = self._transfer()

        with self.assertRaises(ReconciliationExpiredError):
            self.link_service.link_repayment(
                row.pk,
                transfer.pk,
                self.user.pk,
            )

        self._assert_untouched(row)

    def test_link_repayment_rejects_cleaned_row(self) -> None:
        _, row = self._row_on_expired_upload(cleaned=True)
        transfer = self._transfer()

        with self.assertRaises(ReconciliationExpiredError):
            self.link_service.link_repayment(
                row.pk,
                transfer.pk,
                self.user.pk,
            )

        self._assert_untouched(row)

    def test_lock_repayment_row_rejects_expired_row(self) -> None:
        _, row = self._row_on_expired_upload()

        with self.assertRaises(ReconciliationExpiredError):
            self.link_service.lock_repayment_row(
                row.pk,
                to_account=self.card,
                amount=Decimal('199.00'),
            )

        self._assert_untouched(row)

    def test_transfer_from_expired_row_is_rejected(self) -> None:
        _, row = self._row_on_expired_upload()
        transfer_service = (
            ApplicationContainer().finance_account.transfer_service()
        )

        with self.assertRaises(ReconciliationExpiredError):
            transfer_service.transfer_money(
                from_account=self.debit,
                to_account=self.card,
                amount=Decimal('199.00'),
                user=self.user,
                exchange_date=self.ROW_DATE,
                statement_row_id=row.pk,
            )

        self.assertFalse(TransferMoneyLog.objects.exists())
        self.card.refresh_from_db()
        self.debit.refresh_from_db()
        self.assertEqual(self.card.balance, Decimal('1000.00'))
        self.assertEqual(self.debit.balance, Decimal('1000.00'))
        self._assert_untouched(row)


class ReconciliationCreditIncomeGuardTest(CreditCardStatementBaseTest):
    """Reconciliation cannot create an income on a credit account."""

    def test_new_decision_for_credit_income_rejected(self) -> None:
        upload = self._create_upload()
        category = Category.objects.create(
            user=self.user,
            name='Прочее',
            type=TransactionType.INCOME,
        )
        row = BankStatementRow.objects.create(
            upload=upload,
            source_row_position=0,
            transaction_type=TransactionType.INCOME,
            transaction_date=datetime(2026, 2, 9, 12, 0, tzinfo=UTC),
            amount=Decimal('199.00'),
            suggested_category=category.name,
            decision=BankStatementRow.Decision.PENDING,
        )
        with self.assertRaises(InvalidReconciliationDecisionError):
            self.service.decide(
                row.pk,
                BankStatementRow.Decision.NEW,
                self.user.pk,
            )


class PendingTransferRetentionTest(CreditCardStatementBaseTest):
    """Unresolved repayments expire with the rest of the statement rows."""

    def test_expired_reminder_disappears(self) -> None:
        upload = self._create_upload()
        upload.expires_at = timezone.now() - timedelta(days=1)
        upload.save(update_fields=['expires_at'])
        row = self._create_pending_row(
            upload=upload,
            amount=Decimal('199.00'),
            when=datetime(2026, 2, 9, 12, 0, tzinfo=UTC),
        )
        retention = BankStatementRetentionService(
            reconciliation_service=self.service,
        )

        cleaned = retention.cleanup_expired()

        self.assertEqual(cleaned, 1)
        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.EXPIRED)
        self.assertFalse(
            self.service.pending_transfers_for_user(self.user).exists(),
        )
        upload.refresh_from_db()
        self.assertEqual(upload.needs_transfer_count, 0)


class PendingTransferStatisticsTest(CreditCardStatementBaseTest):
    """The credit-cards tab reports unperformed repayments."""

    def test_pending_count_in_statistics(self) -> None:
        upload = self._create_upload()
        self._create_pending_row(
            upload=upload,
            amount=Decimal('199.00'),
            when=datetime(2026, 2, 9, 12, 0, tzinfo=UTC),
        )
        with patch(
            'django.utils.timezone.now',
            return_value=datetime(2026, 9, 26, 12, 0, tzinfo=UTC),
        ):
            stats: dict[str, Any] = dict(
                get_user_detailed_statistics(
                    self.user,
                    container=ApplicationContainer(),
                    stats_filter=StatisticsFilters(),
                ),
            )

        cards = stats['credit_cards_data']
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]['pending_transfers_count'], 1)

    def test_statistics_page_shows_alert(self) -> None:
        upload = self._create_upload()
        self._create_pending_row(
            upload=upload,
            amount=Decimal('199.00'),
            when=datetime(2026, 2, 9, 12, 0, tzinfo=UTC),
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse('users:statistics'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'непроведённых погашений')
        self.assertContains(response, 'Кредитка')


class RepaymentLinkTest(CreditCardStatementBaseTest):
    """The owner closes a repayment row by an already recorded transfer."""

    ROW_DATE = datetime(2026, 2, 9, 12, 0, tzinfo=UTC)

    upload: ClassVar[Any]
    row: ClassVar[Any]

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.upload = cls._create_upload()
        cls.row = cls._create_pending_row(
            upload=cls.upload,
            amount=Decimal('199.00'),
            when=cls.ROW_DATE,
        )

    def setUp(self) -> None:
        super().setUp()

    def _transfer(
        self,
        *,
        amount: str = '199.00',
        when: datetime = ROW_DATE,
        to_account: Account | None = None,
    ) -> TransferMoneyLog:
        return TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.debit,
            to_account=to_account or self.card,
            amount=Decimal(amount),
            exchange_date=when,
        )

    def test_candidates_match_account_amount_and_date_window(self) -> None:
        match = self._transfer(when=self.ROW_DATE + timedelta(days=1))
        self._transfer(amount='200.00')
        self._transfer(when=self.ROW_DATE + timedelta(days=2))
        other_card = Account.objects.create(
            user=self.user,
            name_account='Другая кредитка',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance=Decimal('0.00'),
            currency='RUB',
        )
        self._transfer(to_account=other_card)
        occupied = self._transfer()
        self._create_pending_row(
            upload=self.upload,
            amount=Decimal('199.00'),
            when=self.ROW_DATE,
            position=1,
        )
        BankStatementRow.objects.filter(
            upload=self.upload,
            source_row_position=1,
        ).update(
            transfer=occupied,
            decision=BankStatementRow.Decision.TRANSFERRED,
        )

        candidates = self.link_service.repayment_candidates([self.row])

        self.assertEqual(candidates, {self.row.pk: [match]})

    def _prepare_balance_check(self, closing: Decimal) -> None:
        """Give the upload a confirmed closing balance and open closure."""
        self.upload.total_transactions = 1
        self.upload.status = BankStatementUpload.Status.AWAITING_CONFIRMATION
        self.upload.statement_closing_balance = closing
        self.upload.balance_currency = 'RUB'
        self.upload.balance_type = BankStatementUpload.BalanceType.EXACT_MOMENT
        self.upload.balance_moment = self.ROW_DATE
        self.upload.balance_bank_date = self.ROW_DATE.date()
        self.upload.save()

    def test_link_closes_last_row_and_rechecks_the_balance(self) -> None:
        self._prepare_balance_check(Decimal('1000.00'))
        transfer = self._transfer()

        self.link_service.link_repayment(self.row.pk, transfer.pk, self.user.pk)

        self.upload.refresh_from_db()
        self.assertEqual(
            self.upload.status,
            BankStatementUpload.Status.COMPLETED,
        )
        self.assertIsNotNone(self.upload.balance_checked_at)
        self.assertEqual(
            self.upload.balance_result,
            BankStatementUpload.BalanceResult.MATCHED,
        )
        self.assertTrue(self.upload.balance_is_actual)

    def test_created_repayment_transfer_rechecks_the_balance(self) -> None:
        self._prepare_balance_check(Decimal('1199.00'))
        transfer_service = (
            ApplicationContainer().finance_account.transfer_service()
        )

        transfer_service.transfer_money(
            self.debit,
            self.card,
            Decimal('199.00'),
            self.user,
            exchange_date=self.ROW_DATE,
            statement_row_id=self.row.pk,
        )

        self.upload.refresh_from_db()
        self.assertEqual(
            self.upload.status,
            BankStatementUpload.Status.COMPLETED,
        )
        self.assertEqual(
            self.upload.balance_result,
            BankStatementUpload.BalanceResult.MATCHED,
        )
        self.assertTrue(self.upload.balance_is_actual)

    def test_link_closes_row_and_keeps_balances(self) -> None:
        transfer = self._transfer()

        self.link_service.link_repayment(self.row.pk, transfer.pk, self.user.pk)

        self.row.refresh_from_db()
        self.assertEqual(
            self.row.decision,
            BankStatementRow.Decision.TRANSFERRED,
        )
        self.assertEqual(self.row.transfer_id, transfer.pk)
        self.assertTrue(
            BankStatementDecisionAudit.objects.filter(
                row=self.row,
                actor=self.user,
                decision=BankStatementRow.Decision.TRANSFERRED,
            ).exists(),
        )
        self.upload.refresh_from_db()
        self.assertEqual(self.upload.needs_transfer_count, 0)
        self.card.refresh_from_db()
        self.debit.refresh_from_db()
        self.assertEqual(self.card.balance, Decimal('1000.00'))
        self.assertEqual(self.debit.balance, Decimal('1000.00'))

    def test_link_rejects_transfer_that_is_not_a_candidate(self) -> None:
        transfer = self._transfer(amount='200.00')

        with self.assertRaises(StaleStatementCandidateError):
            self.link_service.link_repayment(
                self.row.pk,
                transfer.pk,
                self.user.pk,
            )

        self.row.refresh_from_db()
        self.assertEqual(
            self.row.decision,
            BankStatementRow.Decision.NEEDS_TRANSFER,
        )
        self.assertIsNone(self.row.transfer_id)

    def test_link_of_closed_row_conflicts(self) -> None:
        first = self._transfer()
        second = self._transfer()
        self.link_service.link_repayment(self.row.pk, first.pk, self.user.pk)

        with self.assertRaises(ReconciliationDecisionConflictError):
            self.link_service.link_repayment(
                self.row.pk,
                second.pk,
                self.user.pk,
            )

        self.row.refresh_from_db()
        self.assertEqual(self.row.transfer_id, first.pk)


class RepaymentLinkViewTest(CreditCardStatementBaseTest):
    """The link action is a POST of the row owner."""

    upload: ClassVar[Any]
    row: ClassVar[Any]
    url: ClassVar[str]

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.upload = cls._create_upload()
        cls.row = cls._create_pending_row(
            upload=cls.upload,
            amount=Decimal('199.00'),
            when=datetime(2026, 2, 9, 12, 0, tzinfo=UTC),
        )
        cls.url = reverse(
            'finance_account:bank_statement_pending_transfer_link',
            args=[cls.upload.pk, cls.row.pk],
        )

    def setUp(self) -> None:
        super().setUp()

    def _transfer(self, amount: str = '199.00') -> TransferMoneyLog:
        return TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.debit,
            to_account=self.card,
            amount=Decimal(amount),
            exchange_date=datetime(2026, 2, 9, 12, 0, tzinfo=UTC),
        )

    def test_owner_links_transfer(self) -> None:
        transfer = self._transfer()
        self.client.force_login(self.user)

        response = self.client.post(self.url, {'transfer': transfer.pk})

        self.assertRedirects(
            response,
            reverse('finance_account:list'),
            fetch_redirect_response=False,
        )
        self.row.refresh_from_db()
        self.assertEqual(self.row.transfer_id, transfer.pk)

    def test_substituted_transfer_shows_error_and_keeps_row(self) -> None:
        transfer = self._transfer(amount='200.00')
        self.client.force_login(self.user)

        response = self.client.post(
            self.url,
            {'transfer': transfer.pk},
            follow=True,
        )

        self.assertContains(response, 'Перевод не подходит для этой строки')
        self.row.refresh_from_db()
        self.assertEqual(
            self.row.decision,
            BankStatementRow.Decision.NEEDS_TRANSFER,
        )

    def test_malformed_transfer_shows_error(self) -> None:
        self.client.force_login(self.user)

        response = self.client.post(self.url, {'transfer': 'x'}, follow=True)

        self.assertContains(response, 'Перевод не подходит для этой строки')

    def test_closed_row_conflicts(self) -> None:
        transfer = self._transfer()
        self.link_service.link_repayment(self.row.pk, transfer.pk, self.user.pk)
        self.client.force_login(self.user)

        response = self.client.post(self.url, {'transfer': transfer.pk})

        self.assertEqual(response.status_code, 409)

    def test_expired_row_returns_gone(self) -> None:
        self.upload.expires_at = timezone.now() - timedelta(seconds=1)
        self.upload.save(update_fields=['expires_at'])
        transfer = self._transfer()
        self.client.force_login(self.user)

        response = self.client.post(self.url, {'transfer': transfer.pk})

        self.assertEqual(response.status_code, 410)
        self.row.refresh_from_db()
        self.assertEqual(
            self.row.decision,
            BankStatementRow.Decision.NEEDS_TRANSFER,
        )

    def test_foreign_row_is_not_found(self) -> None:
        transfer = self._transfer()
        stranger = User.objects.create_user(
            username='stranger',
            password='testpass123',  # nosec B106: test-only password
        )
        self.client.force_login(stranger)

        response = self.client.post(self.url, {'transfer': transfer.pk})

        self.assertEqual(response.status_code, 404)
        self.row.refresh_from_db()
        self.assertEqual(
            self.row.decision,
            BankStatementRow.Decision.NEEDS_TRANSFER,
        )


class PendingRepaymentListQueriesTest(CreditCardStatementBaseTest):
    """Repayment candidates on the accounts page are loaded in bulk."""

    WHEN = datetime(2026, 2, 9, 12, 0, tzinfo=UTC)

    upload: ClassVar[Any]

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.upload = cls._create_upload()

    def setUp(self) -> None:
        super().setUp()

    def _row_with_candidate(self, position: int) -> None:
        amount = Decimal('100.00') + position
        self._create_pending_row(
            upload=self.upload,
            amount=amount,
            when=self.WHEN,
            position=position,
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.debit,
            to_account=self.card,
            amount=amount,
            exchange_date=self.WHEN,
        )

    def _page_queries(self) -> int:
        cache.clear()
        # Without DEBUG sessions live in the cache, so log in again.
        self.client.force_login(self.user)
        self.client.get(reverse('finance_account:list'))
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse('finance_account:list'))
        self.assertEqual(response.status_code, 200)
        return len(queries)

    def test_query_count_does_not_grow_with_rows(self) -> None:
        self._row_with_candidate(0)
        one_row = self._page_queries()

        self._row_with_candidate(1)
        self._row_with_candidate(2)

        self.assertEqual(self._page_queries(), one_row)

from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Any, ClassVar, cast
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import (
    Account,
    TransferMoneyLog,
)
from hasta_la_vista_money.receipts.forms import ProductFormSet, ReceiptForm
from hasta_la_vista_money.receipts.models import Receipt, Seller
from hasta_la_vista_money.system.models import AuditLog, AuditOperationKind
from hasta_la_vista_money.transactions.models import Category, Transaction
from hasta_la_vista_money.users.models import (
    BankStatementDecisionAudit,
    BankStatementRow,
    BankStatementUpload,
    MerchantCategory,
    User,
)
from hasta_la_vista_money.users.services.bank_statement_reconciliation import (
    InvalidReconciliationDecisionError,
)
from hasta_la_vista_money.users.services.merchant_categorization import (
    MerchantMemoryPolicy,
    MerchantSuggestionSource,
)
from hasta_la_vista_money.users.services.statement_markup import (
    MarkupSuggestion,
    ProbableDuplicate,
    RecordedMovement,
    StatementMarkupConflictError,
)
from hasta_la_vista_money.users.tasks import process_bank_statement_task

EXCLUSION_CODE = 'NON_FINANCIAL_BANK_RECORD'


class StatementMarkupFixture(TestCase):
    fixtures: list[str] = ['users.yaml']

    user: ClassVar[User]
    account: ClassVar[Account]
    upload: ClassVar[BankStatementUpload]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.get(pk=1)
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='РосДорБанк',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        cls.upload = BankStatementUpload.objects.create(
            user=cls.user,
            account=cls.account,
            pdf_file='rosdorbank.pdf',
            status=BankStatementUpload.Status.AWAITING_CONFIRMATION,
        )

    def setUp(self) -> None:
        self.service = ApplicationContainer().users.statement_markup_service()

    @classmethod
    def _row(
        cls,
        position: int,
        transaction_type: str = 'expense',
        kind: str = 'card',
        amount: str = '100.00',
    ) -> BankStatementRow:
        return BankStatementRow.objects.create(
            upload=cls.upload,
            transaction_type=transaction_type,
            transaction_date=datetime(
                2026,
                3,
                1,
                tzinfo=timezone.get_current_timezone(),
            ),
            amount=Decimal(amount),
            description='ПЯТЁРОЧКА',
            source_ref=f'{position}-01.03.2026',
            source_row_position=position,
            kind=kind,
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )

    def _category(self, name: str, kind: str = 'expense') -> Category:
        return Category.objects.create(user=self.user, name=name, type=kind)

    def _merchant_row(
        self,
        position: int,
        *,
        key: str = 'PYATEROCHKA',
        transaction_type: str = 'expense',
        kind: str = 'card',
        amount: str = '100.00',
        bank_hint: str = '',
    ) -> BankStatementRow:
        row = self._row(position, transaction_type, kind, amount)
        BankStatementRow.objects.filter(pk=row.pk).update(
            merchant_key=key,
            suggested_category=bank_hint,
        )
        row.refresh_from_db()
        return row

    def _merchant_rule(
        self,
        key: str,
        category: Category | None = None,
        mode: str = MerchantCategory.Mode.REMEMBER,
        transaction_type: str = 'expense',
    ) -> MerchantCategory:
        return MerchantCategory.objects.create(
            user=self.user,
            merchant_key=key,
            transaction_type=transaction_type,
            category=(
                category if mode == MerchantCategory.Mode.REMEMBER else None
            ),
            mode=mode,
        )

    def _apply(
        self,
        row_id: int,
        decision: str,
        value: int | str | None,
    ) -> BankStatementRow:
        row = BankStatementRow.objects.get(pk=row_id)
        failed = self.service.decide_many(
            row.upload_id,
            self.user.pk,
            {row.pk: (decision, value)},
        )[1]
        if failed:
            row.refresh_from_db()
            raise StatementMarkupConflictError(row.decision)
        row.refresh_from_db()
        return row


class StatementMarkupTest(StatementMarkupFixture):
    def test_post_expense_moves_balance_and_links_row(self) -> None:
        row = self._row(1)
        category = self._category('Продукты')

        self._apply(row.pk, 'post', category.pk)

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('900.00'))
        self.assertEqual(row.decision, BankStatementRow.Decision.NEW)
        movement = row.transaction
        if movement is None:
            self.fail('row is not linked to a movement')
        self.assertEqual(movement.category, category)
        self.assertEqual(movement.source_ref, '1-01.03.2026')
        local = timezone.localtime(movement.date)
        self.assertEqual(
            local.date(),
            datetime(2026, 3, 1, tzinfo=timezone.get_current_timezone()).date(),
        )
        # A date-only statement is normalized to midnight by the parser.
        self.assertEqual((local.hour, local.minute), (0, 0))

    def test_post_keeps_known_bank_time_for_same_date(self) -> None:
        first = self._row(1)
        second = self._row(2)
        for row, hour, minute in ((first, 9, 10), (second, 18, 45)):
            row.transaction_date = datetime(
                2026,
                3,
                1,
                hour,
                minute,
                tzinfo=timezone.get_current_timezone(),
            )
            row.save(update_fields=['transaction_date'])
        category = self._category('Продукты')

        self._apply(first.pk, 'post', category.pk)
        self._apply(second.pk, 'post', category.pk)

        first.refresh_from_db()
        second.refresh_from_db()
        first_movement = first.transaction
        second_movement = second.transaction
        if first_movement is None or second_movement is None:
            self.fail('row is not linked to a movement')
        local = [
            timezone.localtime(first_movement.date),
            timezone.localtime(second_movement.date),
        ]
        self.assertEqual(local[0].date(), local[1].date())
        self.assertEqual((local[0].hour, local[0].minute), (9, 10))
        self.assertEqual((local[1].hour, local[1].minute), (18, 45))
        self.assertEqual(local[0].date(), date(2026, 3, 1))

    def test_date_only_movement_does_not_depend_on_markup_time(self) -> None:
        first = self._row(1)
        second = self._row(2)
        category = self._category('Продукты')
        expected = datetime(
            2026,
            3,
            1,
            tzinfo=timezone.get_current_timezone(),
        )
        moments = []
        for row, hour in ((first, 9), (second, 20)):
            markup_time = timezone.now().replace(
                hour=hour,
                minute=0,
                second=0,
                microsecond=0,
            )
            with mock.patch(
                'django.utils.timezone.now',
                return_value=markup_time,
            ):
                self._apply(row.pk, 'post', category.pk)
            row.refresh_from_db()
            movement = row.transaction
            if movement is None:
                self.fail('row is not linked to a movement')
            moments.append(timezone.localtime(movement.date))

        self.assertEqual(moments[0], expected)
        self.assertEqual(moments[1], expected)

    def test_decision_for_row_without_date_keeps_it_empty(self) -> None:
        row = self._row(1)
        BankStatementRow.objects.filter(pk=row.pk).update(
            transaction_date=None,
        )
        before = timezone.now()

        self._apply(row.pk, 'skip', EXCLUSION_CODE)

        row.refresh_from_db()
        self.assertIsNone(row.transaction_date)
        self.assertIsNotNone(row.decided_at)
        if row.decided_at is None:
            self.fail('decision did not record the user action time')
        self.assertGreaterEqual(row.decided_at, before)
        audit = BankStatementDecisionAudit.objects.get(row=row)
        self.assertIsNotNone(audit.created_at)
        self.assertGreaterEqual(audit.created_at, before)

    def test_post_income_adds_to_balance(self) -> None:
        row = self._row(1, transaction_type='income')
        category = self._category('Зарплата', 'income')

        self._apply(row.pk, 'post', category.pk)

        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1100.00'))

    def test_skip_does_not_touch_balance(self) -> None:
        row = self._row(1)

        self._apply(row.pk, 'skip', EXCLUSION_CODE)

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.SKIPPED)
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertFalse(Transaction.objects.exists())

    def test_manual_coverage_does_not_decide_rows_or_move_money(self) -> None:
        row = self._row(1)
        coverage_service = (
            ApplicationContainer().users.statement_coverage_service()
        )

        coverage_service.confirm_manual(
            self.user,
            self.account,
            date(2026, 3, 1),
            date(2026, 3, 31),
        )

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertFalse(Transaction.objects.exists())

    def test_cancel_row_defaults_to_returns_category(self) -> None:
        row = self._row(1, transaction_type='income', kind='cancel')

        self._apply(row.pk, 'post', None)

        row.refresh_from_db()
        movement = row.transaction
        if movement is None:
            self.fail('row is not linked to a movement')
        self.assertEqual(movement.category.name, 'Возвраты')
        self.assertEqual(movement.category.type, 'income')

    def test_deposit_and_archived_accounts_are_rejected(self) -> None:
        row = self._row(1)
        category = self._category('Продукты')
        for change in (
            {'type_account': constants.ACCOUNT_TYPE_DEPOSIT},
            {'archived_at': timezone.now()},
        ):
            Account.objects.filter(pk=self.account.pk).update(**change)

            with self.assertRaises(StatementMarkupConflictError):
                self._apply(row.pk, 'post', category.pk)

            Account.objects.filter(pk=self.account.pk).update(
                type_account=constants.ACCOUNT_TYPE_CASH,
                archived_at=None,
            )
        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )

    def test_income_on_credit_card_is_rejected(self) -> None:
        Account.objects.filter(pk=self.account.pk).update(
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
        )
        row = self._row(1, transaction_type='income')
        category = self._category('Зарплата', 'income')

        with self.assertRaises(StatementMarkupConflictError):
            self._apply(row.pk, 'post', category.pk)

    def test_expired_upload_is_rejected(self) -> None:
        row = self._row(1)
        BankStatementUpload.objects.filter(pk=self.upload.pk).update(
            expires_at=timezone.now(),
        )

        with self.assertRaises(StatementMarkupConflictError):
            self._apply(row.pk, 'skip', EXCLUSION_CODE)

    def test_regular_row_requires_category(self) -> None:
        row = self._row(1)

        with self.assertRaises(StatementMarkupConflictError):
            self._apply(row.pk, 'post', None)

    def test_category_of_other_type_is_rejected(self) -> None:
        row = self._row(1)
        category = self._category('Зарплата', 'income')

        with self.assertRaises(StatementMarkupConflictError):
            self._apply(row.pk, 'post', category.pk)

    def test_decided_row_is_not_posted_twice(self) -> None:
        row = self._row(1)
        category = self._category('Продукты')
        self._apply(row.pk, 'post', category.pk)

        with self.assertRaises(StatementMarkupConflictError):
            self._apply(row.pk, 'post', category.pk)

        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('900.00'))

    def test_post_is_one_markup_audit_operation(self) -> None:
        row = self._row(1)
        category = self._category('Продукты')
        AuditLog.objects.all().delete()

        self._apply(row.pk, 'post', category.pk)

        logs = AuditLog.objects.all()
        self.assertTrue(logs.exists())
        self.assertEqual(
            set(logs.values_list('kind', flat=True)),
            {AuditOperationKind.STATEMENT_MARKUP},
        )
        self.assertEqual(logs.values('operation_id').distinct().count(), 1)

    def test_upload_completes_when_all_rows_decided(self) -> None:
        first = self._row(1)
        second = self._row(2)
        category = self._category('Продукты')

        self._apply(first.pk, 'post', category.pk)
        self.upload.refresh_from_db()
        self.assertEqual(
            self.upload.status,
            BankStatementUpload.Status.AWAITING_CONFIRMATION,
        )
        self._apply(second.pk, 'skip', EXCLUSION_CODE)

        self.upload.refresh_from_db()
        self.assertEqual(
            self.upload.status,
            BankStatementUpload.Status.COMPLETED,
        )

    def test_last_markup_row_keeps_upload_unconfirmed_while_rows_unresolved(
        self,
    ) -> None:
        for unresolved in (
            BankStatementRow.Decision.PENDING,
            BankStatementRow.Decision.NEEDS_TRANSFER,
        ):
            with self.subTest(unresolved=unresolved):
                self.upload.statement_rows.all().delete()
                row = self._row(1)
                BankStatementRow.objects.create(
                    upload=self.upload,
                    transaction_type='expense',
                    transaction_date=datetime(
                        2026,
                        3,
                        2,
                        tzinfo=timezone.get_current_timezone(),
                    ),
                    amount=Decimal('25.00'),
                    description='Нерешённая строка',
                    source_row_position=2,
                    decision=unresolved,
                )
                self.upload.status = (
                    BankStatementUpload.Status.AWAITING_CONFIRMATION
                )
                self.upload.save(update_fields=['status'])

                self._apply(row.pk, 'skip', EXCLUSION_CODE)

                self.upload.refresh_from_db()
                self.assertEqual(
                    self.upload.status,
                    BankStatementUpload.Status.AWAITING_CONFIRMATION,
                )

    def test_categories_are_sorted_by_name(self) -> None:
        self._category('Аптека')
        recent = self._category('Яблоки')
        self._category('Книги')
        self._apply(self._row(1).pk, 'post', recent.pk)

        names = [c.name for c in self.service.categories(self.user, 'expense')]

        self.assertEqual(names, ['Аптека', 'Книги', 'Яблоки'])

    def test_manual_transaction_flags_one_row_as_duplicate(self) -> None:
        first = self._row(1, amount='54.00')
        second = self._row(2, amount='54.00')
        self._row(3, amount='178.00')
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self._category('Оплата проезда'),
            type='expense',
            amount=Decimal('54.00'),
            date=datetime(
                2026,
                3,
                1,
                18,
                tzinfo=timezone.get_current_timezone(),
            ),
        )

        duplicates = self.service.probable_duplicates(self.upload)

        self.assertEqual(list(duplicates), [first.pk])
        self.assertEqual(duplicates[first.pk].label, 'Оплата проезда')
        self.assertNotIn(second.pk, duplicates)

    def test_imported_transaction_does_not_flag_row(self) -> None:
        category = self._category('Продукты')
        self._apply(self._row(1).pk, 'post', category.pk)
        row = self._row(2)

        self.assertNotIn(row.pk, self.service.probable_duplicates(self.upload))

    def test_purchase_from_another_statement_flags_row_as_duplicate(
        self,
    ) -> None:
        """The same purchase in two files closes as already recorded."""
        category = self._category('Продукты')
        earlier = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='ozon-a.pdf',
            file_hash='file-a',
        )
        movement = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type='expense',
            amount=Decimal('54.00'),
            date=datetime(
                2026,
                3,
                1,
                12,
                tzinfo=timezone.get_current_timezone(),
            ),
            source_ref='OZON-1',
            source_file_hash='file-a',
        )
        BankStatementRow.objects.create(
            upload=earlier,
            transaction=movement,
            transaction_type='expense',
            transaction_date=movement.date,
            amount=Decimal('54.00'),
            source_ref='OZON-1',
            source_row_position=0,
            decision=BankStatementRow.Decision.NEW,
        )
        BankStatementUpload.objects.filter(pk=self.upload.pk).update(
            file_hash='file-b',
        )
        self.upload.refresh_from_db()
        row = self._row(1, amount='54.00')

        duplicates = self.service.probable_duplicates(self.upload)

        self.assertEqual(
            {pk: found.label for pk, found in duplicates.items()},
            {row.pk: 'Продукты'},
        )
        self.assertTrue(duplicates[row.pk].claimed)

        closed = self._apply(row.pk, 'linked', None)

        self.assertEqual(
            closed.decision,
            BankStatementRow.Decision.ALREADY_RECORDED,
        )
        self.assertIsNone(closed.transaction)
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(
            movement.source_file_hash,
            'file-a',
        )

    def test_own_statement_movement_is_not_flagged_for_its_own_file(
        self,
    ) -> None:
        """A purchase this file posted is never its own probable duplicate."""
        category = self._category('Продукты')
        BankStatementUpload.objects.filter(pk=self.upload.pk).update(
            file_hash='file-b',
        )
        self.upload.refresh_from_db()
        posted = self._row(1, amount='54.00')
        self._apply(posted.pk, 'post', category.pk)
        row = self._row(2, amount='54.00')

        self.assertNotIn(row.pk, self.service.probable_duplicates(self.upload))

    def test_imported_movement_without_reference_flags_row(self) -> None:
        """A file hash alone proves another statement carries the movement."""
        category = self._category('Продукты')
        earlier = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='ozon-a.pdf',
            file_hash='file-a',
        )
        movement = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type='expense',
            amount=Decimal('54.00'),
            date=datetime(
                2026,
                3,
                1,
                12,
                tzinfo=timezone.get_current_timezone(),
            ),
            source_file_hash='file-a',
        )
        BankStatementRow.objects.create(
            upload=earlier,
            transaction=movement,
            transaction_type='expense',
            transaction_date=movement.date,
            amount=Decimal('54.00'),
            source_row_position=0,
            decision=BankStatementRow.Decision.NEW,
        )
        BankStatementUpload.objects.filter(pk=self.upload.pk).update(
            file_hash='file-b',
        )
        self.upload.refresh_from_db()
        row = self._row(1, amount='54.00')

        duplicates = self.service.probable_duplicates(self.upload)

        self.assertEqual(
            {pk: found.label for pk, found in duplicates.items()},
            {row.pk: 'Продукты'},
        )
        self.assertTrue(duplicates[row.pk].claimed)

        closed = self._apply(row.pk, 'linked', None)

        self.assertEqual(
            closed.decision,
            BankStatementRow.Decision.ALREADY_RECORDED,
        )
        self.assertIsNone(closed.transaction)

    def test_empty_file_hash_is_not_another_statement(self) -> None:
        """An empty hash proves no source file, so nothing is claimed."""
        category = self._category('Продукты')
        BankStatementUpload.objects.filter(pk=self.upload.pk).update(
            file_hash='file-b',
        )
        self.upload.refresh_from_db()
        movement = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type='expense',
            amount=Decimal('54.00'),
            date=datetime(
                2026,
                3,
                1,
                12,
                tzinfo=timezone.get_current_timezone(),
            ),
            source_file_hash='',
        )
        row = self._row(1, amount='54.00')

        duplicates = self.service.probable_duplicates(self.upload)

        if row.pk not in duplicates:
            self.fail('The hand-recorded movement was not offered.')
        self.assertFalse(duplicates[row.pk].claimed)

        linked = self._apply(row.pk, 'linked', None)

        self.assertEqual(linked.decision, BankStatementRow.Decision.LINKED)
        self.assertEqual(linked.transaction_id, movement.pk)

    def test_manual_transfer_flags_row_as_duplicate(self) -> None:
        row = self._row(1, amount='2231.00')
        other = Account.objects.create(
            user=self.user,
            name_account='Ozon',
            balance=Decimal('0.00'),
            currency='RUB',
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=other,
            amount=Decimal('2231.00'),
            exchange_date=datetime(
                2026,
                3,
                1,
                12,
                tzinfo=timezone.get_current_timezone(),
            ),
        )

        duplicates = self.service.probable_duplicates(self.upload)

        self.assertEqual(
            {pk: found.label for pk, found in duplicates.items()},
            {row.pk: 'Перевод: РосДорБанк → Ozon'},
        )

    def test_receipt_flags_row_as_duplicate(self) -> None:
        purchase = self._row(1, amount='312.50')
        refund = self._row(2, transaction_type='income', amount='99.90')
        self._row(3, amount='99.90')
        seller = Seller.objects.create(user=self.user, name_seller='Пятёрочка')
        for operation_type, total_sum in (
            (constants.RECEIPT_OPERATION_PURCHASE, '312.50'),
            (constants.RECEIPT_OPERATION_RETURN, '99.90'),
        ):
            Receipt.objects.create(
                user=self.user,
                account=self.account,
                seller=seller,
                operation_type=operation_type,
                total_sum=Decimal(total_sum),
                receipt_date=datetime(
                    2026,
                    3,
                    1,
                    15,
                    tzinfo=timezone.get_current_timezone(),
                ),
            )

        duplicates = self.service.probable_duplicates(self.upload)

        self.assertEqual(
            {pk: found.label for pk, found in duplicates.items()},
            {
                purchase.pk: 'Чек: Пятёрочка',
                refund.pk: 'Чек: Пятёрочка',
            },
        )

    def test_overlapping_statement_closes_tx_transfer_and_receipt_rows(
        self,
    ) -> None:
        """All 4 overlap rows from an earlier statement close as duplicates."""
        tz = timezone.get_current_timezone()
        day_18 = datetime(2026, 12, 18, 12, tzinfo=tz)
        day_19 = datetime(2026, 12, 19, 12, tzinfo=tz)
        category = self._category('Транспорт')
        ozon = Account.objects.create(
            user=self.user,
            name_account='Ozon',
            balance=Decimal('0.00'),
            currency='RUB',
        )
        seller_1 = Seller.objects.create(
            user=self.user,
            name_seller='SIDYAKOVA',
        )
        seller_2 = Seller.objects.create(user=self.user, name_seller='GRASS')
        earlier = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='rosdorbank-23.pdf',
            file_hash='file-23',
        )
        BankStatementUpload.objects.filter(pk=self.upload.pk).update(
            file_hash='file-24',
        )
        self.upload.refresh_from_db()

        movement = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type='expense',
            amount=Decimal('73.00'),
            date=day_18,
            source_file_hash='file-23',
        )
        transfer = TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=ozon,
            amount=Decimal('2034.00'),
            exchange_date=day_18,
        )
        receipt_1 = Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=seller_1,
            operation_type=constants.RECEIPT_OPERATION_PURCHASE,
            total_sum=Decimal('2407.60'),
            receipt_date=day_18,
        )
        receipt_2 = Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=seller_2,
            operation_type=constants.RECEIPT_OPERATION_PURCHASE,
            total_sum=Decimal('3994.00'),
            receipt_date=day_19,
        )
        BankStatementRow.objects.create(
            upload=earlier,
            transaction=movement,
            transaction_type='expense',
            transaction_date=day_18,
            amount=Decimal('73.00'),
            source_row_position=0,
            kind='card',
            decision=BankStatementRow.Decision.NEW,
        )
        BankStatementRow.objects.create(
            upload=earlier,
            transfer=transfer,
            transaction_type='expense',
            transaction_date=day_18,
            amount=Decimal('2034.00'),
            source_row_position=1,
            kind='own_c2c',
            decision=BankStatementRow.Decision.TRANSFERRED,
        )
        BankStatementRow.objects.create(
            upload=earlier,
            receipt=receipt_1,
            transaction_type='expense',
            transaction_date=day_18,
            amount=Decimal('2407.60'),
            source_row_position=2,
            kind='card',
            decision=BankStatementRow.Decision.ALREADY_RECORDED,
        )
        BankStatementRow.objects.create(
            upload=earlier,
            receipt=receipt_2,
            transaction_type='expense',
            transaction_date=day_19,
            amount=Decimal('3994.00'),
            source_row_position=3,
            kind='c2b',
            decision=BankStatementRow.Decision.ALREADY_RECORDED,
        )

        row_tx = BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type='expense',
            transaction_date=day_18,
            amount=Decimal('73.00'),
            source_row_position=0,
            kind='card',
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )
        row_transfer = BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type='expense',
            transaction_date=day_18,
            amount=Decimal('2034.00'),
            source_row_position=1,
            kind='own_c2c',
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )
        row_receipt_1 = BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type='expense',
            transaction_date=day_18,
            amount=Decimal('2407.60'),
            source_row_position=2,
            kind='card',
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )
        row_receipt_2 = BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type='expense',
            transaction_date=day_19,
            amount=Decimal('3994.00'),
            source_row_position=3,
            kind='c2b',
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )

        duplicates = self.service.probable_duplicates(self.upload)
        overlap = (row_tx, row_transfer, row_receipt_1, row_receipt_2)
        self.assertEqual(set(duplicates), {row.pk for row in overlap})
        for row in overlap:
            self.assertTrue(duplicates[row.pk].claimed)

        decided, failed = self.service.decide_many(
            self.upload.pk,
            self.user.pk,
            {row.pk: ('linked', None) for row in overlap},
        )

        self.assertEqual((decided, failed), (4, 0))
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(TransferMoneyLog.objects.count(), 1)
        self.assertEqual(Receipt.objects.count(), 2)
        for row in overlap:
            row.refresh_from_db()
            self.assertEqual(
                row.decision,
                BankStatementRow.Decision.ALREADY_RECORDED,
            )
            self.assertIsNone(row.transaction_id)
            self.assertIsNone(row.transfer_id)
            self.assertIsNone(row.receipt_id)

    def test_deleted_transfer_and_receipt_from_earlier_statement_not_flagged(
        self,
    ) -> None:
        tz = timezone.get_current_timezone()
        day = datetime(2026, 12, 18, 12, tzinfo=tz)
        ozon = Account.objects.create(
            user=self.user,
            name_account='Ozon',
            balance=Decimal('0.00'),
            currency='RUB',
        )
        seller = Seller.objects.create(user=self.user, name_seller='SIDYAKOVA')
        earlier = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='rosdorbank-23.pdf',
            file_hash='file-23',
        )
        transfer = TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=ozon,
            amount=Decimal('2034.00'),
            exchange_date=day,
        )
        receipt = Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=seller,
            operation_type=constants.RECEIPT_OPERATION_PURCHASE,
            total_sum=Decimal('2407.60'),
            receipt_date=day,
        )
        BankStatementRow.objects.create(
            upload=earlier,
            transfer=transfer,
            transaction_type='expense',
            transaction_date=day,
            amount=Decimal('2034.00'),
            source_row_position=0,
            decision=BankStatementRow.Decision.TRANSFERRED,
        )
        BankStatementRow.objects.create(
            upload=earlier,
            receipt=receipt,
            transaction_type='expense',
            transaction_date=day,
            amount=Decimal('2407.60'),
            source_row_position=1,
            decision=BankStatementRow.Decision.ALREADY_RECORDED,
        )
        transfer.delete()
        receipt.delete()

        row_transfer = BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type='expense',
            transaction_date=day,
            amount=Decimal('2034.00'),
            source_row_position=0,
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )
        row_receipt = BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type='expense',
            transaction_date=day,
            amount=Decimal('2407.60'),
            source_row_position=1,
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )

        duplicates = self.service.probable_duplicates(self.upload)
        self.assertNotIn(row_transfer.pk, duplicates)
        self.assertNotIn(row_receipt.pk, duplicates)

    def test_own_statement_transfer_and_receipt_not_flagged_for_same_file(
        self,
    ) -> None:
        tz = timezone.get_current_timezone()
        day = datetime(2026, 12, 18, 12, tzinfo=tz)
        ozon = Account.objects.create(
            user=self.user,
            name_account='Ozon',
            balance=Decimal('0.00'),
            currency='RUB',
        )
        seller = Seller.objects.create(user=self.user, name_seller='SIDYAKOVA')
        transfer = TransferMoneyLog.objects.create(
            user=self.user,
            from_account=self.account,
            to_account=ozon,
            amount=Decimal('2034.00'),
            exchange_date=day,
        )
        receipt = Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=seller,
            operation_type=constants.RECEIPT_OPERATION_PURCHASE,
            total_sum=Decimal('2407.60'),
            receipt_date=day,
        )
        BankStatementRow.objects.create(
            upload=self.upload,
            transfer=transfer,
            transaction_type='expense',
            transaction_date=day,
            amount=Decimal('2034.00'),
            source_row_position=0,
            decision=BankStatementRow.Decision.TRANSFERRED,
        )
        BankStatementRow.objects.create(
            upload=self.upload,
            receipt=receipt,
            transaction_type='expense',
            transaction_date=day,
            amount=Decimal('2407.60'),
            source_row_position=1,
            decision=BankStatementRow.Decision.ALREADY_RECORDED,
        )
        row_transfer = BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type='expense',
            transaction_date=day,
            amount=Decimal('2034.00'),
            source_row_position=2,
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )
        row_receipt = BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type='expense',
            transaction_date=day,
            amount=Decimal('2407.60'),
            source_row_position=3,
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )

        duplicates = self.service.probable_duplicates(self.upload)
        self.assertNotIn(row_transfer.pk, duplicates)
        self.assertNotIn(row_receipt.pk, duplicates)


OWN_NUMBER = '40817810000000000001'


class StatementOwnTransferTest(StatementMarkupFixture):
    other: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.other = Account.objects.create(
            user=cls.user,
            name_account='Накопительный',
            balance=Decimal('500.00'),
            currency='RUB',
            account_number=OWN_NUMBER,
        )

    def setUp(self) -> None:
        super().setUp()
        self.client.force_login(self.user)

    def _own_row(
        self,
        transaction_type: str = 'expense',
        counterparty: str = OWN_NUMBER,
        kind: str = 'own_c2c',
        position: int = 1,
    ) -> BankStatementRow:
        row = self._row(position, transaction_type, kind)
        row.counterparty_account = counterparty
        row.save(update_fields=['counterparty_account'])
        return row

    def test_expense_row_transfers_to_account_found_by_number(self) -> None:
        row = self._own_row()

        self._apply(row.pk, 'transfer', None)

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.other.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('900.00'))
        self.assertEqual(self.other.balance, Decimal('600.00'))
        self.assertEqual(row.decision, BankStatementRow.Decision.TRANSFERRED)
        transfer = row.transfer
        if transfer is None:
            self.fail('row is not linked to a transfer')
        self.assertEqual(transfer.from_account, self.account)
        self.assertEqual(transfer.to_account, self.other)
        self.assertIsNone(row.transaction)
        audit = row.decision_audits.get()
        self.assertEqual(
            audit.previous_decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertEqual(audit.decision, BankStatementRow.Decision.TRANSFERRED)
        self.assertEqual(audit.transfer, transfer)

    def test_transfer_keeps_known_bank_time(self) -> None:
        row = self._own_row()
        moment = datetime(
            2026,
            3,
            1,
            16,
            25,
            tzinfo=timezone.get_current_timezone(),
        )
        row.transaction_date = moment
        row.save(update_fields=['transaction_date'])

        self._apply(row.pk, 'transfer', None)

        row.refresh_from_db()
        transfer = row.transfer
        if transfer is None:
            self.fail('row is not linked to a transfer')
        local = timezone.localtime(transfer.exchange_date)
        self.assertEqual(local.date(), date(2026, 3, 1))
        self.assertEqual((local.hour, local.minute), (16, 25))

    def test_date_only_transfer_does_not_depend_on_markup_time(self) -> None:
        first = self._own_row(position=1)
        second = self._own_row(position=2)
        expected = datetime(
            2026,
            3,
            1,
            tzinfo=timezone.get_current_timezone(),
        )
        moments = []
        for row, hour in ((first, 9), (second, 20)):
            markup_time = timezone.now().replace(
                hour=hour,
                minute=0,
                second=0,
                microsecond=0,
            )
            with mock.patch(
                'django.utils.timezone.now',
                return_value=markup_time,
            ):
                self._apply(row.pk, 'transfer', None)
            row.refresh_from_db()
            transfer = row.transfer
            if transfer is None:
                self.fail('row is not linked to a transfer')
            moments.append(timezone.localtime(transfer.exchange_date))

        self.assertEqual(moments[0], expected)
        self.assertEqual(moments[1], expected)

    def test_income_row_transfers_from_chosen_account(self) -> None:
        row = self._own_row('income')

        self._apply(row.pk, 'transfer', None)

        self.account.refresh_from_db()
        self.other.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1100.00'))
        self.assertEqual(self.other.balance, Decimal('400.00'))

    def test_chosen_account_receives_the_counterparty_number(self) -> None:
        number = '40817810000000000002'
        row = self._own_row(counterparty=number)
        self.other.account_number = None
        self.other.save(update_fields=['account_number'])

        with self.assertRaises(StatementMarkupConflictError):
            self._apply(row.pk, 'transfer', None)
        self._apply(row.pk, 'transfer', self.other.pk)

        self.other.refresh_from_db()
        self.assertEqual(self.other.account_number, number)

    def test_chosen_account_with_other_number_is_rejected(self) -> None:
        row = self._own_row(counterparty='40817810000000000002')

        with self.assertRaises(StatementMarkupConflictError):
            self._apply(row.pk, 'transfer', self.other.pk)

        self.assertEqual(TransferMoneyLog.objects.count(), 0)

    def test_number_of_foreign_account_is_rejected(self) -> None:
        number = '40817810000000000002'
        stranger = User.objects.create_user(username='stranger', password='x')
        Account.objects.create(
            user=stranger,
            name_account='Чужой',
            balance=Decimal('0.00'),
            currency='RUB',
            account_number=number,
        )
        row = self._own_row(counterparty=number)
        mine = Account.objects.create(
            user=self.user,
            name_account='Мой',
            balance=Decimal('0.00'),
            currency='RUB',
        )

        with self.assertRaises(StatementMarkupConflictError):
            self._apply(row.pk, 'transfer', mine.pk)

    def test_transfer_to_credit_card_is_a_repayment(self) -> None:
        Account.objects.filter(pk=self.other.pk).update(
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            limit_credit=Decimal('1000.00'),
            balance=Decimal('300.00'),
        )
        row = self._own_row()

        self._apply(row.pk, 'transfer', None)

        self.other.refresh_from_db()
        self.assertEqual(self.other.balance, Decimal('400.00'))

    def test_unknown_row_transfers_to_chosen_account(self) -> None:
        row = self._own_row(counterparty='', kind='unknown')

        self._apply(row.pk, 'transfer', self.other.pk)

        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.TRANSFERRED)

    def test_card_row_cannot_be_a_transfer(self) -> None:
        row = self._own_row(kind='card')

        with self.assertRaises(StatementMarkupConflictError):
            self._apply(row.pk, 'transfer', self.other.pk)

    def test_same_account_is_rejected(self) -> None:
        row = self._own_row(counterparty='', kind='unknown')

        with self.assertRaises(StatementMarkupConflictError):
            self._apply(row.pk, 'transfer', self.account.pk)

    def test_transfer_is_one_markup_audit_operation(self) -> None:
        row = self._own_row()
        AuditLog.objects.all().delete()

        self._apply(row.pk, 'transfer', None)

        logs = AuditLog.objects.all()
        self.assertTrue(logs.exists())
        self.assertEqual(
            set(logs.values_list('kind', flat=True)),
            {AuditOperationKind.STATEMENT_MARKUP},
        )
        self.assertEqual(logs.values('operation_id').distinct().count(), 1)

    def test_deleting_the_transfer_reopens_the_row(self) -> None:
        row = self._own_row()
        self._apply(row.pk, 'transfer', None)
        row.refresh_from_db()
        if row.transfer is None:
            self.fail('row is not linked to a transfer')

        ApplicationContainer().finance_account.transfer_service().delete_transfer(
            transfer_id=row.transfer.pk,
            user=self.user,
        )

        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )

    def test_page_preselects_account_found_by_number(self) -> None:
        self._own_row()

        response = self.client.get(
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )

        self.assertContains(
            response,
            f'<option value="{self.other.pk}" selected>Накопительный',
        )

    def test_card_row_has_no_transfer_button(self) -> None:
        row = self._row(1)

        response = self.client.get(
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )

        self.assertNotContains(response, f'name="account-{row.pk}"')

    def test_decide_transfer_closes_row(self) -> None:
        row = self._own_row()

        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {'row': row.pk, f'account-{row.pk}': self.other.pk},
        )

        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.TRANSFERRED)


class StatementMarkupViewTest(StatementMarkupFixture):
    def setUp(self) -> None:
        super().setUp()
        self.client.force_login(self.user)

    def test_page_lists_rows_awaiting_markup(self) -> None:
        self._row(1)
        self._row(2, transaction_type='income')

        response = self.client.get(
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'ПЯТЁРОЧКА', count=2)

    def test_control_lists_deferred_row_in_existing_markup_screen(self) -> None:
        deferred = self._row(1)
        BankStatementRow.objects.filter(pk=deferred.pk).update(
            transaction_date=timezone.now(),
        )
        deferred.refresh_from_db()
        today = timezone.localdate()
        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_bulk',
                args=[self.upload.pk],
            ),
            {
                'rows': deferred.pk,
                f'defer-{deferred.pk}': 'on',
            },
        )

        params: dict[str, str | int] = {
            'account': self.account.pk,
            'period_start': today.replace(day=1).isoformat(),
            'period_end': today.isoformat(),
        }
        response = self.client.get(
            reverse('finance_account:accounting_control'),
            params,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['control'].rows.awaiting_markup, 1)
        self.assertContains(
            response,
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )
        self.assertContains(response, 'остаются нерешёнными')
        deferred.refresh_from_db()
        self.assertEqual(
            deferred.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )

    def test_other_user_gets_404(self) -> None:
        other = User.objects.create_user(username='other', password='x')
        self.client.force_login(other)

        response = self.client.get(
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )

        self.assertEqual(response.status_code, 404)

    def test_external_income_posts_to_statement_account(self) -> None:
        row = self._row(1, transaction_type='income', kind='unknown')
        category = self._category('Продажа вещей', 'income')
        page_url = reverse(
            'finance_account:bank_statement_markup',
            args=[self.upload.pk],
        )

        response = self.client.get(page_url)

        self.assertContains(response, 'Деньги поступят на счёт: РосДорБанк')
        self.assertContains(response, 'Со своего счёта…')
        self.assertContains(
            response,
            'От другого человека — выберите категорию дохода.',
        )
        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {'row': row.pk, f'category-{row.pk}': category.pk},
        )

        self.assertRedirects(response, page_url)
        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1100.00'))
        self.assertEqual(row.decision, BankStatementRow.Decision.NEW)
        movement = row.transaction
        if movement is None:
            self.fail('row is not linked to an income')
        self.assertEqual(movement.account, self.account)
        self.assertEqual(movement.category, category)
        self.assertEqual(movement.type, 'income')
        self.assertIsNone(row.transfer)
        self.assertFalse(TransferMoneyLog.objects.exists())

    def test_decide_post_posts_row(self) -> None:
        row = self._row(1)
        category = self._category('Продукты')

        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {'row': row.pk, f'category-{row.pk}': category.pk},
        )

        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.NEW)

    def test_decide_skip(self) -> None:
        row = self._row(1)

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {'row': row.pk, f'exclude-{row.pk}': EXCLUSION_CODE},
        )

        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.SKIPPED)

    def test_decide_applies_every_row_of_the_page_at_once(self) -> None:
        posted, skipped, untouched = self._row(1), self._row(2), self._row(3)
        category = self._category('Продукты')
        AuditLog.objects.all().delete()

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {
                'row': [posted.pk, skipped.pk, untouched.pk],
                f'category-{posted.pk}': category.pk,
                f'exclude-{skipped.pk}': EXCLUSION_CODE,
                f'category-{skipped.pk}': category.pk,
                f'category-{untouched.pk}': '',
            },
        )

        decisions = dict(
            BankStatementRow.objects.values_list('pk', 'decision'),
        )
        self.assertEqual(
            decisions,
            {
                posted.pk: BankStatementRow.Decision.NEW,
                skipped.pk: BankStatementRow.Decision.SKIPPED,
                untouched.pk: BankStatementRow.Decision.AWAITING_MARKUP,
            },
        )
        logs = AuditLog.objects.all()
        self.assertEqual(logs.values('operation_id').distinct().count(), 1)

    def test_decide_refund_option_posts_cancel_row_to_returns(self) -> None:
        row = self._row(1, transaction_type='income', kind='cancel')

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {'row': row.pk, f'category-{row.pk}': 'refund'},
        )

        row.refresh_from_db()
        if row.transaction is None:
            self.fail('row is not linked to a movement')
        self.assertEqual(row.transaction.category.name, 'Возвраты')

    def test_decide_many_counts_conflicting_rows(self) -> None:
        good, bad = self._row(1), self._row(2)
        category = self._category('Продукты')

        result = self.service.decide_many(
            self.upload.pk,
            self.user.pk,
            {good.pk: ('post', category.pk), bad.pk: ('post', None)},
        )

        self.assertEqual(result, (1, 1))
        bad.refresh_from_db()
        self.assertEqual(
            bad.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )

    def test_decide_ignores_rows_of_other_uploads(self) -> None:
        other_upload = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='other.pdf',
            status=BankStatementUpload.Status.AWAITING_CONFIRMATION,
        )
        row = self._row(1)
        row.upload = other_upload
        row.save(update_fields=['upload'])

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {'row': row.pk, f'exclude-{row.pk}': EXCLUSION_CODE},
        )

        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )

    def test_status_links_to_markup_screen(self) -> None:
        self._row(1)

        response = self.client.get(
            reverse(
                'finance_account:bank_statement_upload_status',
                args=[self.upload.pk],
            ),
        )

        self.assertEqual(
            response.json()['reconciliation_url'],
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )

    def test_history_links_to_markup_screen(self) -> None:
        self._row(1)

        response = self.client.get(
            reverse('finance_account:bank_statement_upload'),
        )

        self.assertContains(
            response,
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )


class StatementMarkupCategoryModalTest(StatementMarkupFixture):
    row: ClassVar[Any]
    url: ClassVar[str]

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.row = cls._row(1, transaction_type='expense')
        cls.url = reverse(
            'finance_account:bank_statement_markup_category',
            args=[cls.upload.pk, cls.row.pk],
        )

    def setUp(self) -> None:
        super().setUp()
        self.client.force_login(self.user)

    def test_modal_offers_parents_of_row_type_only(self) -> None:
        self._category('Еда')
        self._category('Зарплата', kind='income')

        response = self.client.get(self.url)

        self.assertContains(response, 'Еда')
        self.assertNotContains(response, 'Зарплата')

    def test_create_uses_row_type_and_selects_in_origin_row(self) -> None:
        parent = self._category('Еда')

        response = self.client.post(
            self.url,
            {'name': 'Кафе', 'parent_category': parent.pk, 'type': 'income'},
        )

        category = Category.objects.get(user=self.user, name='Кафе')
        self.assertEqual(category.type, 'expense')
        self.assertEqual(category.parent_category, parent)
        self.assertContains(response, f'value="{category.pk}" selected')
        self.assertContains(
            response,
            f'beforeend:#category-{self.row.pk}',
        )

    def test_invalid_form_keeps_modal_and_creates_nothing(self) -> None:
        self._category('Кафе')

        response = self.client.post(self.url, {'name': 'Кафе'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Category.objects.filter(name='Кафе').count(), 1)
        self.assertNotContains(response, 'hx-swap-oob')

    def test_close_returns_empty_body(self) -> None:
        response = self.client.get(f'{self.url}?close=1')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b'')

    def test_other_user_gets_404(self) -> None:
        other = User.objects.create_user(username='other', password='x')
        self.client.force_login(other)

        self.assertEqual(
            self.client.post(self.url, {'name': 'Х'}).status_code,
            404,
        )


class RememberedMerchantCategoryTest(StatementMarkupFixture):
    def _keyed(
        self,
        position: int,
        key: str = 'PYATEROCHKA',
        kind: str = 'card',
        transaction_type: str = 'expense',
    ) -> BankStatementRow:
        row = self._row(position, transaction_type, kind)
        row.merchant_key = key
        row.save(update_fields=['merchant_key'])
        return row

    def test_markup_remembers_last_category(self) -> None:
        first = self._category('Продукты')
        second = self._category('Хозтовары')

        self._apply(self._keyed(1).pk, 'post', first.pk)
        self._apply(self._keyed(2).pk, 'post', second.pk)

        memory = MerchantCategory.objects.get()
        self.assertEqual(memory.category, second)
        self.assertEqual(memory.merchant_key, 'PYATEROCHKA')

    def test_post_remembered_leaves_probable_duplicates_alone(self) -> None:
        category = self._category('Продукты')
        self._apply(self._keyed(1).pk, 'post', category.pk)
        row = self._keyed(2)
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type='expense',
            amount=Decimal('100.00'),
            date=datetime(2026, 3, 1, tzinfo=timezone.get_current_timezone()),
        )

        result = self.service.post_remembered(self.upload.pk, self.user.pk)

        self.assertEqual(result, (0, 0))
        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertEqual(self.service.remembered_categories(self.upload), {})

    def test_probable_duplicate_is_not_excluded_by_default(self) -> None:
        category = self._category('Продукты')
        duplicate = self._row(1)
        fresh = self._row(2, amount='250.00')
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type='expense',
            amount=Decimal('100.00'),
            date=datetime(2026, 3, 1, tzinfo=timezone.get_current_timezone()),
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )

        self.assertContains(response, 'Похоже, уже учтена')
        self.assertContains(response, f'name="exclude-{duplicate.pk}"')
        self.assertContains(response, f'name="exclude-{fresh.pk}"')
        self.assertContains(
            response,
            f'name="already-{duplicate.pk}" value="auto" checked',
        )
        self.assertContains(
            response,
            f'name="already-{fresh.pk}" value="manual">',
        )
        self.assertContains(response, f'name="defer-{duplicate.pk}">')
        self.assertNotContains(response, f'name="skip-{duplicate.pk}"')

    def test_type_is_part_of_the_key(self) -> None:
        expense = self._category('Продукты')
        income = self._category('Кэшбэк', 'income')

        self._apply(self._keyed(1).pk, 'post', expense.pk)
        self._apply(
            self._keyed(2, transaction_type='income').pk,
            'post',
            income.pk,
        )

        self.assertEqual(MerchantCategory.objects.count(), 2)

    def test_c2c_and_skip_remember_nothing(self) -> None:
        category = self._category('Подарки')

        self._apply(
            self._keyed(1, key='', kind='c2c').pk,
            'post',
            category.pk,
        )
        self._apply(self._keyed(2).pk, 'skip', EXCLUSION_CODE)

        self.assertFalse(MerchantCategory.objects.exists())

    def test_remembered_rows_map_pending_rows_to_category(self) -> None:
        category = self._category('Продукты')
        self._apply(self._keyed(1).pk, 'post', category.pk)
        known = self._keyed(2)
        self._keyed(3, key='OTHER')

        self.assertEqual(
            self.service.remembered_categories(self.upload),
            {known.pk: category.pk},
        )

    def test_rule_matches_a_row_through_the_normalized_key(self) -> None:
        category = self._category('Продукты')
        MerchantCategory.objects.create(
            user=self.user,
            merchant_key='PYATEROCHKA',
            transaction_type='expense',
            category=category,
        )
        row = self._keyed(1, key='PYATEROCHKA MOSCOW')

        self.assertEqual(
            self.service.remembered_categories(self.upload),
            {row.pk: category.pk},
        )

    def test_manual_posting_stores_the_normalized_key(self) -> None:
        category = self._category('Продукты')

        self._apply(
            self._keyed(1, key='PYATEROCHKA MOSCOW').pk,
            'post',
            category.pk,
        )

        stored = MerchantCategory.objects.values_list(
            'merchant_key',
            flat=True,
        )

        self.assertEqual(stored.get(), 'PYATEROCHKA')

    def test_post_remembered_posts_known_rows_as_one_operation(self) -> None:
        category = self._category('Продукты')
        self._apply(self._keyed(1).pk, 'post', category.pk)
        known = [self._keyed(2), self._keyed(3)]
        unknown = self._keyed(4, key='OTHER')
        AuditLog.objects.all().delete()

        posted = self.service.post_remembered(self.upload.pk, self.user.pk)

        self.assertEqual(posted, (2, 0))
        for row in known:
            row.refresh_from_db()
            self.assertEqual(row.decision, BankStatementRow.Decision.NEW)
            if row.transaction is None:
                self.fail('row is not linked to a movement')
            self.assertEqual(row.transaction.category, category)
        unknown.refresh_from_db()
        self.assertEqual(
            unknown.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertEqual(
            AuditLog.objects.values('operation_id').distinct().count(),
            1,
        )

    def test_post_remembered_skips_conflicting_rows(self) -> None:
        category = self._category('Продукты')
        self._apply(self._keyed(1).pk, 'post', category.pk)
        row = self._keyed(2)
        self.upload.expires_at = timezone.now()
        self.upload.save(update_fields=['expires_at'])

        result = self.service.post_remembered(self.upload.pk, self.user.pk)

        self.assertEqual(result, (0, 1))
        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )

    def test_page_preselects_remembered_category(self) -> None:
        category = self._category('Продукты')
        self._apply(self._keyed(1).pk, 'post', category.pk)
        self._keyed(2)
        self.client.force_login(self.user)

        response = self.client.get(
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )

        self.assertContains(response, f'value="{category.pk}" selected')
        self.assertContains(response, 'Провести все с подставленной')

    def test_post_remembered_view_posts_and_redirects(self) -> None:
        category = self._category('Продукты')
        self._apply(self._keyed(1).pk, 'post', category.pk)
        row = self._keyed(2)
        self.client.force_login(self.user)

        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_post_remembered',
                args=[self.upload.pk],
            ),
        )

        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.NEW)

    def test_post_remembered_view_honours_skip_marks(self) -> None:
        category = self._category('Продукты')
        self._apply(self._keyed(1).pk, 'post', category.pk)
        skipped, posted = self._keyed(2), self._keyed(3)
        self.client.force_login(self.user)

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_post_remembered',
                args=[self.upload.pk],
            ),
            {
                'row': [skipped.pk, posted.pk],
                f'exclude-{skipped.pk}': EXCLUSION_CODE,
            },
        )

        skipped.refresh_from_db()
        posted.refresh_from_db()
        self.assertEqual(skipped.decision, BankStatementRow.Decision.SKIPPED)
        self.assertEqual(posted.decision, BankStatementRow.Decision.NEW)

    def test_other_user_cannot_post_remembered(self) -> None:
        other = User.objects.create_user(username='other', password='x')
        self.client.force_login(other)

        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_post_remembered',
                args=[self.upload.pk],
            ),
        )

        self.assertEqual(response.status_code, 404)


class StatementMarkupRemindersTest(StatementMarkupFixture):
    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.upload.statement_closing_balance = Decimal('880.00')
        cls.upload.balance_moment = timezone.now()
        cls.upload.balance_currency = 'RUB'
        cls.upload.balance_type = BankStatementUpload.BalanceType.EXACT_MOMENT
        cls.upload.save()

    def test_discrepancy_appears_when_no_rows_await_markup(self) -> None:
        first = self._row(1)
        second = self._row(2)

        self._apply(first.pk, 'post', self._category('Еда').pk)
        self.upload.refresh_from_db()
        self.assertIsNone(self.upload.balance_discrepancy)

        self._apply(second.pk, 'skip', EXCLUSION_CODE)
        self.upload.refresh_from_db()
        self.assertEqual(self.upload.account_balance_after, Decimal('900.00'))
        self.assertEqual(self.upload.balance_discrepancy, Decimal('-20.00'))

    def test_discrepancy_needs_statement_closing_balance(self) -> None:
        self.upload.statement_closing_balance = None
        self.upload.save()
        row = self._row(1)

        self._apply(row.pk, 'skip', EXCLUSION_CODE)

        self.upload.refresh_from_db()
        self.assertIsNone(self.upload.balance_discrepancy)

    def test_awaiting_rows_expire_with_the_upload(self) -> None:
        row = self._row(1)
        self.assertGreater(
            self.upload.expires_at - timezone.now(),
            timedelta(days=constants.STATEMENT_RETENTION_DAYS - 1),
        )

        container = ApplicationContainer()
        cleaned = (
            container.users.bank_statement_retention_service().cleanup_expired(
                self.upload.expires_at,
            )
        )

        self.assertEqual(cleaned, 1)
        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.EXPIRED)

    def test_pending_count_ignores_other_users_and_expired(self) -> None:
        self._row(1)
        self._row(2)
        expired = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='old.pdf',
            expires_at=timezone.now() - timedelta(days=1),
        )
        BankStatementRow.objects.create(
            upload=expired,
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )
        newer = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='newer.pdf',
            expires_at=self.upload.expires_at,
        )
        BankStatementRow.objects.create(
            upload=newer,
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )

        count, upload_id = self.service.pending_summary(self.user.pk)

        self.assertEqual((count, upload_id), (1, newer.pk))
        self.assertEqual(self.service.pending_summary(999999), (0, None))


class DashboardMarkupReminderTest(StatementMarkupFixture):
    def setUp(self) -> None:
        super().setUp()
        self.client.force_login(self.user)

    def test_banner_links_to_markup_screen(self) -> None:
        self._row(1)
        self._row(2)

        response = self.client.get(reverse('users:dashboard'))

        self.assertContains(response, '2 строки ждут разметки')
        self.assertContains(
            response,
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )

    def test_banner_uses_russian_plural_forms(self) -> None:
        for count, text in ((1, '1 строка ждёт'), (3, '3 строки ждут')):
            BankStatementRow.objects.all().delete()
            for position in range(count):
                self._row(position)

            response = self.client.get(reverse('users:dashboard'))

            self.assertContains(response, f'{text} разметки')

    def test_no_banner_without_pending_rows(self) -> None:
        response = self.client.get(reverse('users:dashboard'))

        self.assertNotContains(response, 'ждут разметки')


class StatementBulkMarkupTest(StatementMarkupFixture):
    def test_posts_all_rows_in_one_audit_operation(self) -> None:
        rows = [self._row(1), self._row(2)]
        category = self._category('Продукты')
        AuditLog.objects.all().delete()

        self.service.post_many(
            [row.pk for row in rows],
            self.user.pk,
            category.pk,
        )

        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('800.00'))
        self.assertEqual(
            Transaction.objects.filter(category=category).count(),
            2,
        )
        logs = AuditLog.objects.all()
        self.assertEqual(
            set(logs.values_list('kind', flat=True)),
            {AuditOperationKind.STATEMENT_MARKUP},
        )
        self.assertEqual(logs.values('operation_id').distinct().count(), 1)

    def test_post_many_finalizes_upload_once(self) -> None:
        rows = [self._row(1), self._row(2), self._row(3)]
        category = self._category('Продукты')

        with mock.patch.object(
            self.service,
            '_finalize',
            wraps=self.service._finalize,
        ) as finalize_spy:
            self.service.post_many(
                [row.pk for row in rows],
                self.user.pk,
                category.pk,
            )

        self.assertEqual(finalize_spy.call_count, 1)

    def test_mixed_directions_are_rejected_without_changes(self) -> None:
        rows = [self._row(1), self._row(2, transaction_type='income')]
        category = self._category('Продукты')

        with self.assertRaises(StatementMarkupConflictError):
            self.service.post_many(
                [row.pk for row in rows],
                self.user.pk,
                category.pk,
            )

        self.assertFalse(Transaction.objects.exists())

    def test_own_transfer_row_is_rejected(self) -> None:
        rows = [self._row(1), self._row(2, kind='own_c2c')]
        category = self._category('Продукты')

        with self.assertRaises(StatementMarkupConflictError):
            self.service.post_many(
                [row.pk for row in rows],
                self.user.pk,
                category.pk,
            )

        self.assertFalse(Transaction.objects.exists())

    def test_already_decided_row_rolls_everything_back(self) -> None:
        first, second = self._row(1), self._row(2)
        self._apply(second.pk, 'skip', EXCLUSION_CODE)
        category = self._category('Продукты')

        with self.assertRaises(StatementMarkupConflictError):
            self.service.post_many(
                [first.pk, second.pk],
                self.user.pk,
                category.pk,
            )

        first.refresh_from_db()
        self.assertEqual(
            first.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )

    def test_category_of_other_direction_is_rejected(self) -> None:
        row = self._row(1)
        category = self._category('Зарплата', 'income')

        with self.assertRaises(StatementMarkupConflictError):
            self.service.post_many([row.pk], self.user.pk, category.pk)

    def test_empty_selection_is_rejected(self) -> None:
        with self.assertRaises(StatementMarkupConflictError):
            self.service.post_many([], self.user.pk, None)

    def test_foreign_row_is_rejected(self) -> None:
        other = User.objects.create_user(username='other', password='x')
        row = self._row(1)
        category = self._category('Продукты')

        with self.assertRaises(StatementMarkupConflictError):
            self.service.post_many([row.pk], other.pk, category.pk)

    def test_bulk_view_posts_selected_rows(self) -> None:
        self.client.force_login(self.user)
        rows = [self._row(1), self._row(2)]
        category = self._category('Продукты')

        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_bulk',
                args=[self.upload.pk],
            ),
            {'rows': [row.pk for row in rows], 'category': category.pk},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            BankStatementRow.objects.filter(
                decision=BankStatementRow.Decision.NEW,
            ).count(),
            2,
        )

    def test_bulk_view_honours_skip_marks(self) -> None:
        self.client.force_login(self.user)
        skipped, posted = self._row(1), self._row(2)
        category = self._category('Продукты')

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_bulk',
                args=[self.upload.pk],
            ),
            {
                'row': [skipped.pk, posted.pk],
                'rows': [skipped.pk, posted.pk],
                'category': category.pk,
                f'exclude-{skipped.pk}': EXCLUSION_CODE,
            },
        )

        skipped.refresh_from_db()
        posted.refresh_from_db()
        self.assertEqual(skipped.decision, BankStatementRow.Decision.SKIPPED)
        self.assertEqual(posted.decision, BankStatementRow.Decision.NEW)
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('900.00'))

    def test_every_page_action_submits_the_skip_marks(self) -> None:
        self.client.force_login(self.user)
        row = self._row(1)

        response = self.client.get(
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )

        bulk_url = reverse(
            'finance_account:bank_statement_markup_bulk',
            args=[self.upload.pk],
        )
        self.assertContains(response, 'id="markup-form"')
        self.assertContains(response, f'formaction="{bulk_url}"')
        self.assertNotContains(response, 'form="bulk-form"')
        self.assertContains(response, f'name="exclude-{row.pk}"')

    def test_bulk_view_without_selection_changes_nothing(self) -> None:
        self.client.force_login(self.user)
        row = self._row(1)

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_bulk',
                args=[self.upload.pk],
            ),
            {'category': self._category('Продукты').pk},
        )

        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )

    def test_page_has_checkboxes_but_not_for_own_transfers(self) -> None:
        self.client.force_login(self.user)
        card = self._row(1)
        own = self._row(2, kind='own_c2c')

        response = self.client.get(
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )

        self.assertContains(response, f'name="rows" value="{card.pk}"')
        self.assertNotContains(response, f'name="rows" value="{own.pk}"')


class StatementRowExclusionTest(StatementMarkupFixture):
    """Exclusion, undo and legacy skip behavior of a RosDorBank row."""

    def _exclude(
        self,
        row: BankStatementRow,
        code: str = EXCLUSION_CODE,
    ) -> None:
        self._apply(row.pk, 'skip', code)

    def test_deferred_row_does_not_move_money_and_stays_a_problem(self) -> None:
        deferred = self._row(1)
        posted = self._row(2, amount='50.00')

        self._apply(posted.pk, 'post', self._category('Еда').pk)

        deferred.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            deferred.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertIn(
            deferred.pk,
            self.service.pending_rows(self.upload).values_list(
                'pk',
                flat=True,
            ),
        )
        self.assertEqual(self.account.balance, Decimal('950.00'))
        self.assertEqual(Transaction.objects.count(), 1)

    def test_deferred_duplicate_is_not_posted_in_bulk(self) -> None:
        category = self._category('Продукты')
        duplicate = self._row(1)
        fresh = self._row(2, amount='250.00')
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type='expense',
            amount=Decimal('100.00'),
            date=datetime(2026, 3, 1, tzinfo=timezone.get_current_timezone()),
        )
        self.client.force_login(self.user)

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_bulk',
                args=[self.upload.pk],
            ),
            {
                'row': [duplicate.pk, fresh.pk],
                'rows': [duplicate.pk, fresh.pk],
                'category': category.pk,
                f'defer-{duplicate.pk}': 'on',
            },
        )

        duplicate.refresh_from_db()
        fresh.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            duplicate.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertEqual(fresh.decision, BankStatementRow.Decision.NEW)
        self.assertEqual(self.account.balance, Decimal('750.00'))

    def test_exclusion_requires_an_approved_code(self) -> None:
        row = self._row(1)
        for code in ('', 'PARSE_ERROR', 'ALREADY_ACCOUNTED'):
            with self.assertRaises(StatementMarkupConflictError):
                self._exclude(row, code)

        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertEqual(row.exclusion_code, '')
        self.assertIsNone(row.decided_at)
        self.assertFalse(BankStatementDecisionAudit.objects.exists())
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.00'))

    def test_each_approved_code_adds_history_and_a_caveat(self) -> None:
        for position, code in enumerate(
            BankStatementRow.ExclusionCode.values,
            start=1,
        ):
            row = self._row(position)

            self._exclude(row, code)

            row.refresh_from_db()
            self.assertEqual(row.decision, BankStatementRow.Decision.SKIPPED)
            self.assertEqual(row.exclusion_code, code)
            self.assertIsNotNone(row.decided_at)
            audit = BankStatementDecisionAudit.objects.get(row=row)
            self.assertEqual(audit.actor_id, self.user.pk)
            self.assertEqual(audit.exclusion_code, code)
            self.assertIsNotNone(audit.created_at)
            self.assertNotIn(
                row.pk,
                self.service.pending_rows(self.upload).values_list(
                    'pk',
                    flat=True,
                ),
            )
            self.assertIn(
                row.pk,
                self.service.confirmed_exclusions(self.upload).values_list(
                    'pk',
                    flat=True,
                ),
            )

        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertFalse(Transaction.objects.exists())

    def test_exclusion_is_visible_as_a_caveat_not_a_problem(self) -> None:
        row = self._row(1)
        self._exclude(row)
        self.client.force_login(self.user)

        response = self.client.get(
            reverse(
                'finance_account:bank_statement_reconciliation',
                args=[self.upload.pk],
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Оговорки полноты')
        self.assertContains(response, 'Нефинансовая запись банка')
        self.assertEqual(
            list(response.context['exclusions'].values_list('pk', flat=True)),
            [row.pk],
        )
        self.assertFalse(response.context['legacy_skips'].exists())
        self.assertNotIn(
            row.pk,
            [item.pk for item in response.context['page_obj']],
        )

    def test_reconciliation_page_loads_project_statement_styles(self) -> None:
        row = self._row(1)
        self._exclude(row)
        self.client.force_login(self.user)

        response = self.client.get(
            reverse(
                'finance_account:bank_statement_reconciliation',
                args=[self.upload.pk],
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'transactions/css/transactions.css')
        self.assertContains(response, 'finance_account/css/bank-statement.css')
        self.assertContains(response, 'finances-app statement-markup')
        self.assertContains(response, 'composer-card markup-exclusions')
        self.assertNotContains(response, 'bg-blue-600')
        self.assertRegex(
            response.content.decode(),
            r'<script\s+nonce="[^"]*"\s+src="[^"]*bank-statement-reconciliation\.js',
        )

    def test_undo_exclusion_returns_the_row_without_money(self) -> None:
        self.upload.statement_closing_balance = Decimal('1000.00')
        self.upload.balance_moment = timezone.now()
        self.upload.balance_currency = 'RUB'
        self.upload.balance_type = BankStatementUpload.BalanceType.EXACT_MOMENT
        self.upload.save()
        row = self._row(1)
        self._exclude(row)
        self.upload.refresh_from_db()
        self.assertEqual(
            self.upload.balance_discrepancy,
            Decimal('0.00'),
        )

        self.service.undo_exclusion(row.pk, self.user.pk)

        row.refresh_from_db()
        self.upload.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertEqual(row.exclusion_code, '')
        self.assertIsNone(row.decided_at)
        self.assertIsNone(row.transaction)
        self.assertIsNone(row.transfer)
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertFalse(Transaction.objects.exists())
        self.assertIn(
            row.pk,
            self.service.pending_rows(self.upload).values_list(
                'pk',
                flat=True,
            ),
        )
        self.assertEqual(
            self.upload.status,
            BankStatementUpload.Status.AWAITING_CONFIRMATION,
        )
        self.assertIsNone(self.upload.account_balance_after)
        self.assertIsNone(self.upload.balance_discrepancy)
        audits = list(BankStatementDecisionAudit.objects.filter(row=row))
        self.assertEqual(len(audits), 2)
        undo = audits[-1]
        self.assertEqual(
            undo.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertEqual(
            undo.previous_decision,
            BankStatementRow.Decision.SKIPPED,
        )
        self.assertEqual(undo.exclusion_code, EXCLUSION_CODE)
        self.assertEqual(undo.actor_id, self.user.pk)

    def test_undo_view_returns_the_row_and_rejects_another_upload(
        self,
    ) -> None:
        row = self._row(1)
        self._exclude(row)
        other = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file='other.pdf',
        )
        self.client.force_login(self.user)
        url = reverse(
            'finance_account:bank_statement_markup_undo_exclusion',
            args=[self.upload.pk, row.pk],
        )

        wrong = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_undo_exclusion',
                args=[other.pk, row.pk],
            ),
        )
        response = self.client.post(url)
        repeated = self.client.post(url)

        self.assertEqual(wrong.status_code, 404)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(repeated.status_code, 302)
        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertIsNone(row.transaction)

    def test_legacy_skip_needs_review_and_can_be_undone(self) -> None:
        row = self._row(1)
        BankStatementRow.objects.filter(pk=row.pk).update(
            decision=BankStatementRow.Decision.SKIPPED,
            decided_at=timezone.now(),
        )
        row.refresh_from_db()
        self.assertIn(
            row.pk,
            self.service.legacy_skipped_rows(self.upload).values_list(
                'pk',
                flat=True,
            ),
        )
        self.assertFalse(
            self.service.confirmed_exclusions(self.upload).exists(),
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )

        self.assertContains(response, 'Требует проверки')
        self.assertContains(response, 'ПЯТЁРОЧКА')

        self.service.undo_exclusion(row.pk, self.user.pk)

        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertIsNone(row.decided_at)

    def test_invalid_transition_changes_neither_money_nor_audit(self) -> None:
        row = self._row(1)
        category = self._category('Продукты')
        self._apply(row.pk, 'post', category.pk)
        audits = BankStatementDecisionAudit.objects.filter(row=row).count()

        with self.assertRaises(StatementMarkupConflictError):
            self._exclude(row)
        with self.assertRaises(StatementMarkupConflictError):
            self.service.undo_exclusion(row.pk, self.user.pk)

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.NEW)
        self.assertEqual(row.exclusion_code, '')
        self.assertIsNotNone(row.transaction)
        self.assertEqual(self.account.balance, Decimal('900.00'))
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(
            BankStatementDecisionAudit.objects.filter(row=row).count(),
            audits,
        )

    def test_linked_decision_requires_a_concrete_movement(self) -> None:
        row = self._row(1)
        BankStatementRow.objects.filter(pk=row.pk).update(
            decision=BankStatementRow.Decision.PENDING,
        )
        row.refresh_from_db()
        service = (
            ApplicationContainer().users.bank_statement_reconciliation_service()
        )

        with self.assertRaises(InvalidReconciliationDecisionError):
            service.decide(row.pk, 'linked', self.user.pk)

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.PENDING)
        self.assertIsNone(row.transaction)
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(BankStatementDecisionAudit.objects.exists())


class StatementAlreadyRecordedTest(StatementMarkupFixture):
    """Rows the user already recorded leave markup without any money."""

    def _manual_movement(self, amount: str = '100.00') -> Transaction:
        return Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self._category(f'Продукты {amount}'),
            type='expense',
            amount=Decimal(amount),
            date=datetime(2026, 3, 1, tzinfo=timezone.get_current_timezone()),
        )

    def _receipt(self, amount: str = '100.00') -> Receipt:
        return Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=Seller.objects.create(
                user=self.user,
                name_seller='Пятёрочка',
            ),
            operation_type=constants.RECEIPT_OPERATION_PURCHASE,
            total_sum=Decimal(amount),
            receipt_date=datetime(
                2026,
                3,
                1,
                15,
                tzinfo=timezone.get_current_timezone(),
            ),
        )

    def _markup_url(self) -> str:
        return reverse(
            'finance_account:bank_statement_markup',
            args=[self.upload.pk],
        )

    def _close_duplicates(self, follow: bool = False) -> Any:
        return self.client.post(
            reverse(
                'finance_account:bank_statement_markup_close_duplicates',
                args=[self.upload.pk],
            ),
            follow=follow,
        )

    def test_already_recorded_row_links_the_manual_movement(self) -> None:
        row = self._row(1)
        movement = self._manual_movement()
        self.account.refresh_from_db()

        result = self.service.decide_many(
            self.upload.pk,
            self.user.pk,
            {row.pk: ('linked', None)},
        )

        self.assertEqual(result, (1, 0))
        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.LINKED)
        self.assertEqual(row.transaction, movement)
        self.assertIsNone(row.transfer)
        self.assertIsNotNone(row.decided_at)
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertNotIn(
            row.pk,
            self.service.pending_rows(self.upload).values_list(
                'pk',
                flat=True,
            ),
        )
        audit = BankStatementDecisionAudit.objects.get(row=row)
        self.assertEqual(audit.decision, BankStatementRow.Decision.LINKED)
        self.assertEqual(audit.transaction, movement)
        self.assertEqual(audit.actor_id, self.user.pk)

    def test_already_recorded_row_without_a_match_creates_nothing(self) -> None:
        row = self._row(1)

        self._apply(row.pk, 'linked', None)

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.ALREADY_RECORDED,
        )
        self.assertIsNone(row.transaction)
        self.assertIsNone(row.transfer)
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertFalse(Transaction.objects.exists())

    def test_receipt_match_keeps_the_receipt_without_a_movement(self) -> None:
        row = self._row(1)
        receipt = self._receipt()

        self._apply(row.pk, 'linked', None)

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.ALREADY_RECORDED,
        )
        self.assertEqual(row.receipt, receipt)
        self.assertIsNone(row.transaction)
        self.assertIsNone(row.transfer)
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertFalse(Transaction.objects.exists())

    def test_deleting_the_receipt_reopens_the_row(self) -> None:
        row = self._row(1)
        receipt = self._receipt()
        self._apply(row.pk, 'linked', None)

        (
            ApplicationContainer()
            .receipts.receipt_deleter_service()
            .delete_receipt(user=self.user, receipt=receipt)
        )

        row.refresh_from_db()
        self.upload.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertIsNone(row.receipt_id)
        self.assertIsNone(row.decided_at)
        self.assertEqual(
            self.upload.status,
            BankStatementUpload.Status.AWAITING_CONFIRMATION,
        )
        self.assertEqual(self.upload.linked_count, 0)
        audit = BankStatementDecisionAudit.objects.filter(row=row).latest('pk')
        self.assertEqual(
            audit.previous_decision,
            BankStatementRow.Decision.ALREADY_RECORDED,
        )
        self.assertEqual(
            audit.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )

    def test_revision_returns_a_markup_row_to_markup(self) -> None:
        row = self._row(1)
        movement = self._manual_movement()
        self._apply(row.pk, 'linked', None)
        revision = (
            ApplicationContainer().users.bank_statement_reconciliation_service()
        )

        revision.revise_linked_to_new(row.pk, self.user.pk)

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertIsNone(row.transaction_id)
        self.assertIsNone(row.decided_at)
        self.assertTrue(Transaction.objects.filter(pk=movement.pk).exists())
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        audit = BankStatementDecisionAudit.objects.filter(row=row).latest('pk')
        self.assertEqual(
            audit.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )

    def test_lost_auto_tick_keeps_the_row_queued(self) -> None:
        self.client.force_login(self.user)
        row = self._row(1)
        movement = self._manual_movement()
        page = self.client.get(self._markup_url())
        self.assertContains(
            page,
            f'name="already-{row.pk}" value="auto" checked',
        )

        Transaction.objects.filter(pk=movement.pk).delete()
        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {'row': row.pk, f'already-{row.pk}': 'auto'},
        )

        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertIsNone(row.transaction_id)
        self.assertFalse(Transaction.objects.exists())

    def test_lost_auto_tick_does_not_drop_other_decisions(self) -> None:
        self.client.force_login(self.user)
        stale = self._row(1)
        excluded = self._row(2, amount='250.00')
        movement = self._manual_movement()

        Transaction.objects.filter(pk=movement.pk).delete()
        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {
                'row': [stale.pk, excluded.pk],
                f'already-{stale.pk}': 'auto',
                f'exclude-{excluded.pk}': EXCLUSION_CODE,
            },
        )

        stale.refresh_from_db()
        excluded.refresh_from_db()
        self.assertEqual(
            stale.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertEqual(excluded.decision, BankStatementRow.Decision.SKIPPED)
        self.assertEqual(excluded.exclusion_code, EXCLUSION_CODE)

    def test_editing_the_receipt_reopens_the_row(self) -> None:
        row = self._row(1)
        receipt = self._receipt()
        self._apply(row.pk, 'linked', None)
        form = ReceiptForm(
            data={
                'seller': receipt.seller_id,
                'retail_place': '',
                'account': receipt.account_id,
                'receipt_date': '2026-03-02T15:00',
                'number_receipt': 1,
                'operation_type': constants.RECEIPT_OPERATION_PURCHASE,
                'nds10': '0',
                'nds20': '0',
                'total_sum': str(receipt.total_sum),
            },
            instance=receipt,
        )
        seller_id = receipt.seller_id
        if seller_id is None:
            self.fail('receipt has no seller')
        cast('Any', form.fields['account']).queryset = Account.objects.filter(
            pk=receipt.account_id,
        )
        cast('Any', form.fields['seller']).queryset = Seller.objects.filter(
            pk=seller_id,
        )
        if not form.is_valid():
            self.fail(f'receipt form is invalid: {form.errors}')
        formset = ProductFormSet(
            data={
                'form-TOTAL_FORMS': '0',
                'form-INITIAL_FORMS': '0',
                'form-MIN_NUM_FORMS': '0',
                'form-MAX_NUM_FORMS': '1000',
            },
            form_kwargs={'user': self.user},
        )
        if not formset.is_valid():
            self.fail(f'product formset is invalid: {formset.errors}')

        (
            ApplicationContainer()
            .receipts.receipt_updater_service()
            .update_receipt(
                user=self.user,
                receipt=receipt,
                form=form,
                product_formset=formset,
            )
        )

        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertIsNone(row.receipt_id)

    def test_stale_match_under_the_lock_keeps_the_row_queued(self) -> None:
        row = self._row(1)
        movement = self._manual_movement('250.00')
        stale = ProbableDuplicate(
            label='Продукты',
            kind=RecordedMovement.TRANSACTION,
            movement_id=movement.pk,
        )

        with (
            mock.patch.object(
                type(self.service),
                'probable_duplicates',
                return_value={row.pk: stale},
            ),
            self.assertRaises(StatementMarkupConflictError),
        ):
            self._apply(row.pk, 'linked', 'auto')

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertIsNone(row.transaction_id)
        self.assertEqual(self.account.balance, Decimal('1000.00'))

    def test_mass_button_does_not_reuse_a_receipt(self) -> None:
        self.client.force_login(self.user)
        first = self._row(1)
        second = self._row(2)
        receipt = self._receipt()

        page = self.client.get(self._markup_url())
        self._close_duplicates()
        self._close_duplicates()

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertContains(page, 'Отметить как учтённые')
        self.assertEqual(
            (first.decision, first.receipt),
            (BankStatementRow.Decision.ALREADY_RECORDED, receipt),
        )
        self.assertEqual(
            second.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertIsNone(second.receipt)

    def test_page_ticks_already_recorded_for_a_duplicate(self) -> None:
        self.client.force_login(self.user)
        duplicate = self._row(1)
        fresh = self._row(2, amount='250.00')
        self._manual_movement()

        response = self.client.get(self._markup_url())

        self.assertContains(
            response,
            f'name="already-{duplicate.pk}" value="auto" checked',
        )
        self.assertNotContains(response, f'name="already-{fresh.pk}" checked')
        self.assertNotContains(response, f'name="defer-{duplicate.pk}" checked')

    def test_decide_closes_a_row_ticked_already_recorded(self) -> None:
        self.client.force_login(self.user)
        row = self._row(1)
        movement = self._manual_movement()
        category = self._category('Продукты')

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {
                'row': row.pk,
                f'category-{row.pk}': category.pk,
                f'already-{row.pk}': 'on',
            },
        )

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.LINKED)
        self.assertEqual(row.transaction, movement)
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(Transaction.objects.count(), 1)

    def test_decide_keeps_a_deferred_row_unresolved(self) -> None:
        self.client.force_login(self.user)
        row = self._row(1)
        excluded = self._row(2, amount='250.00')
        self._manual_movement()

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {
                'row': [row.pk, excluded.pk],
                f'already-{row.pk}': 'auto',
                f'defer-{row.pk}': 'on',
                f'exclude-{excluded.pk}': EXCLUSION_CODE,
            },
        )

        row.refresh_from_db()
        excluded.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertIsNone(row.transaction_id)
        self.assertEqual(
            excluded.decision,
            BankStatementRow.Decision.SKIPPED,
        )
        self.assertEqual(excluded.exclusion_code, EXCLUSION_CODE)
        self.assertEqual(self.account.balance, Decimal('1000.00'))

    def test_bulk_view_keeps_a_deferred_row_unresolved(self) -> None:
        self.client.force_login(self.user)
        row = self._row(1)
        self._manual_movement()
        category = self._category('Продукты')

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_bulk',
                args=[self.upload.pk],
            ),
            {
                'row': row.pk,
                'rows': row.pk,
                'category': category.pk,
                f'already-{row.pk}': 'auto',
                f'defer-{row.pk}': 'on',
            },
        )

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertIsNone(row.transaction_id)
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(Transaction.objects.count(), 1)

    def test_decide_with_only_a_deferred_row_asks_for_no_category(
        self,
    ) -> None:
        self.client.force_login(self.user)
        row = self._row(1)

        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {'row': row.pk, f'defer-{row.pk}': 'on'},
            follow=True,
        )

        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertNotContains(response, 'Выберите категорию')

    def test_empty_submit_still_asks_for_a_category(self) -> None:
        self.client.force_login(self.user)
        row = self._row(1)

        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {'row': row.pk},
            follow=True,
        )

        self.assertContains(response, 'Выберите категорию')

    def test_mass_button_skips_a_deferred_duplicate(self) -> None:
        self.client.force_login(self.user)
        deferred = self._row(1)
        closed = self._row(2, amount='250.00')
        self._manual_movement()
        self._manual_movement('250.00')

        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_close_duplicates',
                args=[self.upload.pk],
            ),
            {
                'row': [deferred.pk, closed.pk],
                f'defer-{deferred.pk}': 'on',
            },
            follow=True,
        )

        deferred.refresh_from_db()
        closed.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            deferred.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertIsNone(deferred.transaction_id)
        self.assertEqual(closed.decision, BankStatementRow.Decision.LINKED)
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertContains(response, 'Отмечено уже учтённых строк: 1')

    def test_mass_button_does_not_lock_a_deferred_duplicate(self) -> None:
        self.client.force_login(self.user)
        deferred = self._row(1)
        closed = self._row(2, amount='250.00')
        self._manual_movement()
        self._manual_movement('250.00')

        with mock.patch.object(
            type(self.service),
            '_lock_links',
            return_value={},
        ) as lock_links:
            self.client.post(
                reverse(
                    'finance_account:bank_statement_markup_close_duplicates',
                    args=[self.upload.pk],
                ),
                {
                    'row': [deferred.pk, closed.pk],
                    f'defer-{deferred.pk}': 'on',
                },
            )

        links = lock_links.call_args.args[1]
        self.assertEqual(set(links), {closed.pk})

    def test_bulk_view_leaves_an_already_recorded_row_unposted(self) -> None:
        self.client.force_login(self.user)
        recorded = self._row(1)
        fresh = self._row(2, amount='250.00')
        self._manual_movement()
        category = self._category('Продукты')

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_bulk',
                args=[self.upload.pk],
            ),
            {
                'row': [recorded.pk, fresh.pk],
                'rows': [recorded.pk, fresh.pk],
                'category': category.pk,
                f'already-{recorded.pk}': 'on',
            },
        )

        recorded.refresh_from_db()
        fresh.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(recorded.decision, BankStatementRow.Decision.LINKED)
        self.assertIsNotNone(recorded.transaction)
        self.assertEqual(fresh.decision, BankStatementRow.Decision.NEW)
        self.assertEqual(self.account.balance, Decimal('750.00'))
        self.assertEqual(Transaction.objects.count(), 2)

    def test_header_offers_the_mass_button_for_found_duplicates(self) -> None:
        self.client.force_login(self.user)
        self._row(1)
        self._row(2, amount='250.00')
        self._manual_movement()

        response = self.client.get(self._markup_url())

        close_url = reverse(
            'finance_account:bank_statement_markup_close_duplicates',
            args=[self.upload.pk],
        )
        self.assertContains(response, 'Отметить как учтённые</button>')
        self.assertNotContains(response, 'Отметить как учтённые (')
        self.assertContains(
            response,
            f'form="markup-form" formaction="{close_url}"',
        )

    def test_header_hides_the_mass_button_without_duplicates(self) -> None:
        self.client.force_login(self.user)
        self._row(1)

        response = self.client.get(self._markup_url())

        self.assertNotContains(response, 'Отметить как учтённые')

    def test_mass_button_closes_every_found_duplicate(self) -> None:
        self.client.force_login(self.user)
        first = self._row(1)
        second = self._row(2, amount='250.00')
        fresh = self._row(3, amount='640.00')
        self._manual_movement()
        self._manual_movement('250.00')

        response = self._close_duplicates(follow=True)

        self.account.refresh_from_db()
        self.assertEqual(
            dict(BankStatementRow.objects.values_list('pk', 'decision')),
            {
                first.pk: BankStatementRow.Decision.LINKED,
                second.pk: BankStatementRow.Decision.LINKED,
                fresh.pk: BankStatementRow.Decision.AWAITING_MARKUP,
            },
        )
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(Transaction.objects.count(), 2)
        self.assertContains(response, 'Отмечено уже учтённых строк: 2')

    def test_mass_button_closes_one_of_two_identical_rows(self) -> None:
        self.client.force_login(self.user)
        first = self._row(1)
        second = self._row(2)
        movement = self._manual_movement()

        page = self.client.get(self._markup_url())
        response = self._close_duplicates(follow=True)

        first.refresh_from_db()
        second.refresh_from_db()
        self.account.refresh_from_db()
        self.assertContains(page, 'Отметить как учтённые')
        self.assertEqual(
            (first.decision, first.transaction),
            (BankStatementRow.Decision.LINKED, movement),
        )
        self.assertEqual(
            second.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertContains(response, 'Отмечено уже учтённых строк: 1')
        self.assertEqual(self.account.balance, Decimal('1000.00'))

    def test_mass_button_does_not_reuse_a_linked_movement(self) -> None:
        self.client.force_login(self.user)
        first = self._row(1)
        second = self._row(2)
        movement = self._manual_movement()

        self._close_duplicates()
        self._close_duplicates()

        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(
            (first.decision, first.transaction),
            (BankStatementRow.Decision.LINKED, movement),
        )
        self.assertEqual(
            second.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )

    def test_already_recorded_row_counts_as_resolved(self) -> None:
        row = self._row(1)

        self._apply(row.pk, 'linked', None)

        self.upload.refresh_from_db()
        self.assertEqual(self.upload.linked_count, 1)
        self.assertEqual(
            self.upload.status,
            BankStatementUpload.Status.COMPLETED,
        )

    def test_mass_button_closes_nothing_without_duplicates(self) -> None:
        self.client.force_login(self.user)
        row = self._row(1)

        self._close_duplicates()

        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertFalse(Transaction.objects.exists())

    def test_mass_button_rejects_another_users_upload(self) -> None:
        foreign = BankStatementUpload.objects.create(
            user=User.objects.create_user(username='other', password='x'),
            account=self.account,
            pdf_file='foreign.pdf',
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_close_duplicates',
                args=[foreign.pk],
            ),
        )

        self.assertEqual(response.status_code, 404)

    def test_deleting_the_linked_movement_reopens_the_row(self) -> None:
        row = self._row(1)
        movement = self._manual_movement()
        self._apply(row.pk, 'linked', None)
        row.refresh_from_db()
        if row.transaction is None:
            self.fail('row is not linked to the movement')

        (
            ApplicationContainer()
            .transactions.transaction_service()
            .delete_transaction(user=self.user, transaction_obj=movement)
        )

        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        audit = BankStatementDecisionAudit.objects.filter(row=row).latest('pk')
        self.assertEqual(
            audit.previous_decision,
            BankStatementRow.Decision.LINKED,
        )


class MarkupSuggestionTest(StatementMarkupFixture):
    """The markup screen explains the category it offers for a row."""

    def _suggestions(self) -> dict[int, MarkupSuggestion]:
        return cast(
            'dict[int, MarkupSuggestion]',
            self.service.suggestions(self.upload),
        )

    def _suggestion(self, row: BankStatementRow) -> MarkupSuggestion:
        suggestions = self._suggestions()
        if row.pk not in suggestions:
            self.fail(f'row {row.pk} has no suggestion')
        return suggestions[row.pk]

    def test_exact_rule_names_the_remembered_merchant(self) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('PYATEROCHKA', groceries)
        row = self._merchant_row(1)

        suggestion = self._suggestion(row)

        self.assertEqual(
            suggestion.source,
            MerchantSuggestionSource.EXACT_RULE,
        )
        self.assertEqual(suggestion.category_id, groceries.pk)
        self.assertTrue(suggestion.can_bulk_post)
        self.assertEqual(suggestion.policy, MerchantMemoryPolicy.REMEMBER)
        self.assertEqual(suggestion.candidates, ())
        self.assertIn('Запомнено для PYATEROCHKA', suggestion.reason)

    def test_similar_merchant_names_the_found_key(self) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('PYATEROCHKA M', groceries)
        row = self._merchant_row(1)

        suggestion = self._suggestion(row)

        self.assertEqual(
            suggestion.source,
            MerchantSuggestionSource.SIMILAR_MERCHANT,
        )
        self.assertEqual(suggestion.category_id, groceries.pk)
        self.assertFalse(suggestion.can_bulk_post)
        self.assertEqual(suggestion.policy, MerchantMemoryPolicy.REMEMBER)
        self.assertIn(
            'Похоже на PYATEROCHKA M — проверьте категорию',
            suggestion.reason,
        )

    def test_ambiguous_match_offers_candidates_without_a_category(self) -> None:
        pharmacy = self._category('Аптека')
        groceries = self._category('Продукты')
        self._merchant_rule('APTEKA GORZDRAV 1', pharmacy)
        self._merchant_rule('APTEKA GORZDRAV 2', groceries)
        row = self._merchant_row(1, key='APTEKA GORZDRAV')

        suggestion = self._suggestion(row)

        self.assertEqual(
            suggestion.source,
            MerchantSuggestionSource.SIMILAR_MERCHANT,
        )
        self.assertIsNone(suggestion.category_id)
        self.assertEqual(
            {candidate.category_id for candidate in suggestion.candidates},
            {pharmacy.pk, groceries.pk},
        )
        self.assertIn('Несколько похожих вариантов', suggestion.reason)

    def test_bank_hint_offers_the_matching_category(self) -> None:
        groceries = self._category('Продукты')
        row = self._merchant_row(1, key='KOFEYNYA SHTOL', bank_hint='Продукты')

        suggestion = self._suggestion(row)

        self.assertEqual(suggestion.source, MerchantSuggestionSource.BANK_HINT)
        self.assertEqual(suggestion.category_id, groceries.pk)
        self.assertEqual(suggestion.policy, MerchantMemoryPolicy.REMEMBER)
        self.assertIn('По подсказке банка', suggestion.reason)

    def test_universal_marketplace_asks_for_a_manual_choice(self) -> None:
        row = self._merchant_row(1, key='OZON')

        suggestion = self._suggestion(row)

        self.assertEqual(
            suggestion.source,
            MerchantSuggestionSource.UNIVERSAL_MERCHANT,
        )
        self.assertIsNone(suggestion.category_id)
        self.assertEqual(suggestion.policy, MerchantMemoryPolicy.ONCE)
        self.assertIn('Универсальный магазин', suggestion.reason)

    def test_always_ask_rule_offers_no_category(self) -> None:
        self._merchant_rule(
            'PYATEROCHKA',
            self._category('Продукты'),
            mode=MerchantCategory.Mode.ALWAYS_ASK,
        )
        row = self._merchant_row(1)

        suggestion = self._suggestion(row)

        self.assertEqual(
            suggestion.source,
            MerchantSuggestionSource.ALWAYS_ASK,
        )
        self.assertIsNone(suggestion.category_id)
        self.assertEqual(suggestion.policy, MerchantMemoryPolicy.ONCE)
        self.assertIn(
            'Вы просили всегда спрашивать категорию для PYATEROCHKA',
            suggestion.reason,
        )

    def test_remembered_categories_keep_only_exact_rules(self) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('PYATEROCHKA', groceries)
        self._merchant_rule('APTEKA GORZDRAV 1', self._category('Аптека'))
        exact = self._merchant_row(1)

        self._merchant_row(2, key='APTEKA GORZDRAV')
        self._merchant_row(3, key='KOFEYNYA SHTOL', bank_hint='Продукты')
        self._merchant_row(4, key='OZON')

        self.assertEqual(
            self.service.remembered_categories(self.upload),
            {exact.pk: groceries.pk},
        )

    def test_universal_merchant_rule_is_never_bulk_posted(self) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('OZON', groceries)
        row = self._merchant_row(1, key='OZON')

        suggestion = self._suggestion(row)

        self.assertEqual(
            suggestion.source,
            MerchantSuggestionSource.EXACT_RULE,
        )
        self.assertEqual(suggestion.category_id, groceries.pk)
        self.assertFalse(suggestion.can_bulk_post)
        self.assertEqual(suggestion.policy, MerchantMemoryPolicy.ONCE)
        self.assertEqual(self.service.remembered_categories(self.upload), {})

    def test_keyless_row_keeps_the_bank_hint_without_a_policy(self) -> None:
        groceries = self._category('Продукты')
        row = self._merchant_row(1, key='', bank_hint='Продукты')

        suggestion = self._suggestion(row)

        self.assertEqual(suggestion.source, MerchantSuggestionSource.BANK_HINT)
        self.assertEqual(suggestion.category_id, groceries.pk)
        self.assertEqual(suggestion.policy, '')
        self.assertIn('По подсказке банка', suggestion.reason)

    def test_uncategorized_label_is_not_a_bank_hint(self) -> None:
        """A stored absent label is never offered as a hint."""
        self._category('Без категории')
        row = self._merchant_row(
            1,
            key='KOFEYNYA SHTOL',
            bank_hint='Без категории',
        )

        suggestion = self._suggestion(row)

        self.assertEqual(suggestion.source, MerchantSuggestionSource.NONE)
        self.assertIsNone(suggestion.category_id)

    def test_suggestions_cover_only_the_rows_asked_for(self) -> None:
        first = self._merchant_row(1)
        self._merchant_row(2, amount='101.00', key='CH50103')

        suggestions = self.service.suggestions(self.upload, [first])

        self.assertEqual(list(suggestions), [first.pk])

    def test_remembered_categories_need_no_similarity_search(self) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('PYATEROCHKA', groceries)
        self._merchant_row(1)
        recorder = CaptureQueriesContext(connection)

        with recorder:
            found = self.service.remembered_categories(self.upload)

        self.assertEqual(list(found.values()), [groceries.pk])
        similarity_searches = [
            query['sql']
            for query in recorder.captured_queries
            if " % '" in query['sql']
        ]
        self.assertEqual(similarity_searches, [])

    def test_person_transfer_and_keyless_rows_get_no_suggestion(self) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('PETROV PETR', groceries)
        person = self._merchant_row(1, key='PETROV PETR', kind='c2c')
        keyless = self._merchant_row(2, key='')

        suggestions = self.service.suggestions(self.upload)

        self.assertNotIn(person.pk, suggestions)
        self.assertNotIn(keyless.pk, suggestions)


class StatementPostRememberedStrictnessTest(StatementMarkupFixture):
    def test_post_remembered_keeps_only_exact_rules(self) -> None:
        groceries = self._category('Продукты')
        pharmacy = self._category('Аптека')
        self._merchant_rule('PYATEROCHKA', groceries)
        self._merchant_rule('APTEKA GORZDRAV 1', pharmacy)
        self._merchant_rule(
            'LENTA SUPER',
            mode=MerchantCategory.Mode.ALWAYS_ASK,
        )
        self._merchant_rule('OZON', groceries)
        exact = self._merchant_row(1, amount='101.00')
        similar = self._merchant_row(2, key='APTEKA GORZDRAV', amount='102.00')
        hinted = self._merchant_row(
            3,
            key='KOFEYNYA SHTOL',
            amount='103.00',
            bank_hint='Продукты',
        )
        universal = self._merchant_row(4, key='OZON', amount='104.00')
        asked = self._merchant_row(5, key='LENTA SUPER', amount='105.00')
        duplicate = self._merchant_row(6, amount='106.00')
        deferred = self._merchant_row(7, amount='107.00')
        recorded = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=groceries,
            type='expense',
            amount=Decimal('106.00'),
            date=datetime(2026, 3, 1, tzinfo=timezone.get_current_timezone()),
        )

        posted, skipped = self.service.post_remembered(
            self.upload.pk,
            self.user.pk,
            {deferred.pk},
        )

        self.assertEqual((posted, skipped), (1, 1))
        unchanged = [similar, hinted, universal, asked, duplicate, deferred]
        for row in unchanged:
            row.refresh_from_db()
            self.assertEqual(
                row.decision,
                BankStatementRow.Decision.AWAITING_MARKUP,
            )
        exact.refresh_from_db()
        self.assertEqual(exact.decision, BankStatementRow.Decision.NEW)
        if exact.transaction is None:
            self.fail('posted row is not linked to a movement')
        self.assertEqual(exact.transaction.category, groceries)
        self.assertEqual(
            Transaction.objects.exclude(pk=recorded.pk).count(),
            1,
        )


class StatementPostRememberedLockTest(StatementMarkupFixture):
    """The mass button posts what it read while nobody can change it."""

    def test_mass_posting_locks_the_proven_rules(self) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('PYATEROCHKA', groceries)
        self._merchant_row(1)
        recorder = CaptureQueriesContext(connection)

        with recorder:
            posted, skipped = self.service.post_remembered(
                self.upload.pk,
                self.user.pk,
            )

        self.assertEqual((posted, skipped), (1, 0))
        locking_queries = [
            query['sql']
            for query in recorder.captured_queries
            if 'FOR UPDATE' in query['sql']
        ]
        rule_locks = [
            sql for sql in locking_queries if 'users_merchantcategory' in sql
        ]
        self.assertEqual(len(rule_locks), 1)
        self.assertIn('ORDER BY', rule_locks[0])
        account_locks = [
            sql
            for sql in locking_queries
            if '"account"' in sql and 'users_merchantcategory' not in sql
        ]
        self.assertTrue(account_locks, locking_queries)
        self.assertLess(
            locking_queries.index(account_locks[0]),
            locking_queries.index(rule_locks[0]),
        )

    def test_reading_the_mass_button_locks_nothing(self) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('PYATEROCHKA', groceries)
        self._merchant_row(1)
        recorder = CaptureQueriesContext(connection)

        with recorder:
            self.service.remembered_categories(self.upload)

        self.assertEqual(
            [
                query['sql']
                for query in recorder.captured_queries
                if 'FOR UPDATE' in query['sql']
            ],
            [],
        )

    def test_the_memory_of_a_merchant_is_not_rewritten_by_the_mass_button(
        self,
    ) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('PYATEROCHKA', groceries)
        row = self._merchant_row(1)

        self.service.post_remembered(self.upload.pk, self.user.pk)

        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.NEW)
        rule = MerchantCategory.objects.get()
        self.assertEqual(rule.mode, MerchantCategory.Mode.REMEMBER)
        self.assertEqual(rule.category, groceries)


class StatementMemoryPolicyTest(StatementMarkupFixture):
    def _post(
        self,
        row: BankStatementRow,
        category: Category,
        policy: str | None = None,
    ) -> BankStatementRow:
        policies = None if policy is None else {row.pk: policy}
        decided, failed = self.service.decide_many(
            self.upload.pk,
            self.user.pk,
            {row.pk: ('post', category.pk)},
            policies=policies,
        )
        self.assertEqual((decided, failed), (1, 0))
        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.NEW)
        return row

    def test_once_policy_posts_without_a_rule(self) -> None:
        row = self._merchant_row(1)
        category = self._category('Продукты')

        self._post(row, category, MerchantMemoryPolicy.ONCE)

        self.assertFalse(MerchantCategory.objects.exists())

    def test_remember_policy_stores_the_exact_rule(self) -> None:
        row = self._merchant_row(1, key='OZONRU')
        category = self._category('Продукты')

        self._post(row, category, MerchantMemoryPolicy.REMEMBER)

        rule = MerchantCategory.objects.get()
        self.assertEqual(rule.merchant_key, 'OZON')
        self.assertEqual(rule.category, category)
        self.assertEqual(rule.mode, MerchantCategory.Mode.REMEMBER)

    def test_missing_policy_keeps_remembering(self) -> None:
        row = self._merchant_row(1)
        category = self._category('Продукты')

        self._post(row, category)

        rule = MerchantCategory.objects.get()
        self.assertEqual(rule.category, category)

    def test_unreadable_policy_uses_the_merchant_default(self) -> None:
        row = self._merchant_row(1)
        category = self._category('Продукты')

        self._post(row, category, 'tampered')

        rule = MerchantCategory.objects.get()
        self.assertEqual(rule.category, category)

    def test_default_of_an_always_ask_merchant_is_once(self) -> None:
        self._merchant_rule(
            'PYATEROCHKA',
            mode=MerchantCategory.Mode.ALWAYS_ASK,
        )
        row = self._merchant_row(1)
        category = self._category('Продукты')

        self._post(row, category)

        rule = MerchantCategory.objects.get()
        self.assertEqual(rule.mode, MerchantCategory.Mode.ALWAYS_ASK)
        self.assertIsNone(rule.category)

    def test_default_of_a_universal_merchant_is_once(self) -> None:
        groceries = self._category('Продукты')
        pharmacy = self._category('Аптека')
        self._merchant_rule('OZON', groceries)
        row = self._merchant_row(1, key='OZON')

        self._post(row, pharmacy)

        rule = MerchantCategory.objects.get(merchant_key='OZON')
        self.assertEqual(rule.category, groceries)

    def test_always_ask_policy_stores_the_mode(self) -> None:
        row = self._merchant_row(1)
        category = self._category('Продукты')

        self._post(row, category, MerchantMemoryPolicy.ALWAYS_ASK)

        rule = MerchantCategory.objects.get()
        self.assertEqual(rule.mode, MerchantCategory.Mode.ALWAYS_ASK)
        self.assertIsNone(rule.category)
        following = self._merchant_row(2, amount='101.00')
        self.assertEqual(self.service.remembered_categories(self.upload), {})
        suggestion = self.service.suggestions(self.upload)[following.pk]
        self.assertEqual(
            suggestion.source,
            MerchantSuggestionSource.ALWAYS_ASK,
        )

    def test_similar_merchant_remembered_becomes_an_exact_rule(self) -> None:
        groceries = self._category('Продукты')
        pharmacy = self._category('Аптека')
        self._merchant_rule('PYATEROCHKA M', groceries)
        row = self._merchant_row(1)
        before = self.service.suggestions(self.upload)[row.pk]
        self.assertEqual(
            before.source,
            MerchantSuggestionSource.SIMILAR_MERCHANT,
        )

        self._post(row, pharmacy, MerchantMemoryPolicy.REMEMBER)

        rule = MerchantCategory.objects.get(merchant_key='PYATEROCHKA')
        self.assertEqual(rule.category, pharmacy)
        following = self._merchant_row(2, amount='101.00')
        after = self.service.suggestions(self.upload)[following.pk]
        self.assertEqual(after.source, MerchantSuggestionSource.EXACT_RULE)
        self.assertEqual(after.category_id, pharmacy.pk)

    def test_new_category_keeps_the_posted_movement(self) -> None:
        groceries = self._category('Продукты')
        pharmacy = self._category('Аптека')
        first = self._post(
            self._merchant_row(1),
            groceries,
            MerchantMemoryPolicy.REMEMBER,
        )
        movement = first.transaction
        if movement is None:
            self.fail('posted row is not linked to a movement')

        second = self._merchant_row(2, amount='101.00')
        self._post(second, pharmacy, MerchantMemoryPolicy.REMEMBER)

        movement.refresh_from_db()
        if second.transaction is None:
            self.fail('second row is not linked to a movement')
        self.assertEqual(movement.category, groceries)
        self.assertEqual(second.transaction.category, pharmacy)
        self.assertEqual(
            MerchantCategory.objects.get(merchant_key='PYATEROCHKA').category,
            pharmacy,
        )

    def test_person_transfer_is_never_remembered(self) -> None:
        row = self._merchant_row(1, key='', kind='c2c')
        category = self._category('Подарки')

        self._post(row, category, MerchantMemoryPolicy.REMEMBER)

        self.assertFalse(MerchantCategory.objects.exists())


class MarkupSuggestionViewTest(StatementMarkupFixture):
    def setUp(self) -> None:
        super().setUp()
        self.client.force_login(self.user)

    def _page(self) -> Any:
        return self.client.get(
            reverse(
                'finance_account:bank_statement_markup',
                args=[self.upload.pk],
            ),
        )

    def test_page_shows_the_reason_of_every_suggestion(self) -> None:
        groceries = self._category('Продукты')
        pharmacy = self._category('Аптека')
        self._merchant_rule('PYATEROCHKA', groceries)
        self._merchant_rule('APTEKA GORZDRAV 1', pharmacy)
        self._merchant_rule(
            'LENTA SUPER',
            mode=MerchantCategory.Mode.ALWAYS_ASK,
        )
        self._merchant_row(1, amount='101.00')
        self._merchant_row(
            2,
            key='APTEKA GORZDRAV',
            amount='105.00',
        )
        self._merchant_row(
            3,
            key='KOFEYNYA SHTOL',
            amount='102.00',
            bank_hint='Продукты',
        )
        self._merchant_row(4, key='OZON', amount='103.00')
        self._merchant_row(5, key='LENTA SUPER', amount='104.00')

        response = self._page()

        self.assertContains(response, 'Запомнено для PYATEROCHKA')
        self.assertContains(response, 'Похоже на APTEKA GORZDRAV 1')
        self.assertContains(response, 'По подсказке банка')
        self.assertContains(
            response,
            'Универсальный магазин — выберите категорию вручную',
        )
        self.assertContains(
            response,
            'Вы просили всегда спрашивать категорию для LENTA SUPER',
        )

    def test_ambiguous_match_keeps_the_select_empty_with_buttons(self) -> None:
        pharmacy = self._category('Аптека')
        groceries = self._category('Продукты')
        self._merchant_rule('APTEKA GORZDRAV 1', pharmacy)
        self._merchant_rule('APTEKA GORZDRAV 2', groceries)
        row = self._merchant_row(1, key='APTEKA GORZDRAV')

        response = self._page()

        self.assertContains(
            response,
            f'data-category-select="category-{row.pk}"',
            count=2,
        )
        self.assertContains(response, f'data-category-value="{pharmacy.pk}"')
        self.assertContains(response, f'data-category-value="{groceries.pk}"')
        self.assertContains(
            response,
            f'<option value="{pharmacy.pk}">Аптека</option>',
        )
        self.assertContains(response, 'Несколько похожих вариантов')

    def test_page_preselects_a_confident_similar_category(self) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('PYATEROCHKA M', groceries)
        self._merchant_row(1)

        response = self._page()

        self.assertContains(
            response,
            f'<option value="{groceries.pk}" selected>Продукты</option>',
        )
        self.assertContains(response, 'Похоже на PYATEROCHKA M')

    def test_page_prechecks_only_unrecorded_rows_with_matched_category(
        self,
    ) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('PYATEROCHKA', groceries)
        matched = self._merchant_row(1, amount='101.00')
        unmatched = self._merchant_row(2, key='UNKNOWN SHOP', amount='102.00')
        duplicate = self._merchant_row(3, amount='103.00')
        if duplicate.transaction_date is None:
            self.fail('duplicate row has no transaction_date')
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=groceries,
            type='expense',
            amount=Decimal('103.00'),
            date=duplicate.transaction_date,
        )
        posted = self._merchant_row(4, amount='104.00')
        posted.decision = BankStatementRow.Decision.NEW
        posted.save(update_fields=['decision'])
        own_transfer = self._merchant_row(
            5,
            key='PYATEROCHKA',
            kind='own_c2c',
            amount='105.00',
        )

        response = self._page()

        self.assertContains(
            response,
            f'name="rows" value="{matched.pk}" class="bulk-row" '
            'aria-label="Выбрать строку" checked>',
        )
        self.assertContains(
            response,
            f'name="rows" value="{unmatched.pk}" class="bulk-row" '
            'aria-label="Выбрать строку">',
        )
        self.assertContains(
            response,
            f'name="rows" value="{duplicate.pk}" class="bulk-row" '
            'aria-label="Выбрать строку">',
        )
        self.assertNotContains(
            response,
            f'value="{posted.pk}" class="bulk-row"',
        )
        self.assertNotContains(
            response,
            f'value="{own_transfer.pk}" class="bulk-row"',
        )

    def test_page_offers_the_memory_policy_of_a_merchant_row(self) -> None:
        plain = self._merchant_row(1, amount='101.00')
        universal = self._merchant_row(2, key='OZON', amount='102.00')

        response = self._page()

        self.assertContains(response, f'name="memory-{plain.pk}"')
        self.assertContains(response, f'name="memory-{universal.pk}"')
        self.assertContains(response, '<option value="remember" selected>')

    def test_page_defaults_a_universal_merchant_to_once(self) -> None:
        universal = self._merchant_row(1, key='OZON')

        response = self._page()

        self.assertContains(response, f'name="memory-{universal.pk}"')
        self.assertContains(
            response,
            '<option value="once" selected>Только для этой операции</option>',
        )
        self.assertNotContains(
            response,
            '<option value="remember" selected>',
        )

    def test_page_has_no_memory_policy_for_a_person_transfer(self) -> None:
        person = self._merchant_row(1, key='PETROV PETR', kind='c2c')

        response = self._page()

        self.assertNotContains(response, f'name="memory-{person.pk}"')

    def test_page_shows_a_bank_hint_of_a_keyless_row(self) -> None:
        self._category('Продукты')
        row = self._merchant_row(1, key='', bank_hint='Продукты')

        response = self._page()

        self.assertContains(response, 'По подсказке банка')
        self.assertNotContains(response, f'name="memory-{row.pk}"')

    def test_page_never_counts_a_universal_merchant_for_the_mass_button(
        self,
    ) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('OZON', groceries)
        universal = self._merchant_row(1, key='OZON')

        response = self._page()

        self.assertContains(response, f'name="memory-{universal.pk}"')
        self.assertContains(
            response,
            '<option value="once" selected>Только для этой операции</option>',
        )
        self.assertNotContains(response, 'Провести все с подставленной')

    def test_page_does_not_count_a_probable_duplicate(self) -> None:
        groceries = self._category('Продукты')
        self._merchant_rule('PYATEROCHKA', groceries)
        self._merchant_row(1)
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=groceries,
            type='expense',
            amount=Decimal('100.00'),
            date=datetime(2026, 3, 1, tzinfo=timezone.get_current_timezone()),
        )

        response = self._page()

        self.assertNotContains(response, 'Провести все с подставленной')

    def test_page_loads_the_markup_bundle_without_inline_handlers(self) -> None:
        self._merchant_row(1)

        response = self._page()

        self.assertContains(response, 'js/dist/pages/bank-statement-markup.js')
        self.assertNotContains(response, 'onclick=')
        self.assertNotContains(response, "getElementById('markup-form')")

    def test_decide_honours_the_chosen_policy(self) -> None:
        row = self._merchant_row(1)
        category = self._category('Продукты')

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {
                'row': row.pk,
                f'category-{row.pk}': category.pk,
                f'memory-{row.pk}': MerchantMemoryPolicy.ONCE,
            },
        )

        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.NEW)
        self.assertFalse(MerchantCategory.objects.exists())

    def test_decide_stores_the_always_ask_policy(self) -> None:
        row = self._merchant_row(1)
        category = self._category('Продукты')

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {
                'row': row.pk,
                f'category-{row.pk}': category.pk,
                f'memory-{row.pk}': MerchantMemoryPolicy.ALWAYS_ASK,
            },
        )

        rule = MerchantCategory.objects.get()
        self.assertEqual(rule.mode, MerchantCategory.Mode.ALWAYS_ASK)
        self.assertIsNone(rule.category)

    def test_bulk_action_honours_the_chosen_policy(self) -> None:
        row = self._merchant_row(1)
        category = self._category('Продукты')

        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_bulk',
                args=[self.upload.pk],
            ),
            {
                'row': [row.pk],
                'rows': [row.pk],
                'category': category.pk,
                f'memory-{row.pk}': MerchantMemoryPolicy.ONCE,
            },
        )

        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.NEW)
        self.assertFalse(MerchantCategory.objects.exists())


class StatementMarkupAfterRetentionTest(TestCase):
    """A replayed statement offers its open rows the same categories.

    Retention removes every bank-derived field, so the suggestions of the
    reopened rows can only come from the merchant keys the replay restores
    — and the replay must not post a row that is already recorded.
    """

    fixtures: list[str] = ['users.yaml']
    statement = 'rosdorbank_statement.pdf'

    user: ClassVar[User]
    account: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.get(pk=1)
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='РосДорБанк',
            balance=Decimal('1000.00'),
            currency='RUB',
        )

    def setUp(self) -> None:
        self.pdf = (
            Path(__file__).parent / 'fixtures' / self.statement
        ).read_bytes()
        self.upload = BankStatementUpload.objects.create(
            user=self.user,
            account=self.account,
            pdf_file=SimpleUploadedFile(
                self.statement,
                self.pdf,
                content_type='application/pdf',
            ),
            file_hash=sha256(self.pdf).hexdigest(),
        )
        self.service = ApplicationContainer().users.statement_markup_service()
        process_bank_statement_task.apply(args=[self.upload.pk])

    def _row(self, merchant_key_text: str) -> BankStatementRow:
        found = BankStatementRow.objects.filter(
            upload=self.upload,
            merchant_key=merchant_key_text,
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        ).first()
        if found is None:
            self.fail(f'no open row of {merchant_key_text}')
        return found

    def _keep(
        self,
        row: BankStatementRow,
        category: Category,
    ) -> BankStatementRow:
        decided, failed = self.service.decide_many(
            row.upload_id,
            self.user.pk,
            {row.pk: ('post', category.pk)},
            policies={row.pk: MerchantMemoryPolicy.ONCE},
        )
        self.assertEqual((decided, failed), (1, 0))
        return BankStatementRow.objects.get(pk=row.pk)

    def _replay(self) -> None:
        BankStatementUpload.objects.filter(pk=self.upload.pk).update(
            expires_at=timezone.now(),
        )
        cleaner = (
            ApplicationContainer().users.bank_statement_retention_service()
        )
        self.upload.refresh_from_db()
        with self.captureOnCommitCallbacks(execute=True):
            cleaned = cleaner.cleanup_expired(self.upload.expires_at)
        self.assertEqual(cleaned, 1)
        self.client.force_login(self.user)
        with mock.patch(
            'hasta_la_vista_money.finance_account.bank_statement_views'
            '.process_bank_statement_task',
        ) as task:
            response = self.client.post(
                reverse('finance_account:bank_statement_upload'),
                {
                    'account': self.account.pk,
                    'pdf_file': SimpleUploadedFile(
                        self.statement,
                        self.pdf,
                        content_type='application/pdf',
                    ),
                },
            )
        self.assertEqual(response.status_code, 302)
        upload_id, run_id = task.delay.call_args.args
        process_bank_statement_task.apply(args=[upload_id, run_id])
        self.upload.refresh_from_db()

    def test_open_rows_get_their_suggestions_again_without_duplicates(
        self,
    ) -> None:
        self.category = Category.objects.create(
            user=self.user,
            name='Продукты',
            type='expense',
        )
        MerchantCategory.objects.create(
            user=self.user,
            merchant_key='STRELKACARD',
            transaction_type='expense',
            category=self.category,
        )
        remembered_row = self._row('STRELKACARD')
        kept = self._keep(self._row('АПТЕКА'), self.category)
        kept_movement = kept.transaction
        if kept_movement is None:
            self.fail('posted row is not linked to a movement')
        self.assertEqual(
            self.service.suggestions(self.upload)[remembered_row.pk].source,
            MerchantSuggestionSource.EXACT_RULE,
        )
        open_before = BankStatementRow.objects.filter(
            upload=self.upload,
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        ).count()

        self._replay()

        self.assertEqual(
            BankStatementRow.objects.filter(
                upload=self.upload,
                decision=BankStatementRow.Decision.AWAITING_MARKUP,
            ).count(),
            open_before,
        )
        suggestions = self.service.suggestions(self.upload)
        restored = suggestions[remembered_row.pk]
        self.assertEqual(
            restored.source,
            MerchantSuggestionSource.EXACT_RULE,
        )
        self.assertEqual(restored.category_id, self.category.pk)
        self.assertIn('Запомнено для STRELKACARD', restored.reason)
        transferred = BankStatementRow.objects.filter(
            upload=self.upload,
            kind='c2c',
        ).first()
        if transferred is None:
            self.fail('the statement has no person transfer')
        self.assertNotIn(transferred.pk, suggestions)
        kept.refresh_from_db()
        self.assertEqual(kept.decision, BankStatementRow.Decision.NEW)
        self.assertEqual(kept.transaction, kept_movement)
        self.assertEqual(
            Transaction.objects.filter(account=self.account).count(),
            1,
        )

    def test_mass_button_posts_a_reopened_row_only_once(self) -> None:
        self.category = Category.objects.create(
            user=self.user,
            name='Продукты',
            type='expense',
        )
        MerchantCategory.objects.create(
            user=self.user,
            merchant_key='STRELKACARD',
            transaction_type='expense',
            category=self.category,
        )

        self._replay()

        self.assertEqual(
            self.service.post_remembered(self.upload.pk, self.user.pk),
            (1, 0),
        )
        self.assertEqual(
            self.service.post_remembered(self.upload.pk, self.user.pk),
            (0, 0),
        )
        self.assertEqual(
            Transaction.objects.filter(account=self.account).count(),
            1,
        )

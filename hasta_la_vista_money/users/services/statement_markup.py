from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Final

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Model, Q, QuerySet
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import (
    Account,
    TransferMoneyLog,
)
from hasta_la_vista_money.finance_account.repositories import (
    AccountRepository,
    TransferMoneyLogRepository,
)
from hasta_la_vista_money.finance_account.services.balance_service import (
    BalanceService,
)
from hasta_la_vista_money.finance_account.validators import (
    validate_same_currency,
)
from hasta_la_vista_money.receipts.models import OPERATION_TYPES, Receipt
from hasta_la_vista_money.receipts.services.receipt_creator import (
    receipt_balance_delta,
)
from hasta_la_vista_money.recurring.protocols import (
    PlannedOperationActionServiceProtocol,
)
from hasta_la_vista_money.system.models import AuditOperationKind
from hasta_la_vista_money.system.services.audit_context import audit_operation
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import (
    BankStatementDecisionAudit,
    BankStatementRow,
    BankStatementUpload,
    MerchantCategory,
    User,
)
from hasta_la_vista_money.users.protocols.services import (
    StatementBalanceVerificationServiceProtocol,
)
from hasta_la_vista_money.users.repositories.statement_row_repository import (
    StatementRowRepository,
)
from hasta_la_vista_money.users.repositories.transfer_matching import (
    TRANSFER_DATE_WINDOW,
    local_row_date,
)
from hasta_la_vista_money.users.services.bank_statement import (
    RosDorBankRowKind,
)
from hasta_la_vista_money.users.services.bank_statement_reconciliation import (
    BankStatementReconciliationService,
    row_uses_calendar_date,
)
from hasta_la_vista_money.users.services.merchant_key import merchant_key

AUTO_LINK: Final = 'auto'
REFUND_CATEGORY_NAME: Final = 'Возвраты'
_NO_MERCHANT_KINDS: Final = frozenset(
    {RosDorBankRowKind.C2C, RosDorBankRowKind.OWN_C2C},
)


class RecordedMovement(StrEnum):
    """Kind of record that already carries a statement row."""

    TRANSACTION = 'transaction'
    TRANSFER = 'transfer'
    RECEIPT = 'receipt'


@dataclass(frozen=True)
class ProbableDuplicate:
    """Record the user already made for a pending statement row.

    A ``claimed`` movement already closes a row of another statement: the
    same purchase can arrive in two files, so it is evidence here but
    keeps its own row and never gets a second link.
    """

    label: str
    kind: RecordedMovement
    movement_id: int
    claimed: bool = False


def _claimed(
    links: dict[int, ProbableDuplicate],
    kind: RecordedMovement,
) -> set[int]:
    """Return the ids of this kind the page wants to rely on."""
    return {found.movement_id for found in links.values() if found.kind == kind}


@dataclass(frozen=True)
class MatchKey:
    """Fields a recorded movement must keep to close a statement row."""

    transaction_type: str
    amount: Decimal
    day: date
    window: timedelta
    account_id: int


def _transaction_key(movement: Transaction) -> MatchKey:
    """Match key of a transaction the user recorded by hand."""
    return MatchKey(
        transaction_type=movement.type,
        amount=movement.amount,
        day=local_row_date(movement.date),
        window=timedelta(0),
        account_id=movement.account_id,
    )


def _transaction_movement(
    movement: Transaction,
    *,
    claimed: bool,
) -> tuple[MatchKey, ProbableDuplicate]:
    """Describe a transaction as a candidate for a pending row."""
    return (
        _transaction_key(movement),
        ProbableDuplicate(
            label=str(movement.category.name),
            kind=RecordedMovement.TRANSACTION,
            movement_id=movement.pk,
            claimed=claimed,
        ),
    )


def _other_statement(upload: BankStatementUpload) -> Q:
    """Match movements another statement produced."""
    if not upload.file_hash:
        return Q(pk__in=[])
    return (
        Q(source_file_hash__isnull=False)
        & ~Q(source_file_hash='')
        & ~Q(source_file_hash=upload.file_hash)
    )


def _transfer_key(transfer: TransferMoneyLog, account_id: int) -> MatchKey:
    """Match key of a transfer seen from one of its sides."""
    return MatchKey(
        transaction_type=(
            TransactionType.EXPENSE
            if transfer.from_account_id == account_id
            else TransactionType.INCOME
        ),
        amount=transfer.amount,
        day=local_row_date(transfer.exchange_date),
        window=TRANSFER_DATE_WINDOW,
        account_id=account_id,
    )


def _receipt_key(receipt: Receipt) -> MatchKey:
    """Match key of a receipt."""
    return MatchKey(
        transaction_type=(
            TransactionType.INCOME
            if receipt_balance_delta(receipt.operation_type, Decimal(1)) > 0
            else TransactionType.EXPENSE
        ),
        amount=receipt.total_sum,
        day=local_row_date(receipt.receipt_date),
        window=timedelta(0),
        account_id=receipt.account_id,
    )


def _key_closes_row(
    key: MatchKey,
    row: BankStatementRow,
    day: date,
    account_id: int,
) -> bool:
    """Tell whether the recorded movement still closes this row."""
    return (
        key.account_id == account_id
        and key.transaction_type == row.transaction_type
        and key.amount == row.amount
        and abs(key.day - day) <= key.window
    )


def _lock_claims[MovementT: Model](
    queryset: QuerySet[MovementT],
    claimed: set[int],
) -> list[MovementT]:
    """Lock these records and return the ones that still exist."""
    if not claimed:
        return []
    return list(queryset.filter(pk__in=claimed).order_by('pk'))


def _taken_movements(
    account_id: int,
) -> tuple[set[int], set[int], set[int]]:
    """Return the records statement rows already point at.

    A transfer is mirrored by one row on each side, so only rows of this
    account occupy it; a transaction or a receipt belongs to one row.
    """
    taken_transactions = set(
        BankStatementRow.objects.filter(
            transaction__isnull=False,
        ).values_list('transaction_id', flat=True),
    )
    taken_transfers = set(
        BankStatementRow.objects.filter(
            transfer__isnull=False,
            upload__account_id=account_id,
        ).values_list('transfer_id', flat=True),
    )
    taken_receipts = set(
        BankStatementRow.objects.filter(
            receipt__isnull=False,
        ).values_list('receipt_id', flat=True),
    )
    return taken_transactions, taken_transfers, taken_receipts


class StatementMarkupConflictError(ValueError):
    """Raised when a row cannot be marked up as requested."""


class StatementMarkupService:
    """Post or skip RosDorBank statement rows after user markup."""

    def __init__(
        self,
        balance_service: BalanceService,
        account_repository: AccountRepository,
        transfer_log_repository: TransferMoneyLogRepository,
        statement_row_repository: StatementRowRepository,
        balance_verification_service: (
            StatementBalanceVerificationServiceProtocol
        ),
        *,
        planned_link_service: PlannedOperationActionServiceProtocol,
    ) -> None:
        self._balance_service = balance_service
        self._account_repository = account_repository
        self._transfer_log_repository = transfer_log_repository
        self._statement_row_repository = statement_row_repository
        self._balance_verification_service = balance_verification_service
        self._planned_link_service = planned_link_service

    @staticmethod
    def pending_rows(upload: BankStatementUpload) -> QuerySet[BankStatementRow]:
        return BankStatementRow.objects.filter(
            upload=upload,
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        ).order_by('transaction_date', 'pk')

    def confirmed_exclusions(
        self,
        upload: BankStatementUpload,
    ) -> QuerySet[BankStatementRow]:
        """Return rows excluded with an approved reason."""
        return self._statement_row_repository.confirmed_exclusions(upload.pk)

    def legacy_skipped_rows(
        self,
        upload: BankStatementUpload,
    ) -> QuerySet[BankStatementRow]:
        """Return skipped rows that lack a confirmed exclusion reason."""
        return self._statement_row_repository.legacy_skipped_rows(upload.pk)

    @staticmethod
    def pending_summary(user_id: int) -> tuple[int, int | None]:
        """Return rows awaiting markup in the newest upload and its id."""
        rows = BankStatementRow.objects.filter(
            upload__user_id=user_id,
            upload__expires_at__gt=timezone.now(),
            upload__retention_cleaned_at__isnull=True,
            decision=BankStatementRow.Decision.AWAITING_MARKUP,
        )
        newest = (
            rows.order_by('-upload_id')
            .values_list('upload_id', flat=True)
            .first()
        )
        if newest is None:
            return 0, None
        return rows.filter(upload_id=newest).count(), newest

    @staticmethod
    def categories(user: User, transaction_type: str) -> list[Category]:
        """Return the user's categories in alphabetical order."""
        return list(
            Category.objects.filter(
                user=user,
                type=transaction_type,
                system_kind='',
            ).order_by('name'),
        )

    def probable_duplicates(
        self,
        upload: BankStatementUpload,
    ) -> dict[int, ProbableDuplicate]:
        """Map pending rows to a movement already recorded by hand.

        A movement is a transaction without ``source_ref`` or a receipt of
        the same day, type and amount, or a free mirroring transfer; each
        one matches at most one row and is never reused by another row.
        A movement another statement produced counts as already recorded
        even with a filled ``source_ref``: that file's row keeps it, so the
        row closes without a second link.
        """
        rows = [
            (row, local_row_date(row.transaction_date))
            for row in self.pending_rows(upload)
            if row.transaction_date is not None
        ]
        if not rows:
            return {}
        start = min(day for _row, day in rows) - TRANSFER_DATE_WINDOW
        end = max(day for _row, day in rows) + TRANSFER_DATE_WINDOW
        account_id = upload.account_id
        taken_transactions, taken_transfers, taken_receipts = _taken_movements(
            account_id,
        )
        claimed = list(
            Transaction.objects.without_adjustments()
            .filter(
                account_id=account_id,
                date__date__range=(start, end),
            )
            .filter(_other_statement(upload))
            .select_related('category')
            .order_by('date', 'pk'),
        )
        claimed_ids = {movement.pk for movement in claimed}
        movements: list[tuple[MatchKey, ProbableDuplicate]] = [
            _transaction_movement(movement, claimed=False)
            for movement in Transaction.objects.without_adjustments()
            .filter(
                account_id=account_id,
                source_ref__isnull=True,
                date__date__range=(start, end),
            )
            .exclude(pk__in=taken_transactions | claimed_ids)
            .select_related('category')
            .order_by('date', 'pk')
        ]
        movements.extend(
            _transaction_movement(movement, claimed=True)
            for movement in claimed
        )
        movements.extend(
            (
                _transfer_key(transfer, account_id),
                ProbableDuplicate(
                    label=_('Перевод: {source} → {target}')
                    .format(
                        source=getattr(
                            transfer.from_account,
                            'name_account',
                            '',
                        ),
                        target=getattr(
                            transfer.to_account,
                            'name_account',
                            '',
                        ),
                    )
                    .strip(' →'),
                    kind=RecordedMovement.TRANSFER,
                    movement_id=transfer.pk,
                ),
            )
            for transfer in TransferMoneyLog.objects.filter(
                Q(from_account_id=account_id) | Q(to_account_id=account_id),
                user_id=upload.user_id,
                exchange_date__date__range=(start, end),
            )
            .exclude(pk__in=taken_transfers)
            .select_related('from_account', 'to_account')
            .order_by('exchange_date', 'pk')
        )
        movements.extend(
            (
                _receipt_key(receipt),
                ProbableDuplicate(
                    label=_('Чек: {seller}')
                    .format(
                        seller=getattr(receipt.seller, 'name_seller', ''),
                    )
                    .strip(' :'),
                    kind=RecordedMovement.RECEIPT,
                    movement_id=receipt.pk,
                ),
            )
            for receipt in Receipt.objects.filter(
                account_id=account_id,
                user_id=upload.user_id,
                operation_type__in=[value for value, _label in OPERATION_TYPES],
                receipt_date__date__range=(start, end),
            )
            .exclude(pk__in=taken_receipts)
            .select_related('seller')
            .order_by('receipt_date', 'pk')
        )
        duplicates: dict[int, ProbableDuplicate] = {}
        for row, day in rows:
            for idx, (key, found) in enumerate(movements):
                if _key_closes_row(key, row, day, account_id):
                    duplicates[row.pk] = found
                    del movements[idx]
                    break
        return duplicates

    def remembered_categories(
        self,
        upload: BankStatementUpload,
    ) -> dict[int, int]:
        """Map pending row ids to the category remembered for their key."""
        rows = list(
            self.pending_rows(upload)
            .exclude(merchant_key='')
            .values_list('pk', 'merchant_key', 'transaction_type'),
        )
        keys = {raw_key: merchant_key(raw_key) for _, raw_key, _ in rows}
        remembered: dict[tuple[str, str | None], int] = {
            (key, transaction_type): category_id
            for key, transaction_type, category_id in (
                MerchantCategory.objects.filter(
                    user_id=upload.user_id,
                    merchant_key__in={key for key in keys.values() if key},
                    mode=MerchantCategory.Mode.REMEMBER,
                ).values_list('merchant_key', 'transaction_type', 'category_id')
            )
        }
        known: dict[int, int] = {}
        for pk, raw_key, transaction_type in rows:
            found = remembered.get((keys[raw_key], transaction_type))
            if found is not None:
                known[pk] = found
        return known

    @transaction.atomic
    def post_many(
        self,
        row_ids: list[int],
        user_id: int,
        category_id: int | None,
        planned_links: Mapping[int, int] | None = None,
    ) -> list[BankStatementRow]:
        """Post rows of one direction with one category, all or nothing.

        A row the owner ticked «Связать при проведении» posts its movement
        and closes the planned date it chose in the same block.
        """
        rows = list(
            BankStatementRow.objects.filter(
                pk__in=row_ids,
                upload__user_id=user_id,
            ).select_related('upload'),
        )
        kinds = {row.kind for row in rows}
        types = {row.transaction_type for row in rows}
        if (
            not row_ids
            or len(rows) != len(set(row_ids))
            or len(types) != 1
            or RosDorBankRowKind.OWN_C2C in kinds
        ):
            raise StatementMarkupConflictError('selection')
        with audit_operation(kind=AuditOperationKind.STATEMENT_MARKUP):
            posted = [
                self._decide(
                    row_id,
                    user_id,
                    category_id,
                    skip=False,
                    finalize=False,
                    planned_id=(planned_links or {}).get(row_id),
                )
                for row_id in row_ids
            ]
            uploads = {row.upload_id: row.upload for row in rows}
            for upload_id in sorted(uploads):
                self._finalize(uploads[upload_id])
            return posted

    def post_remembered(
        self,
        upload_id: int,
        user_id: int,
        deferred_ids: set[int] | None = None,
        planned_links: Mapping[int, int] | None = None,
    ) -> tuple[int, int]:
        """Post rows with a remembered category as one operation.

        Returns the posted and the skipped (conflicting) row counts.
        """
        upload = BankStatementUpload.objects.get(pk=upload_id, user_id=user_id)
        remembered = self.remembered_categories(upload)
        duplicates = self.probable_duplicates(upload)
        posted = 0
        with audit_operation(kind=AuditOperationKind.STATEMENT_MARKUP):
            try:
                for row_id, category_id in remembered.items():
                    if row_id in duplicates or row_id in (
                        deferred_ids or set()
                    ):
                        continue
                    try:
                        self._decide(
                            row_id,
                            user_id,
                            category_id,
                            skip=False,
                            finalize=False,
                            planned_id=(planned_links or {}).get(row_id),
                        )
                    except (
                        StatementMarkupConflictError,
                        ValidationError,
                    ):
                        continue
                    posted += 1
            finally:
                if posted:
                    self._finalize(upload)
        return posted, len(remembered) - posted

    def close_duplicates(
        self,
        upload_id: int,
        user_id: int,
        deferred_ids: set[int] | None = None,
    ) -> int:
        """Close rows whose movement is already recorded, without money.

        Rows the user deferred stay open. Returns the closed row count.
        """
        upload = BankStatementUpload.objects.get(pk=upload_id, user_id=user_id)
        closed = 0
        with (
            audit_operation(kind=AuditOperationKind.STATEMENT_MARKUP),
            transaction.atomic(),
        ):
            candidates = {
                row_id: link
                for row_id, link in self.probable_duplicates(upload).items()
                if row_id not in (deferred_ids or set())
            }
            links = self._lock_links(upload, candidates)
            try:
                for row_id, found in links.items():
                    try:
                        self._decide(
                            row_id,
                            user_id,
                            None,
                            skip=False,
                            linked=True,
                            link=found,
                            finalize=False,
                        )
                    except StatementMarkupConflictError:
                        continue
                    closed += 1
            finally:
                if closed:
                    self._finalize(upload)
        return closed

    @classmethod
    def _lock_links(
        cls,
        upload: BankStatementUpload,
        links: dict[int, ProbableDuplicate],
    ) -> dict[int, ProbableDuplicate]:
        """Lock the claimed records and keep the links that still hold.

        A record is locked before the upload and the row — the order every
        statement path takes — so two uploads of one account cannot claim
        the same movement or the same receipt. A record claimed by another
        row, deleted or edited since the page was read no longer closes
        its row, so that row stays in the queue.
        """
        if not links:
            return {}
        account_id = upload.account_id
        keys = {
            RecordedMovement.TRANSACTION: {
                movement.pk: _transaction_key(movement)
                for movement in _lock_claims(
                    Transaction.objects.select_for_update(),
                    _claimed(links, RecordedMovement.TRANSACTION),
                )
            },
            RecordedMovement.TRANSFER: {
                transfer.pk: _transfer_key(transfer, account_id)
                for transfer in _lock_claims(
                    TransferMoneyLog.objects.select_for_update(),
                    _claimed(links, RecordedMovement.TRANSFER),
                )
            },
            RecordedMovement.RECEIPT: {
                receipt.pk: _receipt_key(receipt)
                for receipt in _lock_claims(
                    Receipt.objects.select_for_update(),
                    _claimed(links, RecordedMovement.RECEIPT),
                )
            },
        }
        taken = _taken_movements(account_id)
        occupied = {
            RecordedMovement.TRANSACTION: taken[0],
            RecordedMovement.TRANSFER: taken[1],
            RecordedMovement.RECEIPT: taken[2],
        }
        free = {
            kind: set(keys[kind]) - occupied[kind] for kind in RecordedMovement
        }
        rows = {
            row.pk: (row, local_row_date(row.transaction_date))
            for row in cls.pending_rows(upload).filter(pk__in=links)
            if row.transaction_date is not None
        }
        return {
            row_id: found
            for row_id, found in links.items()
            if row_id in rows
            and found.movement_id in keys[found.kind]
            and (found.claimed or found.movement_id in free[found.kind])
            and _key_closes_row(
                keys[found.kind][found.movement_id],
                rows[row_id][0],
                rows[row_id][1],
                account_id,
            )
        }

    def decide_many(
        self,
        upload_id: int,
        user_id: int,
        decisions: dict[int, tuple[str, int | str | None]],
        planned_links: Mapping[int, int] | None = None,
    ) -> tuple[int, int]:
        """Apply per-row decisions of the markup page as one operation.

        A decision is ``('post', category_id)``, ``('transfer', account_id)``,
        ``('skip', exclusion_code)`` or ``('linked', None)``. A row that the
        owner also asked to link posts and closes its planned date together.
        Returns the decided and the failed row counts.
        """
        upload = BankStatementUpload.objects.get(pk=upload_id, user_id=user_id)
        pending = set(
            self.pending_rows(upload)
            .filter(pk__in=decisions)
            .values_list('pk', flat=True),
        )
        found = (
            self.probable_duplicates(upload)
            if any(decision == 'linked' for decision, _ in decisions.values())
            else {}
        )
        decided = 0
        with (
            audit_operation(kind=AuditOperationKind.STATEMENT_MARKUP),
            transaction.atomic(),
        ):
            links = self._lock_links(upload, found)
            live = {
                row_id: decision
                for row_id, decision in decisions.items()
                if not (
                    decision == ('linked', AUTO_LINK) and row_id not in links
                )
            }
            try:
                for row_id, (decision, value) in live.items():
                    if row_id not in pending:
                        continue
                    try:
                        self._decide(
                            row_id,
                            user_id,
                            (
                                value
                                if decision == 'post' and isinstance(value, int)
                                else None
                            ),
                            skip=decision == 'skip',
                            exclusion_code=(
                                str(value) if decision == 'skip' else ''
                            ),
                            transfer_account_id=(
                                value
                                if decision == 'transfer'
                                and isinstance(value, int)
                                else None
                            ),
                            as_transfer=decision == 'transfer',
                            linked=decision == 'linked',
                            link=links.get(row_id),
                            finalize=False,
                            planned_id=(
                                (planned_links or {}).get(row_id)
                                if decision == 'post'
                                else None
                            ),
                        )
                    except (StatementMarkupConflictError, ValidationError):
                        continue
                    decided += 1
            finally:
                if decided:
                    self._finalize(upload)
        return decided, len(decisions) - decided

    def undo_exclusion(
        self,
        row_id: int,
        user_id: int,
        upload_id: int | None = None,
    ) -> BankStatementRow:
        """Return an excluded row to processing without creating money."""
        with audit_operation(kind=AuditOperationKind.STATEMENT_MARKUP):
            return self._undo_exclusion(row_id, user_id, upload_id)

    @transaction.atomic
    def _undo_exclusion(
        self,
        row_id: int,
        user_id: int,
        upload_id: int | None,
    ) -> BankStatementRow:
        uploads = BankStatementUpload.objects.select_for_update(
            of=('self',),
        ).filter(
            statement_rows__pk=row_id,
            user_id=user_id,
            account__user_id=user_id,
        )
        if upload_id is not None:
            uploads = uploads.filter(pk=upload_id)
        upload = uploads.select_related('account').get()
        row = BankStatementRow.objects.select_for_update().get(
            pk=row_id,
            upload=upload,
        )
        if row.decision != BankStatementRow.Decision.SKIPPED:
            raise StatementMarkupConflictError(row.decision)
        if (
            timezone.now() >= upload.expires_at
            or upload.retention_cleaned_at is not None
        ):
            raise StatementMarkupConflictError('expired')
        previous_code = row.exclusion_code
        # A row returns to the queue it left: a legacy skip has no audit and
        # stays a markup row, while a reconciliation exclusion recorded the
        # pending decision it came from.
        previous_queue = (
            BankStatementDecisionAudit.objects.filter(
                row=row,
                decision=BankStatementRow.Decision.SKIPPED,
            )
            .order_by('-pk')
            .values_list('previous_decision', flat=True)
            .first()
        )
        row.decision = (
            BankStatementRow.Decision.PENDING
            if previous_queue == BankStatementRow.Decision.PENDING
            else BankStatementRow.Decision.AWAITING_MARKUP
        )
        row.exclusion_code = ''
        row.decided_at = None
        row.save(update_fields=['decision', 'exclusion_code', 'decided_at'])
        BankStatementDecisionAudit.objects.create(
            row=row,
            actor_id=user_id,
            decision=row.decision,
            previous_decision=BankStatementRow.Decision.SKIPPED,
            exclusion_code=previous_code,
        )
        self._statement_row_repository.invalidate_upload_checks(
            [upload.pk],
            BankStatementUpload.BalanceReason.ACCOUNTING_REOPENED,
        )
        BankStatementReconciliationService.refresh_outcome_counts(upload)
        return row

    @transaction.atomic
    def _decide(
        self,
        row_id: int,
        user_id: int,
        category_id: int | None,
        *,
        skip: bool,
        exclusion_code: str = '',
        transfer_account_id: int | None = None,
        as_transfer: bool = False,
        linked: bool = False,
        link: ProbableDuplicate | None = None,
        finalize: bool = True,
        planned_id: int | None = None,
    ) -> BankStatementRow:
        upload = (
            BankStatementUpload.objects.select_for_update(of=('self',))
            .select_related('account', 'user')
            .get(
                statement_rows__pk=row_id,
                user_id=user_id,
                account__user_id=user_id,
            )
        )
        row = BankStatementRow.objects.select_for_update().get(
            pk=row_id,
            upload=upload,
        )
        if row.decision != BankStatementRow.Decision.AWAITING_MARKUP:
            raise StatementMarkupConflictError(row.decision)
        if (
            upload.retention_cleaned_at is not None
            or timezone.now() >= upload.expires_at
        ):
            raise StatementMarkupConflictError('expired')
        if skip and exclusion_code not in BankStatementRow.ExclusionCode.values:
            raise StatementMarkupConflictError('exclusion_code')

        if skip:
            row.decision = BankStatementRow.Decision.SKIPPED
            row.exclusion_code = exclusion_code
        elif linked:
            self._link_recorded(row, link)
        elif as_transfer:
            row.transfer = self._create_transfer(
                row,
                upload,
                transfer_account_id,
            )
            row.decision = BankStatementRow.Decision.TRANSFERRED
        else:
            row.transaction = self._create_movement(
                row,
                upload,
                category_id,
            )
            self._remember(row, upload.user, row.transaction)
            self._link_planned(upload, planned_id, row.transaction)
            row.decision = BankStatementRow.Decision.NEW
        if not skip:
            row.exclusion_code = ''
        row.decided_at = timezone.now()
        row.markup_origin = True
        row.save(
            update_fields=[
                'transaction',
                'transfer',
                'receipt',
                'decision',
                'exclusion_code',
                'decided_at',
                'markup_origin',
            ],
        )
        BankStatementDecisionAudit.objects.create(
            row=row,
            actor_id=user_id,
            decision=row.decision,
            previous_decision=BankStatementRow.Decision.AWAITING_MARKUP,
            exclusion_code=row.exclusion_code,
            transaction=row.transaction,
            transfer=row.transfer,
        )
        if finalize:
            self._finalize(upload)
        return row

    @staticmethod
    def _link_recorded(
        row: BankStatementRow,
        link: ProbableDuplicate | None,
    ) -> None:
        """Point the row at the record that already carries it.

        A transaction or a transfer proves the row is recorded; a receipt
        only supports the owner's own claim. A movement another statement
        already carries closes the row without a second link, so one
        movement keeps one row.
        """
        row.decision = BankStatementRow.Decision.ALREADY_RECORDED
        if link is None:
            return
        if link.claimed or link.kind == RecordedMovement.RECEIPT:
            if link.kind == RecordedMovement.RECEIPT:
                row.receipt_id = link.movement_id
            return
        row.decision = BankStatementRow.Decision.LINKED
        if link.kind == RecordedMovement.TRANSACTION:
            row.transaction_id = link.movement_id
        else:
            row.transfer_id = link.movement_id

    def _link_planned(
        self,
        upload: BankStatementUpload,
        planned_id: int | None,
        movement: Transaction,
    ) -> None:
        """Close the planned date the owner chose for this row, if any.

        The date is closed inside the block that created the movement, so
        a row posted with a planned date either creates one movement and
        closes that date, or leaves both untouched. The pairing is the one
        the matcher proposed, and it is checked again under the lock: a
        date that was closed elsewhere, or money that no longer fits it,
        takes the whole posting down with it.
        """
        if planned_id is None:
            return
        try:
            self._planned_link_service.link_matching(
                upload.user,
                planned_id,
                movement.pk,
            )
        except (ValidationError, PermissionDenied) as error:
            raise StatementMarkupConflictError('planned') from error

    def _finalize(self, upload: BankStatementUpload) -> None:
        BankStatementReconciliationService.refresh_outcome_counts(upload)
        self._balance_verification_service.verify_completed(upload)

    def _create_movement(
        self,
        row: BankStatementRow,
        upload: BankStatementUpload,
        category_id: int | None,
    ) -> Transaction:
        transaction_type = row.transaction_type
        if (
            transaction_type is None
            or row.amount is None
            or row.transaction_date is None
        ):
            raise StatementMarkupConflictError('row')
        transaction_date = row.transaction_date
        amount = row.amount
        account = upload.account
        if account.is_archived or account.is_deposit:
            raise StatementMarkupConflictError('account')
        if (
            transaction_type == TransactionType.INCOME
            and account.type_account in constants.CREDIT_ACCOUNT_TYPES
        ):
            raise StatementMarkupConflictError(
                constants.CREDIT_CARD_INCOME_BAN,
            )
        category = self._category(row, upload.user, category_id)
        moment = self._moment(transaction_date)
        locked_account = Account.objects.select_for_update().get(
            pk=upload.account_id,
        )
        self._reject_repeated_strong_movement(row, locked_account)
        created = Transaction.objects.create(
            user=upload.user,
            account=locked_account,
            category=category,
            type=transaction_type,
            amount=amount,
            date=moment,
            description=row.description,
            source_ref=row.source_ref,
            source_file_hash=upload.file_hash or None,
            source_row_position=row.source_row_position,
            source_format_version=row.source_format_version,
            source_fingerprint=row.source_fingerprint,
            source_fingerprint_key_version=(row.source_fingerprint_key_version),
            source_fingerprint_format_version=(
                row.source_fingerprint_format_version
            ),
        )
        delta = amount
        if transaction_type == TransactionType.EXPENSE:
            delta = -delta
        # The bank is the source of truth: no funds check.
        self._balance_service.apply_balance_delta(
            locked_account,
            delta,
            check_funds=False,
        )
        return created

    @staticmethod
    def _reject_repeated_strong_movement(
        row: BankStatementRow,
        account: Account,
    ) -> None:
        """Refuse a second movement for one proven statement observation.

        A strong bank reference plus the same fingerprint, direction,
        amount and bank date is one operation, even when two overlapping
        uploads kept separate unresolved rows for it. A weak or reused
        reference stays a hint: those rows are still posted independently.
        """
        if (
            row.source_ref_strength != 'strong'
            or not row.source_fingerprint
            or row.transaction_date is None
            or row.amount is None
        ):
            return
        existing = Transaction.objects.filter(
            account=account,
            source_fingerprint=row.source_fingerprint,
            type=row.transaction_type,
            amount=row.amount,
        )
        if row_uses_calendar_date(row):
            existing = existing.filter(
                date__date=timezone.localtime(row.transaction_date).date(),
            )
        else:
            existing = existing.filter(date=row.transaction_date)
        if existing.exists():
            raise StatementMarkupConflictError('duplicate')

    @staticmethod
    def _remember(
        row: BankStatementRow,
        user: User,
        movement: Transaction,
    ) -> None:
        # A transfer to a person has no merchant key: nothing to remember.
        if not row.merchant_key or row.kind in _NO_MERCHANT_KINDS:
            return
        key = merchant_key(row.merchant_key)
        if not key:
            return
        MerchantCategory.objects.update_or_create(
            user=user,
            merchant_key=key,
            transaction_type=movement.type,
            defaults={
                'category': movement.category,
                'mode': MerchantCategory.Mode.REMEMBER,
            },
        )

    @staticmethod
    def _moment(statement_date: datetime) -> datetime:
        # The bank date is the operation date. The parser already normalizes
        # a statement without a time to midnight, so keep that value as is:
        # markup must not replace it with the time of the user's action.
        return timezone.localtime(statement_date)

    def _create_transfer(
        self,
        row: BankStatementRow,
        upload: BankStatementUpload,
        account_id: int | None,
    ) -> TransferMoneyLog:
        if (
            row.kind
            not in {RosDorBankRowKind.OWN_C2C, RosDorBankRowKind.UNKNOWN}
            or row.transaction_type is None
            or row.amount is None
            or row.transaction_date is None
        ):
            raise StatementMarkupConflictError('row')
        own = upload.account
        other, number_to_save = self._counterparty(row, upload, account_id)
        if other.pk == own.pk:
            raise StatementMarkupConflictError('account')
        if own.is_deposit or other.is_deposit:
            raise StatementMarkupConflictError('account')
        validate_same_currency(own, other)
        source, target = (
            (own, other)
            if row.transaction_type == TransactionType.EXPENSE
            else (other, own)
        )
        # The bank is the source of truth: no funds check.
        locked = self._balance_service.apply_account_deltas(
            {source.pk: -row.amount, target.pk: row.amount},
            check_funds=False,
        )
        if number_to_save:
            locked_other = locked[other.pk]
            if locked_other.account_number:
                if locked_other.account_number != number_to_save:
                    raise StatementMarkupConflictError('account_number')
            else:
                locked_other.account_number = number_to_save
                try:
                    # The unique index rejects a number another account holds.
                    with transaction.atomic():
                        locked_other.save(update_fields=['account_number'])
                except IntegrityError as error:
                    raise StatementMarkupConflictError(
                        'account_number',
                    ) from error
        return self._transfer_log_repository.create_log(
            user=upload.user,
            from_account=locked[source.pk],
            to_account=locked[target.pk],
            amount=row.amount,
            exchange_date=self._moment(row.transaction_date),
            notes=row.description,
            source_fingerprint=row.source_fingerprint,
            source_fingerprint_key_version=(row.source_fingerprint_key_version),
            source_fingerprint_format_version=(
                row.source_fingerprint_format_version
            ),
            source_format_version=row.source_format_version,
            source_file_hash=upload.file_hash or None,
            source_row_position=row.source_row_position,
        )

    def _counterparty(
        self,
        row: BankStatementRow,
        upload: BankStatementUpload,
        account_id: int | None,
    ) -> tuple[Account, str]:
        """Own account of the transfer: by number, else the chosen one."""
        number = (
            row.counterparty_account
            if row.kind == RosDorBankRowKind.OWN_C2C
            else ''
        )
        if number:
            found = self._account_repository.get_by_user_and_account_number(
                upload.user,
                number,
            )
            if found is not None:
                return found, ''
        chosen = (
            Account.objects.filter(
                pk=account_id,
                user_id=upload.user_id,
            ).first()
            if account_id is not None
            else None
        )
        if chosen is None:
            raise StatementMarkupConflictError('account')
        if number and chosen.account_number:
            raise StatementMarkupConflictError('account_number')
        return chosen, number

    @staticmethod
    def _category(
        row: BankStatementRow,
        user: User,
        category_id: int | None,
    ) -> Category:
        if category_id is not None:
            category = Category.objects.filter(
                pk=category_id,
                user=user,
                type=row.transaction_type,
                system_kind='',
            ).first()
            if category is None:
                raise StatementMarkupConflictError('category')
            return category
        if row.kind == RosDorBankRowKind.CANCEL:
            return Category.objects.get_or_create(
                user=user,
                name=REFUND_CATEGORY_NAME,
                type=row.transaction_type,
            )[0]
        raise StatementMarkupConflictError('category')

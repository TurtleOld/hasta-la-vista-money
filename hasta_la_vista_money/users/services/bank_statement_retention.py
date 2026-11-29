"""Expire bank statement payloads while keeping financial history.

Cleanup is the only writer that removes retained bank data. It deletes the
PDF and every bank-derived row field, expires unresolved rows, scrubs only
the statement-origin copies in the audit history, and records that
anonymization with an actor and time. Decisions, movement links, technical
fingerprints and the independent financial audit stay untouched.
"""

from datetime import datetime, timedelta
from functools import partial
from typing import Any, Final, NamedTuple
from uuid import UUID

import structlog
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.system.audit_registry import (
    TRANSACTION_LABEL,
    TRANSFER_LABEL,
)
from hasta_la_vista_money.system.models import AuditLog, AuditOperationKind
from hasta_la_vista_money.system.services.audit_context import (
    audit_operation,
    current_operation_id,
)
from hasta_la_vista_money.transactions.models import Transaction
from hasta_la_vista_money.users.models import (
    BankStatementCandidate,
    BankStatementDecisionAudit,
    BankStatementRow,
    BankStatementUpload,
)
from hasta_la_vista_money.users.protocols.services import (
    BankStatementReconciliationServiceProtocol,
)
from hasta_la_vista_money.users.services.statement_completion import (
    OPEN_DECISIONS,
    UNRESOLVED_DECISIONS,
    is_statement_complete,
)

logger = structlog.get_logger(__name__)

CREATED_DECISIONS: Final = frozenset(
    {
        BankStatementRow.Decision.NEW,
        BankStatementRow.Decision.TRANSFERRED,
    },
)

# Values copied from the statement into an audit diff. Removing them keeps
# the audited operation and its identity, not the bank payload.
_BANK_COPY_FIELDS: Final = frozenset(
    {
        'amount',
        'date',
        'description',
        'exchange_date',
        'notes',
        'source_ref',
    },
)

_STATEMENT_AUDIT_KINDS: Final = frozenset(
    {
        AuditOperationKind.STATEMENT_IMPORT,
        AuditOperationKind.STATEMENT_IMPORT_RESOLUTION,
        AuditOperationKind.STATEMENT_MARKUP,
        # A transfer created to close a statement repayment row is still a
        # bank copy; only exact provenance below can reach it, so manual
        # transfers stay untouched.
        AuditOperationKind.TRANSFER,
        # A deletion performed before cleanup carries a full snapshot. It
        # is scrubbed only through the exact model label and primary key,
        # never through a shared fingerprint.
        AuditOperationKind.TRANSACTION_DELETE,
    },
)

_STATEMENT_AUDIT_MODELS: Final = frozenset({TRANSACTION_LABEL, TRANSFER_LABEL})

# A deletion copy is written right after the release decision that saved
# the movement id, so a legacy decision without an operation id still owns
# a snapshot created within this small allowance.
_LEGACY_DELETE_SNAPSHOT_TOLERANCE: Final = timedelta(seconds=5)

# Only a movement that still carries a bank reference needs the cleanup
# lock and update; an already cleared one is left alone.
_HAS_BANK_REFERENCE: Final = Q(source_ref__isnull=False) & ~Q(
    source_ref='',
)


class _StatementCompositionChangedError(Exception):
    """Signal that statement rows changed while their locks were taken."""


class _AuditProvenance(NamedTuple):
    """Typed identities and safe technical keys of created movements.

    Live ids come from a row that still points at its movement; deleted
    ids are saved by a release decision and carry the release time. They
    are kept apart so a reused primary key never clears a live reference,
    an unrelated snapshot, or an audit copy written after the release.
    Each deleted id also carries the time its own movement started, so an
    earlier holder of the same primary key keeps its audit copy.
    """

    transaction_ids: set[int]
    transfer_ids: set[int]
    deleted_transaction_ids: dict[int, datetime]
    deleted_transfer_ids: dict[int, datetime]
    deleted_movement_starts: dict[tuple[str, int], datetime]
    delete_snapshots: set[tuple[UUID, str, str]]
    legacy_delete_snapshot_ids: set[int]
    fingerprints: set[str]
    row_positions: set[int]
    file_hash: str
    account_id: int


class BankStatementRetentionService:
    """Expire statement reconciliations and remove retained bank data."""

    def __init__(
        self,
        reconciliation_service: BankStatementReconciliationServiceProtocol,
    ) -> None:
        """Initialize retention with the reconciliation counter service."""
        self.reconciliation_service = reconciliation_service

    def cleanup_expired(self, now: datetime | None = None) -> int:
        """Clean every expired upload once and return the cleaned count.

        Already cleaned uploads are revisited only to finish a PDF deletion
        that failed earlier. Each upload is isolated: a storage error keeps
        that path queued for a later run while the remaining uploads are
        still cleaned.
        """
        deadline = now or timezone.now()
        upload_ids = list(
            BankStatementUpload.objects.filter(
                Q(
                    expires_at__lte=deadline,
                    retention_cleaned_at__isnull=True,
                )
                | ~Q(retention_pending_pdf_paths=[]),
            ).values_list('pk', flat=True),
        )
        cleaned = 0
        for upload_id in upload_ids:
            if self._cleanup_upload(upload_id, deadline):
                cleaned += 1
        return cleaned

    def _cleanup_upload(self, upload_id: int, now: datetime) -> bool:
        """Clean one upload under its lock so a replay cannot race it.

        The deadline is re-read after the upload lock: a replay that
        attached the file and fixed a new deadline first wins and this run
        does not clean its bank data. The PDF path is queued in the same
        transaction and deleted only after a successful commit, so a
        rollback keeps both the file and the database consistent. A failed
        storage delete leaves the path queued for a later run without
        touching the cleaned bank data or writing another audit entry.

        Movements are locked before the upload. Deleting a movement takes
        it first and then waits for the upload, so holding the upload and
        waiting for the movement in the ``source_ref`` update would
        deadlock. A row linked between the pre-read and the upload lock
        restarts the attempt inside a savepoint, so every movement is
        always taken before the upload it belongs to.
        """
        for _attempt in range(3):
            try:
                with transaction.atomic():
                    return self._cleanup_upload_locked(upload_id, now)
            except _StatementCompositionChangedError:
                continue
        raise _StatementCompositionChangedError(upload_id)

    def _cleanup_upload_locked(self, upload_id: int, now: datetime) -> bool:
        """Run one cleanup attempt with the movement lock taken first."""
        locked_transaction_ids = self._lock_created_movements(upload_id)
        upload = (
            BankStatementUpload.objects.select_for_update(of=('self',))
            .select_related('account', 'user')
            .get(pk=upload_id)
        )
        cleaned = False
        if upload.retention_cleaned_at is None and upload.expires_at <= now:
            cleaned = self._clean_bank_data(
                upload,
                now,
                locked_transaction_ids,
            )
        if upload.retention_pending_pdf_paths:
            transaction.on_commit(
                partial(self._delete_pending_pdfs, upload.pk),
            )
        return cleaned

    @staticmethod
    def _lock_created_movements(upload_id: int) -> set[int]:
        """Lock only live movements a ``NEW``/``TRANSFERRED`` row created.

        The shared order is movement, upload, row. Cleanup rewrites
        ``source_ref`` only on movements the statement created and that
        still carry that reference, so an already cleared movement and a
        ``LINKED`` row's independent movement are never locked: a revision
        holds the upload and waits for such a movement's ``KEY SHARE`` on
        commit, so cleanup taking it would close a new deadlock cycle.
        The row composition is rechecked under the upload and row locks.
        """
        movement_ids = set(
            BankStatementRow.objects.filter(
                upload_id=upload_id,
                transaction_id__isnull=False,
                decision__in=CREATED_DECISIONS,
            ).values_list('transaction_id', flat=True),
        )
        if not movement_ids:
            return movement_ids
        return set(
            Transaction.objects.select_for_update(of=('self',))
            .filter(pk__in=movement_ids)
            .filter(_HAS_BANK_REFERENCE)
            .order_by('pk')
            .values_list('pk', flat=True),
        )

    def _clean_bank_data(
        self,
        upload: BankStatementUpload,
        now: datetime,
        locked_transaction_ids: set[int],
    ) -> bool:
        """Remove one upload's bank payload inside its transaction."""
        rows = list(
            BankStatementRow.objects.select_for_update(of=('self',)).filter(
                upload=upload,
            ),
        )
        unresolved_ids = [
            row.pk for row in rows if row.decision in UNRESOLVED_DECISIONS
        ]
        open_ids = [row.pk for row in rows if row.decision in OPEN_DECISIONS]
        complete = is_statement_complete(upload)
        row_ids = [row.pk for row in rows]
        provenance = self._statement_audit_provenance(upload, rows)
        clearable_ids = set(
            Transaction.objects.filter(
                pk__in=provenance.transaction_ids,
            )
            .filter(_HAS_BANK_REFERENCE)
            .values_list('pk', flat=True),
        )
        if not clearable_ids <= locked_transaction_ids:
            raise _StatementCompositionChangedError(upload.pk)

        file_name = upload.pdf_file.name
        pending_paths = list(upload.retention_pending_pdf_paths or [])
        if file_name and file_name not in pending_paths:
            pending_paths.append(file_name)

        if unresolved_ids:
            BankStatementDecisionAudit.objects.bulk_create(
                [
                    BankStatementDecisionAudit(
                        row=row,
                        previous_decision=row.decision,
                        decision=BankStatementRow.Decision.EXPIRED,
                    )
                    for row in rows
                    if row.decision in UNRESOLVED_DECISIONS
                ],
            )
            BankStatementRow.objects.filter(
                pk__in=unresolved_ids,
            ).update(
                decision=BankStatementRow.Decision.EXPIRED,
                decided_at=now,
            )
        BankStatementCandidate.objects.filter(row_id__in=row_ids).delete()
        # The technical row position is not bank payload: it is the
        # stable key a known-file replay uses to restore this row.
        BankStatementRow.objects.filter(pk__in=row_ids).update(
            transaction_type=None,
            transaction_date=None,
            amount=None,
            description='',
            candidate_description='',
            suggested_category='',
            merchant_key='',
            counterparty_account='',
            source_ref=None,
            candidate=None,
            kind='',
            match_calendar_date=False,
        )
        self._anonymize_audit_copies(upload, provenance)
        self._clear_created_movement_references(clearable_ids)
        upload.pdf_file = ''
        upload.retention_pending_pdf_paths = pending_paths
        upload.retention_cleaned_at = now
        upload.statement_closing_balance = None
        upload.account_balance_after = None
        upload.balance_discrepancy = None
        upload.balance_is_actual = False
        upload.balance_reason = (
            BankStatementUpload.BalanceReason.BANK_DATA_CLEANED
        )
        upload.error_message = ''
        upload.celery_task_id = ''
        upload.status = (
            BankStatementUpload.Status.COMPLETED_WITH_UNRESOLVED
            if open_ids
            else (
                BankStatementUpload.Status.FAILED
                if upload.status == BankStatementUpload.Status.FAILED
                else (
                    BankStatementUpload.Status.COMPLETED
                    if complete
                    else BankStatementUpload.Status.AWAITING_CONFIRMATION
                )
            )
        )
        upload.save(
            update_fields=[
                'pdf_file',
                'retention_pending_pdf_paths',
                'retention_cleaned_at',
                'status',
                'statement_closing_balance',
                'account_balance_after',
                'balance_discrepancy',
                'balance_is_actual',
                'balance_reason',
                'error_message',
                'celery_task_id',
            ],
        )
        self._record_anonymization(
            upload,
            len(rows),
            len(unresolved_ids),
            now,
        )
        self.reconciliation_service.refresh_outcome_counts(upload)
        return True

    def _delete_pending_pdfs(self, upload_id: int) -> None:
        """Delete queued PDF paths and keep only the failed ones queued.

        The deletion runs after the cleanup transaction commits. Paths are
        removed one by one from a stored outbox, so a process restart or a
        repeated cleanup resumes the same work without touching the already
        cleaned bank data or writing another audit entry. A snapshot is
        taken before deleting, and only the paths actually deleted are
        removed from the current outbox, so a path appended by a concurrent
        cleanup survives.
        """
        upload = (
            BankStatementUpload.objects.filter(pk=upload_id)
            .only('retention_pending_pdf_paths')
            .first()
        )
        if upload is None:
            return
        storage = upload.pdf_file.storage
        deleted: set[str] = set()
        for path in list(upload.retention_pending_pdf_paths or []):
            try:
                storage.delete(path)
            except Exception:
                logger.exception(
                    'bank_statement_retention_storage_failed',
                    upload_id=upload_id,
                    file_name=path,
                )
                continue
            deleted.add(path)
        if not deleted:
            return
        with transaction.atomic():
            locked = (
                BankStatementUpload.objects.select_for_update()
                .filter(pk=upload_id)
                .only('retention_pending_pdf_paths')
                .first()
            )
            if locked is None:
                return
            remaining = [
                path
                for path in (locked.retention_pending_pdf_paths or [])
                if path not in deleted
            ]
            BankStatementUpload.objects.filter(pk=upload_id).update(
                retention_pending_pdf_paths=remaining,
            )

    @staticmethod
    def _statement_audit_provenance(
        upload: BankStatementUpload,
        rows: list[BankStatementRow],
    ) -> _AuditProvenance:
        """Collect exact provenance for audit copies of created movements.

        A linked row points at an independent pre-existing movement, whose
        audit history must stay untouched. Current and previously created
        movements are kept as separate typed id sets so equal primary keys
        of a Transaction and a TransferMoneyLog never mix.

        Deleting a movement sets the row and decision-audit foreign keys to
        NULL. Its statement audit copy still carries the same HMAC
        fingerprint, or the same (upload file hash, row position) pair, or
        the movement id saved by the release decision, so those safe
        technical keys recover the link without guessing from a weak
        reference or an amount. A fingerprint shared with another
        upload is not trusted on its own; the exact file-hash/position and
        account composite still reaches the copy proved to belong to this
        upload, so sharing never blocks cleanup forever and never scrubs
        another upload's records.

        Saved movement ids and the delete operation that released them are
        kept apart from live references: a primary key reused by a later
        movement never inherits the deleted movement's provenance.
        """
        transaction_ids: set[int] = set()
        transfer_ids: set[int] = set()
        deleted_transaction_ids: dict[int, datetime] = {}
        deleted_transfer_ids: dict[int, datetime] = {}
        delete_snapshots: set[tuple[UUID, str, str]] = set()
        legacy_delete_snapshot_ids: set[int] = set()
        fingerprints: set[str] = set()
        row_positions: set[int] = set()
        for row in rows:
            if row.source_fingerprint:
                fingerprints.add(row.source_fingerprint)
            if row.source_row_position is not None:
                row_positions.add(row.source_row_position)
            _collect_created_movement(
                transaction_ids,
                transfer_ids,
                row.decision,
                row.transaction_id,
                row.transfer_id,
            )
        if fingerprints:
            shared = set(
                BankStatementRow.objects.filter(
                    upload__user_id=upload.user_id,
                    source_fingerprint__in=fingerprints,
                )
                .exclude(upload_id=upload.pk)
                .values_list('source_fingerprint', flat=True),
            )
            fingerprints -= shared
        for audit in BankStatementDecisionAudit.objects.filter(
            row__in=rows,
        ):
            _collect_created_movement(
                transaction_ids,
                transfer_ids,
                audit.decision,
                audit.transaction_id,
                audit.transfer_id,
            )
            _collect_created_movement(
                transaction_ids,
                transfer_ids,
                audit.previous_decision,
                audit.previous_transaction_id,
                audit.previous_transfer_id,
            )
            _collect_deleted_movement(
                deleted_transaction_ids,
                deleted_transfer_ids,
                decision=audit.previous_decision,
                transaction_id=audit.previous_transaction_pk,
                transfer_id=audit.previous_transfer_pk,
                deleted_at=audit.created_at,
            )
            _collect_delete_snapshot(
                delete_snapshots,
                legacy_delete_snapshot_ids,
                operation_id=audit.release_operation_id,
                decision=audit.previous_decision,
                transaction_pk=audit.previous_transaction_pk,
                transfer_pk=audit.previous_transfer_pk,
                upload=upload,
                deleted_at=audit.created_at,
            )
        deleted_movement_starts = _deleted_movement_starts(
            upload,
            deleted_transaction_ids,
            deleted_transfer_ids,
        )
        return _AuditProvenance(
            transaction_ids=transaction_ids,
            transfer_ids=transfer_ids,
            deleted_transaction_ids=deleted_transaction_ids,
            deleted_transfer_ids=deleted_transfer_ids,
            deleted_movement_starts=deleted_movement_starts,
            delete_snapshots=delete_snapshots,
            legacy_delete_snapshot_ids=legacy_delete_snapshot_ids,
            fingerprints=fingerprints,
            row_positions=row_positions,
            file_hash=upload.file_hash,
            account_id=upload.account_id,
        )

    @staticmethod
    def _anonymize_audit_copies(
        upload: BankStatementUpload,
        provenance: _AuditProvenance,
    ) -> None:
        """Scrub statement-origin values from audit copies of movements.

        Only entries written by an import, resolution or markup operation
        are touched. A match needs the exact model label plus primary key,
        or an exact safe technical key from a statement row; independent
        financial audit entries keep their values. The search starts at
        the upload and includes known movement ids, and it streams the
        result in chunks so a years-long history is never loaded at once.
        """
        movement_ids = sorted(
            {
                str(pk)
                for pk in (
                    set(provenance.transaction_ids)
                    | set(provenance.transfer_ids)
                    | set(provenance.deleted_transaction_ids)
                    | set(provenance.deleted_transfer_ids)
                )
            },
        )
        entries = AuditLog.objects.filter(
            Q(created_at__gte=upload.created_at)
            | Q(object_pk__in=movement_ids),
            user_id=upload.user_id,
            model_name__in=_STATEMENT_AUDIT_MODELS,
            kind__in=_STATEMENT_AUDIT_KINDS,
        )
        to_update: list[AuditLog] = []
        for entry in entries.iterator(
            chunk_size=constants.STATEMENT_AUDIT_SCAN_CHUNK_SIZE,
        ):
            if not _is_statement_audit_copy(entry, provenance):
                continue
            scrubbed = _scrub_diff(entry.diff)
            if scrubbed != entry.diff:
                entry.diff = scrubbed
                to_update.append(entry)
                if len(to_update) >= constants.STATEMENT_AUDIT_SCAN_CHUNK_SIZE:
                    AuditLog.objects.bulk_update(to_update, ['diff'])
                    to_update.clear()
        if to_update:
            AuditLog.objects.bulk_update(to_update, ['diff'])

    @staticmethod
    def _clear_created_movement_references(
        transaction_ids: set[int],
    ) -> None:
        """Drop the raw bank reference from movements this upload created.

        The ids are the locked live movements whose decision created money
        and that still carry a reference, so a linked pre-existing
        movement keeps its own reference, a reused primary key of a deleted
        movement is never touched, and an already cleared movement gets no
        statement at all. A queryset update bypasses the audit signal: the
        technical fingerprint, file position and the financial record stay,
        only the bank identifier is removed.
        """
        if not transaction_ids:
            return
        Transaction.objects.filter(pk__in=transaction_ids).update(
            source_ref=None,
        )

    @staticmethod
    def _record_anonymization(
        upload: BankStatementUpload,
        row_count: int,
        unresolved_count: int,
        cleaned_at: datetime,
    ) -> None:
        """Record cleanup with actor and time, copying no bank values."""
        with audit_operation(kind=AuditOperationKind.STATEMENT_RETENTION):
            AuditLog.objects.create(
                user=upload.user,
                model_name='users.BankStatementUpload',
                object_pk=str(upload.pk),
                object_name=upload.account.name_account,
                action=AuditLog.Action.DELETE,
                diff={
                    'v': 2,
                    'retention_cleaned_at': {
                        'old': None,
                        'new': cleaned_at.isoformat(),
                    },
                    'rows': row_count,
                    'unresolved': unresolved_count,
                },
                operation_id=current_operation_id(),
                kind=AuditOperationKind.STATEMENT_RETENTION,
            )


def scrub_movement_audit_copy(
    *,
    user_id: int,
    model_name: str,
    object_id: int,
) -> None:
    """Scrub bank payload from the fresh deletion copy of one movement.

    A movement deleted after its statement was cleaned writes a deletion
    snapshot outside the retention run. The DELETE action, exact model
    label and primary key select that copy, and the current operation id
    keeps out an older snapshot of a reused primary key. The movement's
    original creation audit is left as the retention cleanup stored it.
    """
    entries = AuditLog.objects.filter(
        user_id=user_id,
        model_name=model_name,
        object_pk=str(object_id),
        action=AuditLog.Action.DELETE,
        kind__in=_STATEMENT_AUDIT_KINDS,
    )
    operation_id = current_operation_id()
    if operation_id is not None:
        entries = entries.filter(operation_id=operation_id)
    for entry in entries.iterator(
        chunk_size=constants.STATEMENT_AUDIT_SCAN_CHUNK_SIZE,
    ):
        scrubbed = _scrub_diff(entry.diff)
        if scrubbed != entry.diff:
            AuditLog.objects.filter(pk=entry.pk).update(diff=scrubbed)


def _collect_created_movement(
    transaction_ids: set[int],
    transfer_ids: set[int],
    decision: str,
    transaction_id: int | None,
    transfer_id: int | None,
) -> None:
    """Add the typed movement id a NEW or TRANSFERRED decision created."""
    if decision not in CREATED_DECISIONS:
        return
    if transaction_id is not None:
        transaction_ids.add(transaction_id)
    if transfer_id is not None:
        transfer_ids.add(transfer_id)


def _collect_deleted_movement(
    transaction_ids: dict[int, datetime],
    transfer_ids: dict[int, datetime],
    *,
    decision: str,
    transaction_id: int | None,
    transfer_id: int | None,
    deleted_at: datetime,
) -> None:
    """Save a released movement id with the time it stopped being live."""
    if decision not in CREATED_DECISIONS:
        return
    for ids, movement_id in (
        (transaction_ids, transaction_id),
        (transfer_ids, transfer_id),
    ):
        if movement_id is None:
            continue
        known = ids.get(movement_id)
        if known is None:
            ids[movement_id] = deleted_at
        else:
            ids[movement_id] = min(known, deleted_at)


def _collect_delete_snapshot(
    keys: set[tuple[UUID, str, str]],
    legacy_keys: set[int],
    *,
    operation_id: UUID | None,
    decision: str,
    transaction_pk: int | None,
    transfer_pk: int | None,
    upload: BankStatementUpload,
    deleted_at: datetime,
) -> None:
    """Save the exact deletion audit copy a release decision confirmed.

    A decision saved before the release operation id existed has no exact
    operation, so the deletion copy nearest the same safety window is
    resolved instead. A deletion of a primary key taken again after the
    decision is never selected.
    """
    if decision not in CREATED_DECISIONS:
        return
    movements = (
        (TRANSACTION_LABEL, transaction_pk),
        (TRANSFER_LABEL, transfer_pk),
    )
    for model_name, movement_pk in movements:
        if movement_pk is None:
            continue
        if operation_id is not None:
            keys.add((operation_id, model_name, str(movement_pk)))
            continue
        _collect_legacy_delete_snapshot(
            legacy_keys,
            upload,
            model_name,
            movement_pk,
            deleted_at,
        )


def _collect_legacy_delete_snapshot(
    keys: set[int],
    upload: BankStatementUpload,
    model_name: str,
    object_pk: int,
    released_at: datetime,
) -> None:
    """Resolve the deletion copy of a decision without an operation id.

    The release decision is written right before the movement is deleted,
    so the copy nearest the release deadline belongs to it: a manual
    movement deleted before the statement one was created stays earlier
    and keeps its own copy. A primary key taken again after the release
    is skipped, because that deletion released a different movement.
    """
    snapshots = (
        AuditLog.objects.filter(
            user_id=upload.user_id,
            model_name=model_name,
            object_pk=str(object_pk),
            action=AuditLog.Action.DELETE,
            kind__in=_STATEMENT_AUDIT_KINDS,
            created_at__gte=upload.created_at,
            created_at__lte=(released_at + _LEGACY_DELETE_SNAPSHOT_TOLERANCE),
        )
        .order_by('-created_at', '-pk')
        .values_list('pk', 'created_at')
    )
    for snapshot_pk, deleted_at in snapshots:
        if _movement_created_since(
            upload,
            model_name,
            object_pk,
            released_at,
            deleted_at,
        ):
            continue
        keys.add(snapshot_pk)
        return


def _movement_created_since(
    upload: BankStatementUpload,
    model_name: str,
    object_pk: int,
    released_at: datetime,
    deleted_at: datetime,
) -> bool:
    """Return whether the released id was created again before deleting."""
    return (
        AuditLog.objects.filter(
            user_id=upload.user_id,
            model_name=model_name,
            object_pk=str(object_pk),
            created_at__gte=released_at,
            created_at__lt=deleted_at,
        )
        .filter(
            Q(action=AuditLog.Action.CREATE)
            | Q(kind__in=_STATEMENT_AUDIT_KINDS),
        )
        .exclude(action=AuditLog.Action.DELETE)
        .exists()
    )


def _deleted_movement_starts(
    upload: BankStatementUpload,
    transaction_ids: dict[int, datetime],
    transfer_ids: dict[int, datetime],
) -> dict[tuple[str, int], datetime]:
    """Return when each released id started living its current life."""
    starts: dict[tuple[str, int], datetime] = {}
    for model_name, ids in (
        (TRANSACTION_LABEL, transaction_ids),
        (TRANSFER_LABEL, transfer_ids),
    ):
        if not ids:
            continue
        for movement_id in ids:
            starts[(model_name, movement_id)] = upload.created_at
        max_released = max(ids.values())
        prior_deletes = (
            AuditLog.objects.filter(
                user_id=upload.user_id,
                model_name=model_name,
                object_pk__in=[str(pk) for pk in ids],
                action=AuditLog.Action.DELETE,
                kind__in=_STATEMENT_AUDIT_KINDS,
                created_at__gte=upload.created_at,
                created_at__lt=max_released,
            )
            .order_by('-created_at', '-pk')
            .values_list('object_pk', 'created_at')
        )
        for raw_pk, deleted_at in prior_deletes:
            movement_id = int(raw_pk)
            released_at = ids.get(movement_id)
            if released_at is None or deleted_at >= released_at:
                continue
            key = (model_name, movement_id)
            starts[key] = max(starts[key], deleted_at)
    return starts


def _is_statement_audit_copy(
    entry: AuditLog,
    provenance: _AuditProvenance,
) -> bool:
    """Return whether one audit entry belongs to this upload's movement."""
    if entry.model_name == TRANSACTION_LABEL:
        created_ids = provenance.transaction_ids
        deleted_ids = provenance.deleted_transaction_ids
    elif entry.model_name == TRANSFER_LABEL:
        created_ids = provenance.transfer_ids
        deleted_ids = provenance.deleted_transfer_ids
    else:
        return False
    # A deletion snapshot is bank payload only when the release decision
    # selected exactly this copy. A reused primary key never reaches an
    # unrelated snapshot.
    if entry.action == AuditLog.Action.DELETE:
        return _is_delete_audit_copy(entry, provenance)
    movement_id = _int_or_none(entry.object_pk)
    if movement_id is not None:
        if movement_id in created_ids:
            return True
        released_at = deleted_ids.get(movement_id)
        if released_at is not None:
            # A movement created after the release reused the primary key;
            # its own audit copy is not a statement copy. A copy older
            # than the latest deletion of the same id belongs to an
            # earlier, unrelated movement.
            started_at = provenance.deleted_movement_starts.get(
                (entry.model_name, movement_id),
                entry.created_at,
            )
            return started_at <= entry.created_at <= released_at
    return _has_technical_match(entry, provenance)


def _is_delete_audit_copy(
    entry: AuditLog,
    provenance: _AuditProvenance,
) -> bool:
    """Return whether a deletion snapshot belongs to this upload's movement."""
    if entry.pk in provenance.legacy_delete_snapshot_ids:
        return True
    return (
        entry.operation_id is not None
        and (entry.operation_id, entry.model_name, entry.object_pk)
        in provenance.delete_snapshots
    )


def _has_technical_match(
    entry: AuditLog,
    provenance: _AuditProvenance,
) -> bool:
    """Return whether safe technical keys still prove the audit copy."""
    diff = entry.diff if isinstance(entry.diff, dict) else {}
    if provenance.fingerprints & _audit_values(diff, 'source_fingerprint'):
        return True
    if not (
        provenance.file_hash
        and provenance.row_positions
        & _audit_values(diff, 'source_row_position')
        and provenance.file_hash in _audit_values(diff, 'source_file_hash')
    ):
        return False
    accounts = _audit_values(diff, 'account_id')
    accounts.update(_audit_values(diff, 'from_account_id'))
    accounts.update(_audit_values(diff, 'to_account_id'))
    return provenance.account_id in accounts


def _int_or_none(value: str) -> int | None:
    """Parse an audit object primary key without trusting its format."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _audit_values(diff: Any, field: str) -> set[Any]:
    """Return every stored side of one field from an audit diff."""
    if not isinstance(diff, dict):
        return set()
    values: set[Any] = set()
    for section in ('created', 'deleted'):
        payload = diff.get(section)
        if isinstance(payload, dict) and field in payload:
            values.add(payload[field])
    changed = diff.get('changed')
    if isinstance(changed, dict):
        sides = changed.get(field)
        if isinstance(sides, dict):
            values.update(
                side
                for side in (sides.get('old'), sides.get('new'))
                if side is not None
            )
    return values


def _scrub_diff(diff: Any) -> Any:
    """Remove bank-derived values from one stored audit diff."""
    if not isinstance(diff, dict):
        return diff
    scrubbed: dict[str, Any] = dict(diff)
    for section in ('created', 'deleted'):
        values = scrubbed.get(section)
        if isinstance(values, dict):
            scrubbed[section] = {
                key: value
                for key, value in values.items()
                if key not in _BANK_COPY_FIELDS
            }
    changes = scrubbed.get('changed')
    if isinstance(changes, dict):
        scrubbed['changed'] = {
            key: value
            for key, value in changes.items()
            if key not in _BANK_COPY_FIELDS
        }
    return scrubbed

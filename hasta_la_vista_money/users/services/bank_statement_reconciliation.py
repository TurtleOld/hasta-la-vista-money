from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, TypeVar

from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import (
    BooleanField,
    Count,
    ExpressionWrapper,
    Q,
    QuerySet,
)
from django.db.models.functions import Now
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import (
    Account,
    TransferMoneyLog,
)
from hasta_la_vista_money.finance_account.services.balance_service import (
    BalanceService,
)
from hasta_la_vista_money.system.models import AuditOperationKind
from hasta_la_vista_money.system.services.audit_context import audit_operation
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import (
    BankStatementCandidate,
    BankStatementDecisionAudit,
    BankStatementRow,
    BankStatementUpload,
    User,
)
from hasta_la_vista_money.users.protocols.services import (
    StatementBalanceVerificationServiceProtocol,
)
from hasta_la_vista_money.users.repositories.transfer_matching import (
    TRANSFER_DATE_WINDOW,
    find_mirroring_transfers,
    local_row_date,
    transfer_mirrors_row,
)
from hasta_la_vista_money.users.services.statement_completion import (
    is_statement_complete,
)


class InvalidReconciliationDecisionError(ValueError):
    """Raised when a statement row decision is unsupported."""


class ReconciliationDecisionConflictError(ValueError):
    """Raised when a decided row receives a different decision."""


class StaleStatementCandidateError(ValueError):
    """Raised when a selected candidate is no longer current."""


class ReconciliationExpiredError(ValueError):
    """Raised when a statement reconciliation deadline has passed."""


class AmbiguousStatementCandidateError(ValueError):
    """Raised when safe automatic linking has multiple current candidates."""


class _RevisionRetryError(Exception):
    """Signal that a row's movement changed while locks were taken."""


# Statement data is kept only until the ADR-0003 retention deadline.
_AVAILABLE_UPLOAD = Q(expires_at__gt=Now(), retention_cleaned_at__isnull=True)


def row_uses_calendar_date(row: BankStatementRow) -> bool:
    """Return whether the row compares by calendar day, not by an instant.

    A statement without a bank time keeps midnight, so a movement the owner
    recorded later that day must still match. Rows imported before the
    parser marked such statements carry ``match_calendar_date`` false but
    keep the same midnight timestamp, so both cases follow one rule.
    """
    if row.match_calendar_date:
        return True
    transaction_date = row.transaction_date
    return (
        transaction_date is not None
        and timezone.localtime(transaction_date).time() == time.min
    )


def ensure_upload_available(
    row_id: int,
    upload: BankStatementUpload,
) -> None:
    """Reject a row whose statement data is expired or already cleaned."""
    if (
        upload.retention_cleaned_at is not None
        or timezone.now() >= upload.expires_at
    ):
        raise ReconciliationExpiredError(row_id)


_OUTCOMES = frozenset(
    {
        constants.STATEMENT_OUTCOME_ALL,
        BankStatementRow.Decision.PENDING,
        BankStatementRow.Decision.LINKED,
        BankStatementRow.Decision.NEW,
        BankStatementRow.Decision.NEEDS_TRANSFER,
        BankStatementRow.Decision.TRANSFERRED,
        BankStatementRow.Decision.NOT_A_PAYMENT,
    },
)


@dataclass(frozen=True)
class CandidateConflict:
    """Represent a current match that already closes another statement row."""

    description: str
    date: datetime
    amount: Decimal


@dataclass(frozen=True)
class RowCandidates:
    """Candidates offered for one row and the matches taken by another."""

    candidates: list[BankStatementCandidate]
    conflicts: list[CandidateConflict]


_Movement = TypeVar('_Movement', Transaction, TransferMoneyLog)


@dataclass(frozen=True)
class BulkDecisionResult:
    """Represent the outcome of one independently processed statement row."""

    row_id: int
    outcome: str

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation of the result."""
        return asdict(self)


class BankStatementReconciliationService:
    """Apply an owner decision to a probable statement duplicate."""

    def __init__(
        self,
        balance_service: BalanceService | None = None,
        *,
        balance_verification_service: (
            StatementBalanceVerificationServiceProtocol | None
        ) = None,
    ) -> None:
        self._balance_service = balance_service or BalanceService()
        self._balance_verification_service = balance_verification_service

    @staticmethod
    def upload_history(user_id: int) -> QuerySet[BankStatementUpload]:
        return (
            BankStatementUpload.objects.filter(
                user_id=user_id,
                account__user_id=user_id,
            )
            .select_related('account')
            .annotate(
                markup_count=Count(
                    'statement_rows',
                    filter=Q(
                        statement_rows__decision=(
                            BankStatementRow.Decision.AWAITING_MARKUP
                        ),
                    ),
                ),
                available=ExpressionWrapper(
                    _AVAILABLE_UPLOAD,
                    output_field=BooleanField(),
                ),
            )
            .order_by('-created_at')
        )

    @staticmethod
    def available_uploads(user_id: int) -> QuerySet[BankStatementUpload]:
        return BankStatementUpload.objects.filter(
            _AVAILABLE_UPLOAD,
            user_id=user_id,
            account__user_id=user_id,
        )

    @staticmethod
    def resolve_outcome(
        upload: BankStatementUpload,
        requested: str | None,
    ) -> str:
        if requested in _OUTCOMES:
            return requested
        if requested:
            return BankStatementRow.Decision.PENDING
        has_pending = BankStatementRow.objects.filter(
            upload=upload,
            decision=BankStatementRow.Decision.PENDING,
        ).exists()
        return (
            BankStatementRow.Decision.PENDING
            if has_pending
            else constants.STATEMENT_OUTCOME_ALL
        )

    @staticmethod
    def reconciliation_rows(
        upload: BankStatementUpload,
        outcome: str,
    ) -> QuerySet[BankStatementRow]:
        rows = BankStatementRow.objects.filter(upload=upload)
        if outcome == BankStatementRow.Decision.LINKED:
            rows = rows.filter(
                decision__in=(
                    BankStatementRow.Decision.LINKED,
                    BankStatementRow.Decision.ALREADY_RECORDED,
                ),
            )
        elif outcome != constants.STATEMENT_OUTCOME_ALL:
            rows = rows.filter(decision=outcome)
        else:
            # Exclusions and legacy skips are caveats of their own section.
            rows = rows.exclude(decision=BankStatementRow.Decision.SKIPPED)
        return rows.select_related('upload__account').order_by(
            'transaction_date',
            'pk',
        )

    def decide(
        self,
        row_id: int,
        decision: str,
        user_id: int,
        candidate_id: int | None = None,
        exclusion_code: str = '',
    ) -> BankStatementRow:
        """Apply one owner decision to one row, as its own audit operation."""
        with audit_operation(
            kind=AuditOperationKind.STATEMENT_IMPORT_RESOLUTION,
        ):
            return self._decide(
                row_id,
                decision,
                user_id,
                candidate_id,
                exclusion_code=exclusion_code,
            )

    @transaction.atomic
    def _decide(
        self,
        row_id: int,
        decision: str,
        user_id: int,
        candidate_id: int | None = None,
        *,
        exclusion_code: str = '',
        require_unique: bool = False,
        finalize: bool = True,
    ) -> BankStatementRow:
        # A movement is locked before the statement: deleting a movement
        # takes it first and only then the statement rows and uploads, so
        # the opposite order would deadlock with the deletion.
        movement = None
        if (
            decision == BankStatementRow.Decision.LINKED
            and candidate_id is not None
        ):
            movement = self._lock_candidate_movement(
                row_id,
                user_id,
                candidate_id,
            )
        upload = self._lock_upload(row_id, user_id)
        row = (
            BankStatementRow.objects.select_for_update(of=('self',))
            .select_related('upload__account')
            .get(
                pk=row_id,
                upload=upload,
            )
        )
        row.upload = upload
        if row.decision != BankStatementRow.Decision.PENDING:
            if row.decision != decision:
                raise ReconciliationDecisionConflictError(decision)
            if decision == BankStatementRow.Decision.LINKED:
                candidate = self._validated_candidate(row, candidate_id)
                linked = candidate.transaction or candidate.transfer
                if linked is None or not self._row_links_movement(
                    row,
                    linked,
                ):
                    raise ReconciliationDecisionConflictError(candidate_id)
            return row
        ensure_upload_available(row_id, row.upload)
        self._apply_decision(
            row,
            user_id,
            decision,
            candidate_id,
            movement,
            require_unique=require_unique,
            exclusion_code=exclusion_code,
        )

        row.exclusion_code = exclusion_code
        row.decision = decision
        row.decided_at = timezone.now()
        row.save(
            update_fields=[
                'transaction',
                'transfer',
                'exclusion_code',
                'decision',
                'decided_at',
            ],
        )
        BankStatementDecisionAudit.objects.create(
            row=row,
            actor_id=user_id,
            decision=decision,
            previous_decision=BankStatementRow.Decision.PENDING,
            exclusion_code=row.exclusion_code,
            transaction=row.transaction,
            transfer=row.transfer,
        )
        if finalize:
            self.refresh_outcome_counts(upload)
            if self._balance_verification_service is not None:
                self._balance_verification_service.verify_completed(upload)
        return row

    def _apply_decision(
        self,
        row: BankStatementRow,
        user_id: int,
        decision: str,
        candidate_id: int | None,
        movement: Transaction | TransferMoneyLog | None,
        *,
        require_unique: bool,
        exclusion_code: str,
    ) -> None:
        """Turn one owner decision into the row's movement and state."""
        if decision == BankStatementRow.Decision.LINKED:
            self._apply_linked_decision(
                row,
                user_id,
                candidate_id,
                movement,
                require_unique=require_unique,
            )
            return
        if decision == BankStatementRow.Decision.SKIPPED:
            if exclusion_code not in BankStatementRow.ExclusionCode.values:
                raise InvalidReconciliationDecisionError('exclusion_code')
            row.transaction = None
            row.transfer = None
            return
        if decision != BankStatementRow.Decision.NEW:
            raise InvalidReconciliationDecisionError(decision)
        row.transaction = self._create_transaction(row)
        row.transfer = None

    def _apply_linked_decision(
        self,
        row: BankStatementRow,
        user_id: int,
        candidate_id: int | None,
        movement: Transaction | TransferMoneyLog | None,
        *,
        require_unique: bool,
    ) -> None:
        """Validate and link the candidate after the movement was locked."""
        candidate = self._validated_candidate(row, candidate_id)
        if require_unique and not self._is_unique_candidate(row, candidate):
            raise AmbiguousStatementCandidateError(row.pk)
        if movement is None:
            movement = self._lock_candidate_movement(
                row.pk,
                user_id,
                candidate.pk,
            )
        elif not self._candidate_matches_movement(candidate, movement):
            raise StaleStatementCandidateError(candidate_id)
        if not self._movement_is_current(row, movement):
            raise StaleStatementCandidateError(candidate_id)
        self._link_movement(row, movement)

    def revise_linked_to_new(
        self,
        row_id: int,
        user_id: int,
    ) -> BankStatementRow:
        """Replace a linked decision with one newly imported transaction."""
        with audit_operation(
            kind=AuditOperationKind.STATEMENT_IMPORT_RESOLUTION,
        ):
            for _attempt in range(3):
                try:
                    with transaction.atomic():
                        return self._revise_linked_to_new(row_id, user_id)
                except _RevisionRetryError:
                    continue
            raise ReconciliationDecisionConflictError('movement')

    def _revise_linked_to_new(
        self,
        row_id: int,
        user_id: int,
    ) -> BankStatementRow:
        # The revised movement is locked before the upload and the row, so
        # deleting it (which takes the movement first) cannot wait for an
        # upload this revision already holds.
        transaction_id, transfer_id = self._row_movement_ids(row_id, user_id)
        self._lock_revision_movement(transaction_id, transfer_id, user_id)
        upload = self._lock_upload(row_id, user_id)
        row = (
            BankStatementRow.objects.select_for_update(of=('self',))
            .select_related('upload__account')
            .get(
                pk=row_id,
                upload=upload,
            )
        )
        row.upload = upload
        if (row.transaction_id, row.transfer_id) != (
            transaction_id,
            transfer_id,
        ):
            raise _RevisionRetryError(row_id)
        if row.decision == BankStatementRow.Decision.NEW:
            return row
        if row.decision != BankStatementRow.Decision.LINKED:
            raise ReconciliationDecisionConflictError(row.decision)
        ensure_upload_available(row_id, row.upload)

        previous_transaction = row.transaction
        previous_transfer = row.transfer
        row.transfer = None
        if row.markup_origin:
            # A row decided on the markup page keeps its own queue: the
            # revision reopens it instead of importing behind markup.
            row.transaction = None
            row.decision = BankStatementRow.Decision.AWAITING_MARKUP
            row.decided_at = None
        else:
            row.transaction = self._create_transaction(row)
            row.decision = BankStatementRow.Decision.NEW
            row.decided_at = timezone.now()
        row.save(
            update_fields=[
                'transaction',
                'transfer',
                'decision',
                'decided_at',
            ],
        )
        BankStatementDecisionAudit.objects.create(
            row=row,
            actor_id=user_id,
            decision=row.decision,
            previous_decision=BankStatementRow.Decision.LINKED,
            previous_transaction=previous_transaction,
            previous_transfer=previous_transfer,
            transaction=row.transaction,
        )
        self.refresh_outcome_counts(upload)
        if (
            not row.markup_origin
            and self._balance_verification_service is not None
        ):
            self._balance_verification_service.verify_completed(upload)
        return row

    def bulk_decide(
        self,
        row_ids: list[int],
        decision: str,
        user_id: int,
        upload_id: int,
    ) -> list[BulkDecisionResult]:
        """Apply a decision independently to each selected statement row.

        One audit operation covers the whole batch, set once outside the
        per-row loop — the rows share one user action even though each is
        decided independently.
        """
        results = []
        decided = False
        with audit_operation(
            kind=AuditOperationKind.STATEMENT_IMPORT_RESOLUTION,
        ):
            try:
                for row_id in dict.fromkeys(row_ids):
                    try:
                        BankStatementRow.objects.only('pk').get(
                            pk=row_id,
                            upload_id=upload_id,
                            upload__user_id=user_id,
                            upload__account__user_id=user_id,
                        )
                        if decision == BankStatementRow.Decision.LINKED:
                            self._decide_linked_if_unique(
                                row_id,
                                user_id,
                                upload_id,
                                finalize=False,
                            )
                        else:
                            self._decide(
                                row_id,
                                decision,
                                user_id,
                                finalize=False,
                            )
                        decided = True
                        results.append(BulkDecisionResult(row_id, decision))
                    except BankStatementRow.DoesNotExist:
                        results.append(BulkDecisionResult(row_id, 'not_found'))
                    except StaleStatementCandidateError:
                        results.append(BulkDecisionResult(row_id, 'stale'))
                    except AmbiguousStatementCandidateError:
                        results.append(BulkDecisionResult(row_id, 'ambiguous'))
                    except ReconciliationExpiredError:
                        results.append(BulkDecisionResult(row_id, 'expired'))
                    except (
                        InvalidReconciliationDecisionError,
                        ReconciliationDecisionConflictError,
                    ):
                        results.append(BulkDecisionResult(row_id, 'conflict'))
                    except DatabaseError:
                        results.append(BulkDecisionResult(row_id, 'error'))
            finally:
                if decided:
                    self._finalize_upload(upload_id, user_id)
        return results

    def _finalize_upload(self, upload_id: int, user_id: int) -> None:
        upload = (
            BankStatementUpload.objects.filter(
                pk=upload_id,
                user_id=user_id,
                account__user_id=user_id,
            )
            .select_related('account')
            .first()
        )
        if upload is None:
            return
        self.refresh_outcome_counts(upload)
        if self._balance_verification_service is not None:
            self._balance_verification_service.verify_completed(upload)

    @transaction.atomic
    def _decide_linked_if_unique(
        self,
        row_id: int,
        user_id: int,
        upload_id: int,
        *,
        finalize: bool = True,
    ) -> BankStatementRow:
        # The candidate is discovered before any statement lock: locking a
        # movement must come before the upload and row locks (see _decide).
        row = BankStatementRow.objects.select_related('upload__account').get(
            pk=row_id,
            upload_id=upload_id,
            upload__user_id=user_id,
            upload__account__user_id=user_id,
        )
        if row.decision == BankStatementRow.Decision.LINKED:
            return row
        candidate_ids = [
            candidate.pk
            for candidate in row.candidates.select_related(
                'transaction',
                'transfer',
            )
            if self._candidate_is_current(row, candidate)
        ]
        if len(candidate_ids) > 1:
            raise AmbiguousStatementCandidateError(row_id)
        if not candidate_ids:
            raise StaleStatementCandidateError(row_id)
        return self._decide(
            row_id,
            BankStatementRow.Decision.LINKED,
            user_id,
            candidate_ids[0],
            require_unique=True,
            finalize=finalize,
        )

    @staticmethod
    def _row_movement_ids(
        row_id: int,
        user_id: int,
    ) -> tuple[int | None, int | None]:
        """Read the movement ids a revision must lock before its statement."""
        return (
            BankStatementRow.objects.filter(
                pk=row_id,
                upload__user_id=user_id,
                upload__account__user_id=user_id,
            )
            .values_list('transaction_id', 'transfer_id')
            .get()
        )

    @staticmethod
    def _lock_revision_movement(
        transaction_id: int | None,
        transfer_id: int | None,
        user_id: int,
    ) -> None:
        """Lock the movement a revision replaces before the statement.

        ``FOR NO KEY UPDATE`` serializes with the ``FOR UPDATE`` and the
        ``DELETE`` of a movement deletion, while the ``KEY SHARE`` the
        audit's previous-movement reference needs stays compatible with it.
        """
        if transaction_id is not None:
            locked_transaction = (
                Transaction.objects.select_for_update(
                    no_key=True,
                    of=('self',),
                )
                .filter(pk=transaction_id, user_id=user_id)
                .first()
            )
            if locked_transaction is None:
                raise _RevisionRetryError(transaction_id)
            return
        if transfer_id is not None:
            locked_transfer = (
                TransferMoneyLog.objects.select_for_update(
                    no_key=True,
                    of=('self',),
                )
                .filter(pk=transfer_id, user_id=user_id)
                .first()
            )
            if locked_transfer is None:
                raise _RevisionRetryError(transfer_id)

    @staticmethod
    def _lock_upload(row_id: int, user_id: int) -> BankStatementUpload:
        return (
            BankStatementUpload.objects.select_for_update(of=('self',))
            .filter(
                statement_rows__pk=row_id,
                user_id=user_id,
                account__user_id=user_id,
            )
            .get()
        )

    @staticmethod
    @transaction.atomic
    def refresh_outcome_counts(upload: BankStatementUpload) -> None:
        """Synchronize persisted row outcomes with the upload under its lock."""
        upload.refresh_from_db(
            from_queryset=BankStatementUpload.objects.select_for_update(),
            fields=[
                'status',
                'retention_cleaned_at',
                'total_transactions',
                'income_count',
                'expense_count',
            ],
        )
        decisions = (
            BankStatementRow.objects.filter(upload=upload)
            .values(
                'decision',
            )
            .annotate(count=Count('pk'))
        )
        counts = {item['decision']: item['count'] for item in decisions}
        upload.linked_count = counts.get(
            BankStatementRow.Decision.LINKED,
            0,
        ) + counts.get(BankStatementRow.Decision.ALREADY_RECORDED, 0)
        upload.awaiting_decision_count = counts.get(
            BankStatementRow.Decision.PENDING,
            0,
        )
        upload.needs_transfer_count = counts.get(
            BankStatementRow.Decision.NEEDS_TRANSFER,
            0,
        )
        upload.expired_count = counts.get(
            BankStatementRow.Decision.EXPIRED,
            0,
        )
        # Auto-posted rows and manual markup rows both count as one movement:
        # an auto-posted row is also present in income_count/expense_count,
        # so the larger of the two measures avoids counting it twice.
        upload.imported_count = max(
            upload.income_count + upload.expense_count,
            counts.get(BankStatementRow.Decision.NEW, 0),
        )
        update_fields = [
            'linked_count',
            'awaiting_decision_count',
            'needs_transfer_count',
            'expired_count',
            'imported_count',
        ]
        if upload.retention_cleaned_at is None and upload.status in {
            BankStatementUpload.Status.AWAITING_CONFIRMATION,
            BankStatementUpload.Status.COMPLETED,
        }:
            upload.status = (
                BankStatementUpload.Status.COMPLETED
                if is_statement_complete(upload)
                else BankStatementUpload.Status.AWAITING_CONFIRMATION
            )
            update_fields.append('status')
        upload.save(update_fields=update_fields)

    def _validated_candidate(
        self,
        row: BankStatementRow,
        candidate_id: int | None,
    ) -> BankStatementCandidate:
        if candidate_id is None:
            raise InvalidReconciliationDecisionError('candidate')
        candidate = (
            BankStatementCandidate.objects.filter(
                pk=candidate_id,
                row=row,
            )
            .select_related('transaction', 'transfer')
            .first()
        )
        if candidate is None or not self._candidate_is_current(row, candidate):
            raise StaleStatementCandidateError(candidate_id)
        if candidate.transaction is None and candidate.transfer is None:
            raise StaleStatementCandidateError(candidate_id)
        return candidate

    def _lock_candidate_movement(
        self,
        row_id: int,
        user_id: int,
        candidate_id: int,
    ) -> Transaction | TransferMoneyLog:
        """Lock the candidate movement before the statement upload and row.

        A statement row deletion takes the movement first and only then its
        upload, so the opposite order would deadlock with it. The movement
        is re-read under its lock later, because it may be edited or deleted
        between this read and the lock.
        """
        candidate = (
            BankStatementCandidate.objects.filter(
                pk=candidate_id,
                row_id=row_id,
                row__upload__user_id=user_id,
                row__upload__account__user_id=user_id,
            )
            .only('transaction_id', 'transfer_id')
            .first()
        )
        if candidate is None:
            raise StaleStatementCandidateError(candidate_id)
        if candidate.transaction_id is not None:
            try:
                return Transaction.objects.select_for_update(
                    of=('self',),
                ).get(pk=candidate.transaction_id)
            except Transaction.DoesNotExist:
                raise StaleStatementCandidateError(candidate_id) from None
        if candidate.transfer_id is not None:
            transfer = (
                TransferMoneyLog.objects.select_for_update(of=('self',))
                .filter(pk=candidate.transfer_id)
                .first()
            )
            if transfer is None:
                raise StaleStatementCandidateError(candidate_id)
            return transfer
        raise StaleStatementCandidateError(candidate_id)

    def _is_unique_candidate(
        self,
        row: BankStatementRow,
        candidate: BankStatementCandidate,
    ) -> bool:
        candidate_ids = [
            item.pk
            for item in row.candidates.select_related(
                'transaction',
                'transfer',
            )
            if self._candidate_is_current(row, item)
        ]
        return candidate_ids == [candidate.pk]

    @staticmethod
    def _candidate_matches_movement(
        candidate: BankStatementCandidate,
        movement: Transaction | TransferMoneyLog,
    ) -> bool:
        if isinstance(movement, TransferMoneyLog):
            return candidate.transfer_id == movement.pk
        return candidate.transaction_id == movement.pk

    def _movement_is_current(
        self,
        row: BankStatementRow,
        movement: Transaction | TransferMoneyLog,
    ) -> bool:
        if isinstance(movement, TransferMoneyLog):
            return self._transfer_is_current(row, movement)
        return self._transaction_is_current(row, movement)

    @staticmethod
    def _row_links_movement(
        row: BankStatementRow,
        movement: Transaction | TransferMoneyLog,
    ) -> bool:
        if isinstance(movement, TransferMoneyLog):
            return row.transfer_id == movement.pk
        return row.transaction_id == movement.pk

    @staticmethod
    def _link_movement(
        row: BankStatementRow,
        movement: Transaction | TransferMoneyLog,
    ) -> None:
        """Link the already locked movement against another row."""
        if isinstance(movement, TransferMoneyLog):
            sharing = BankStatementRow.objects.filter(
                transfer=movement,
                transaction_type=row.transaction_type,
            ).exclude(pk=row.pk)
            if sharing.exists():
                raise ReconciliationDecisionConflictError('transfer')
            row.transfer = movement
            row.transaction = None
            return
        if (
            BankStatementRow.objects.filter(transaction=movement)
            .exclude(pk=row.pk)
            .exists()
        ):
            raise ReconciliationDecisionConflictError('transaction')
        row.transaction = movement
        row.transfer = None

    def _candidate_is_current(
        self,
        row: BankStatementRow,
        candidate: BankStatementCandidate,
    ) -> bool:
        transaction = candidate.transaction
        if transaction is not None:
            return self._transaction_is_current(row, transaction)
        transfer = candidate.transfer
        if transfer is not None:
            return self._transfer_is_current(row, transfer)
        return False

    @staticmethod
    def _movement_bounds(
        row: BankStatementRow,
    ) -> tuple[str, Decimal, datetime] | None:
        transaction_type = row.transaction_type
        amount = row.amount
        transaction_date = row.transaction_date
        if (
            transaction_type is None
            or amount is None
            or transaction_date is None
        ):
            return None
        return transaction_type, amount, transaction_date

    def _transaction_is_current(
        self,
        row: BankStatementRow,
        candidate: Transaction,
    ) -> bool:
        bounds = self._movement_bounds(row)
        if bounds is None:
            return False
        transaction_type, amount, transaction_date = bounds
        date_matches = candidate.date == transaction_date
        if row_uses_calendar_date(row):
            date_matches = (
                timezone.localtime(candidate.date).date()
                == timezone.localtime(transaction_date).date()
            )
        return bool(
            candidate.account_id == row.upload.account_id
            and candidate.user_id == row.upload.user_id
            and candidate.type == transaction_type
            and candidate.amount == amount
            and date_matches,
        )

    def _transfer_is_current(
        self,
        row: BankStatementRow,
        transfer: TransferMoneyLog,
    ) -> bool:
        bounds = self._movement_bounds(row)
        if bounds is None:
            return False
        transaction_type, amount, transaction_date = bounds
        return (
            find_mirroring_transfers(
                account=row.upload.account,
                user=row.upload.user,
                transaction_type=transaction_type,
                amount=amount,
                row_date=local_row_date(transaction_date),
                exclude_row_id=row.pk,
            )
            .filter(pk=transfer.pk)
            .exists()
        )

    def current_candidates(
        self,
        row: BankStatementRow,
    ) -> QuerySet[Transaction]:
        bounds = self._movement_bounds(row)
        if bounds is None:
            return Transaction.objects.none()
        transaction_type, amount, transaction_date = bounds
        candidates = Transaction.objects.without_adjustments().filter(
            account=row.upload.account,
            user=row.upload.user,
            type=transaction_type,
            amount=amount,
        )
        if row_uses_calendar_date(row):
            return candidates.filter(
                date__date=local_row_date(transaction_date),
            ).order_by('date', 'pk')
        return candidates.filter(date=transaction_date).order_by(
            'date',
            'pk',
        )

    def refresh_candidates(
        self,
        rows: Sequence[BankStatementRow],
    ) -> dict[int, RowCandidates]:
        """Rebuild the candidate snapshot of every pending row on a page.

        The snapshot is written once, when the statement is imported, so a
        movement recorded afterwards never reached the page and a stale
        match stayed offerable. Re-reading the ledger on open keeps the page
        honest with a fixed number of queries per page instead of per row.
        A match that already closes another row is not offered but
        reported: it is the reason a row can look empty.
        """
        if not rows:
            return {}
        pending = [row for row in rows if self._needs_refresh(row)]
        conflicts: dict[int, list[CandidateConflict]] = {}
        if pending:
            free, conflicts = self._match_movements(pending)
            self._replace_candidates(pending, free)
        stored = self._stored_candidates(rows)
        return {
            row.pk: RowCandidates(
                candidates=stored.get(row.pk, []),
                conflicts=conflicts.get(row.pk, []),
            )
            for row in rows
        }

    def _needs_refresh(self, row: BankStatementRow) -> bool:
        return (
            row.decision == BankStatementRow.Decision.PENDING
            and self._movement_bounds(row) is not None
        )

    @transaction.atomic
    def _replace_candidates(
        self,
        rows: Sequence[BankStatementRow],
        free: dict[int, list[Transaction | TransferMoneyLog]],
    ) -> None:
        """Synchronize the stored candidates of one page in one write.

        Two requests may rebuild the same page at once, so the insert
        ignores the candidates the other one already wrote instead of
        failing the page with an integrity error.
        """
        stored = self._stored_candidates(rows)
        stale: list[int] = []
        missing: list[BankStatementCandidate] = []
        for row in rows:
            row_stale, row_missing = self._candidate_diff(
                row,
                stored.get(row.pk, []),
                free[row.pk],
            )
            stale.extend(row_stale)
            missing.extend(row_missing)
        if stale:
            BankStatementCandidate.objects.filter(pk__in=stale).delete()
        if missing:
            BankStatementCandidate.objects.bulk_create(
                missing,
                ignore_conflicts=True,
            )

    def _candidate_diff(
        self,
        row: BankStatementRow,
        stored: list[BankStatementCandidate],
        movements: Sequence[Transaction | TransferMoneyLog],
    ) -> tuple[list[int], list[BankStatementCandidate]]:
        """Return the stored candidates to drop and the movements to add."""
        kept = {self._candidate_key(item) for item in stored}
        wanted = {self._movement_key(movement) for movement in movements}
        stale = [
            item.pk
            for item in stored
            if self._candidate_key(item) not in wanted
        ]
        missing = [
            BankStatementCandidate(
                row=row,
                description=self._movement_description(movement)[
                    : constants.TWO_HUNDRED_FIFTY
                ],
                rank=len(stored) + position,
                transaction=(
                    movement if isinstance(movement, Transaction) else None
                ),
                transfer=(
                    movement if isinstance(movement, TransferMoneyLog) else None
                ),
            )
            for position, movement in enumerate(movements)
            if self._movement_key(movement) not in kept
        ]
        return stale, missing

    @staticmethod
    def _movement_key(
        movement: Transaction | TransferMoneyLog,
    ) -> tuple[str, int]:
        return (
            ('transfer', movement.pk)
            if isinstance(movement, TransferMoneyLog)
            else ('transaction', movement.pk)
        )

    @staticmethod
    def _candidate_key(
        candidate: BankStatementCandidate,
    ) -> tuple[str, int | None]:
        if candidate.transaction_id is not None:
            return 'transaction', candidate.transaction_id
        return 'transfer', candidate.transfer_id

    @staticmethod
    def _stored_candidates(
        rows: Sequence[BankStatementRow],
    ) -> dict[int, list[BankStatementCandidate]]:
        """Return the stored candidates of the page in one query."""
        stored: dict[int, list[BankStatementCandidate]] = {}
        for candidate in (
            BankStatementCandidate.objects.filter(row__in=rows)
            .select_related(
                'transaction__category',
                'transfer__from_account',
                'transfer__to_account',
            )
            .order_by('row__pk', 'rank', 'pk')
        ):
            stored.setdefault(candidate.row_id, []).append(candidate)
        return stored

    def _match_movements(
        self,
        rows: Sequence[BankStatementRow],
    ) -> tuple[
        dict[int, list[Transaction | TransferMoneyLog]],
        dict[int, list[CandidateConflict]],
    ]:
        """Match the page's rows against the ledger, querying per kind."""
        account = rows[0].upload.account
        transactions = self._matching_transactions(rows, account)
        transfers = self._matching_transfers(rows, account)
        taken_transactions = self._taken_transactions(transactions)
        taken_transfers = self._taken_transfers(account, transfers)
        free_transactions, transaction_conflicts = self._split_matches(
            rows,
            transactions,
            taken_transactions,
            self._conflict,
        )
        free_transfers, transfer_conflicts = self._split_matches(
            rows,
            transfers,
            taken_transfers,
            self._conflict,
        )
        free: dict[int, list[Transaction | TransferMoneyLog]] = {}
        conflicts: dict[int, list[CandidateConflict]] = {}
        for row in rows:
            free[row.pk] = [
                *free_transactions[row.pk],
                *free_transfers[row.pk],
            ]
            conflicts[row.pk] = [
                *transaction_conflicts[row.pk],
                *transfer_conflicts[row.pk],
            ]
        return free, conflicts

    def _matching_transactions(
        self,
        rows: Sequence[BankStatementRow],
        account: Account,
    ) -> dict[int, list[Transaction]]:
        """Return the page's transaction matches from one query."""
        bounds = self._row_bounds(rows)
        days = [local_row_date(bound[2]) for bound in bounds.values()]
        matches: dict[int, list[Transaction]] = {row.pk: [] for row in rows}
        by_day: dict[tuple[str, Decimal, date], list[Transaction]] = {}
        by_moment: dict[tuple[str, Decimal, datetime], list[Transaction]] = {}
        found = (
            Transaction.objects.without_adjustments()
            .filter(
                account=account,
                user_id=rows[0].upload.user_id,
                type__in={bound[0] for bound in bounds.values()},
                date__date__gte=min(days),
                date__date__lte=max(days),
            )
            .select_related('category')
            .order_by('date', 'pk')
        )
        for movement in found:
            by_day.setdefault(
                (
                    movement.type,
                    movement.amount,
                    local_row_date(movement.date),
                ),
                [],
            ).append(movement)
            by_moment.setdefault(
                (movement.type, movement.amount, movement.date),
                [],
            ).append(movement)
        for row in rows:
            transaction_type, amount, transaction_date = bounds[row.pk]
            if row_uses_calendar_date(row):
                matches[row.pk] = list(
                    by_day.get(
                        (
                            transaction_type,
                            amount,
                            local_row_date(transaction_date),
                        ),
                        [],
                    ),
                )
            else:
                matches[row.pk] = list(
                    by_moment.get(
                        (transaction_type, amount, transaction_date),
                        [],
                    ),
                )
        return matches

    def _matching_transfers(
        self,
        rows: Sequence[BankStatementRow],
        account: Account,
    ) -> dict[int, list[TransferMoneyLog]]:
        """Return the page's mirroring transfer matches from one query."""
        bounds = self._row_bounds(rows)
        days = [local_row_date(bound[2]) for bound in bounds.values()]
        matches: dict[int, list[TransferMoneyLog]] = {
            row.pk: [] for row in rows
        }
        found = (
            TransferMoneyLog.objects.filter(
                Q(from_account_id=account.pk) | Q(to_account_id=account.pk),
                user_id=rows[0].upload.user_id,
                amount__in={bound[1] for bound in bounds.values()},
                exchange_date__date__gte=min(days) - TRANSFER_DATE_WINDOW,
                exchange_date__date__lte=max(days) + TRANSFER_DATE_WINDOW,
            )
            .select_related('from_account', 'to_account')
            .order_by('exchange_date', 'pk')
        )
        for transfer in found:
            for row in rows:
                transaction_type, amount, transaction_date = bounds[row.pk]
                if transfer_mirrors_row(
                    transfer=transfer,
                    account_id=account.pk,
                    user_id=rows[0].upload.user_id,
                    transaction_type=transaction_type,
                    amount=amount,
                    row_date=local_row_date(transaction_date),
                ):
                    matches[row.pk].append(transfer)
        return matches

    @staticmethod
    def _row_bounds(
        rows: Sequence[BankStatementRow],
    ) -> dict[int, tuple[str, Decimal, datetime]]:
        """Return the movement bounds of rows already known to carry them."""
        bounds: dict[int, tuple[str, Decimal, datetime]] = {}
        for row in rows:
            found = BankStatementReconciliationService._movement_bounds(row)
            if found is not None:
                bounds[row.pk] = found
        return bounds

    @staticmethod
    def _taken_transactions(
        matches: dict[int, list[Transaction]],
    ) -> dict[int, int]:
        """Map every matched transaction to the row that already closes it."""
        taken = {
            movement.pk for found in matches.values() for movement in found
        }
        if not taken:
            return {}
        return dict(
            BankStatementRow.objects.filter(
                transaction_id__in=taken,
            ).values_list('transaction_id', 'id'),
        )

    @staticmethod
    def _taken_transfers(
        account: Account,
        matches: dict[int, list[TransferMoneyLog]],
    ) -> dict[int, int]:
        """Map the transfers another row already claims on this end."""
        taken = {
            movement.pk for found in matches.values() for movement in found
        }
        if not taken:
            return {}
        return dict(
            BankStatementRow.objects.filter(
                upload__account=account,
                transfer_id__in=taken,
            ).values_list('transfer_id', 'id'),
        )

    @staticmethod
    def _split_matches(
        rows: Sequence[BankStatementRow],
        matches: dict[int, list[_Movement]],
        taken: dict[int, int],
        conflict_of: Callable[[_Movement], CandidateConflict],
    ) -> tuple[
        dict[int, list[_Movement]],
        dict[int, list[CandidateConflict]],
    ]:
        """Split each row's matches into free movements and taken matches."""
        free: dict[int, list[_Movement]] = {row.pk: [] for row in rows}
        conflicts: dict[int, list[CandidateConflict]] = {
            row.pk: [] for row in rows
        }
        for row in rows:
            for movement in matches[row.pk]:
                owner = taken.get(movement.pk)
                if owner is not None and owner != row.pk:
                    conflicts[row.pk].append(conflict_of(movement))
                else:
                    free[row.pk].append(movement)
        return free, conflicts

    @classmethod
    def _conflict(
        cls,
        movement: Transaction | TransferMoneyLog,
    ) -> CandidateConflict:
        return CandidateConflict(
            description=cls._movement_description(movement),
            date=(
                movement.exchange_date
                if isinstance(movement, TransferMoneyLog)
                else movement.date
            ),
            amount=movement.amount,
        )

    @staticmethod
    def _movement_description(
        movement: Transaction | TransferMoneyLog,
    ) -> str:
        if isinstance(movement, TransferMoneyLog):
            from_account = movement.from_account
            to_account = movement.to_account
            return str(
                _('Перевод: {source} → {target}')
                .format(
                    source=(
                        from_account.name_account
                        if from_account is not None
                        else ''
                    ),
                    target=(
                        to_account.name_account
                        if to_account is not None
                        else ''
                    ),
                )
                .strip(' →'),
            )
        return movement.description or str(movement.category.name)

    def manual_link_movements(
        self,
        row: BankStatementRow,
    ) -> QuerySet[Transaction]:
        """Transactions of the row's account around its bank date.

        The owner may have recorded the movement days away from the bank
        date, so the manual search widens the one-day automatic window.
        The amount must match: linking another sum closes the row without
        the ledger holding the money the bank moved.
        """
        bounds = self._movement_bounds(row)
        if bounds is None:
            return Transaction.objects.none()
        transaction_type, amount, transaction_date = bounds
        day = local_row_date(transaction_date)
        window = timedelta(
            days=constants.STATEMENT_MANUAL_LINK_WINDOW_DAYS,
        )
        taken = BankStatementRow.objects.filter(
            transaction__isnull=False,
        ).exclude(pk=row.pk)
        return (
            Transaction.objects.without_adjustments()
            .filter(
                account=row.upload.account,
                user=row.upload.user,
                type=transaction_type,
                amount=amount,
                date__date__gte=day - window,
                date__date__lte=day + window,
            )
            .exclude(
                pk__in=taken.values_list('transaction_id', flat=True),
            )
            .select_related('category')
            .order_by('-date', '-pk')
        )

    def link_recorded_movement(
        self,
        row_id: int,
        transaction_id: int,
        user_id: int,
    ) -> BankStatementRow:
        """Link a row to the movement the owner picked by hand."""
        with audit_operation(
            kind=AuditOperationKind.STATEMENT_IMPORT_RESOLUTION,
        ):
            return self._link_recorded_movement(
                row_id,
                transaction_id,
                user_id,
            )

    @transaction.atomic
    def _link_recorded_movement(
        self,
        row_id: int,
        transaction_id: int,
        user_id: int,
    ) -> BankStatementRow:
        # The movement is locked before the statement, the order every
        # statement path takes: deleting a movement also takes it first.
        movement = (
            Transaction.objects.select_for_update(of=('self',))
            .filter(pk=transaction_id, user_id=user_id)
            .first()
        )
        if movement is None:
            raise StaleStatementCandidateError(transaction_id)
        upload = self._lock_upload(row_id, user_id)
        row = (
            BankStatementRow.objects.select_for_update(of=('self',))
            .select_related('upload__account')
            .get(
                pk=row_id,
                upload=upload,
            )
        )
        row.upload = upload
        if row.decision == BankStatementRow.Decision.LINKED:
            if row.transaction_id == movement.pk:
                return row
            raise ReconciliationDecisionConflictError(row.decision)
        if row.decision != BankStatementRow.Decision.PENDING:
            raise ReconciliationDecisionConflictError(row.decision)
        ensure_upload_available(row_id, row.upload)
        if not self.manual_link_movements(row).filter(pk=movement.pk).exists():
            raise StaleStatementCandidateError(transaction_id)
        self._link_movement(row, movement)
        row.decision = BankStatementRow.Decision.LINKED
        row.decided_at = timezone.now()
        try:
            row.save(
                update_fields=[
                    'transaction',
                    'transfer',
                    'decision',
                    'decided_at',
                ],
            )
        except IntegrityError:
            raise ReconciliationDecisionConflictError('transaction') from None
        BankStatementDecisionAudit.objects.create(
            row=row,
            actor_id=user_id,
            decision=row.decision,
            previous_decision=BankStatementRow.Decision.PENDING,
            transaction=row.transaction,
        )
        self.refresh_outcome_counts(upload)
        if self._balance_verification_service is not None:
            self._balance_verification_service.verify_completed(upload)
        return row

    def _create_transaction(self, row: BankStatementRow) -> Transaction:
        transaction_type = row.transaction_type
        amount = row.amount
        transaction_date = row.transaction_date
        if (
            transaction_type is None
            or amount is None
            or transaction_date is None
        ):
            raise InvalidReconciliationDecisionError('expired_row')
        category, _ = Category.objects.get_or_create(
            user=row.upload.user,
            name=row.suggested_category,
            type=transaction_type,
        )
        account = Account.objects.select_for_update().get(
            pk=row.upload.account_id,
        )
        if account.is_archived or account.is_deposit:
            raise InvalidReconciliationDecisionError('account')
        if (
            transaction_type == TransactionType.INCOME
            and account.type_account in constants.CREDIT_ACCOUNT_TYPES
        ):
            raise InvalidReconciliationDecisionError(
                constants.CREDIT_CARD_INCOME_BAN,
            )
        self._reject_repeated_fingerprint(row, account)
        created = Transaction.objects.create(
            user=row.upload.user,
            account=row.upload.account,
            category=category,
            type=transaction_type,
            amount=amount,
            date=transaction_date,
            description=row.description,
            source_ref=row.source_ref,
            source_file_hash=(
                row.upload.file_hash or None
                if not row.source_ref or row.source_ref_strength != 'strong'
                else None
            ),
            source_row_position=(
                row.source_row_position
                if not row.source_ref or row.source_ref_strength != 'strong'
                else None
            ),
            source_format_version=row.source_format_version,
            source_fingerprint=row.source_fingerprint,
            source_fingerprint_key_version=(row.source_fingerprint_key_version),
            source_fingerprint_format_version=(
                row.source_fingerprint_format_version
            ),
        )
        delta = amount
        if transaction_type == 'expense':
            delta = -delta
        # The bank has already posted the transaction.
        self._balance_service.apply_account_deltas(
            {account.pk: delta},
            check_funds=False,
        )
        return created

    @staticmethod
    def _reject_repeated_fingerprint(
        row: BankStatementRow,
        account: Account,
    ) -> None:
        """Refuse a new movement for the same proven bank operation.

        Only a strong bank reference with the same direction, amount and
        bank date proves a repeat. A weak or reused reference stays a hint,
        so a second legitimate operation on the same day still posts.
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
        if row.transaction_id is not None:
            existing = existing.exclude(pk=row.transaction_id)
        if row_uses_calendar_date(row):
            existing = existing.filter(
                date__date=timezone.localtime(row.transaction_date).date(),
            )
        else:
            existing = existing.filter(date=row.transaction_date)
        if existing.exists():
            raise ReconciliationDecisionConflictError('duplicate')

    def pending_transfers_for_user(
        self,
        user: User,
    ) -> QuerySet[BankStatementRow]:
        """Return all unperformed repayments of a user's credit accounts."""
        return (
            BankStatementRow.objects.filter(
                upload__user_id=user.pk,
                upload__account__user_id=user.pk,
                upload__account__type_account__in=(
                    constants.CREDIT_ACCOUNT_TYPES
                ),
                decision=BankStatementRow.Decision.NEEDS_TRANSFER,
            )
            .select_related('upload__account', 'upload__user')
            .order_by('transaction_date', 'pk')
        )

    def mark_not_payment(self, row_id: int, user_id: int) -> BankStatementRow:
        """Close an unperformed repayment row without creating a movement."""
        with audit_operation(
            kind=AuditOperationKind.STATEMENT_IMPORT_RESOLUTION,
        ):
            return self._mark_not_payment(row_id, user_id)

    @transaction.atomic
    def _mark_not_payment(
        self,
        row_id: int,
        user_id: int,
    ) -> BankStatementRow:
        # Upload before row: cleanup takes the upload first, so the reverse
        # order would deadlock with it.
        upload = self._lock_upload(row_id, user_id)
        row = (
            BankStatementRow.objects.select_for_update(of=('self',))
            .select_related('upload')
            .get(
                pk=row_id,
                upload=upload,
            )
        )
        row.upload = upload
        if row.decision == BankStatementRow.Decision.NOT_A_PAYMENT:
            return row
        ensure_upload_available(row_id, row.upload)
        if row.decision != BankStatementRow.Decision.NEEDS_TRANSFER:
            raise ReconciliationDecisionConflictError(row.decision)
        row.decision = BankStatementRow.Decision.NOT_A_PAYMENT
        row.decided_at = timezone.now()
        row.save(update_fields=['decision', 'decided_at'])
        BankStatementDecisionAudit.objects.create(
            row=row,
            actor_id=user_id,
            decision=row.decision,
            previous_decision=BankStatementRow.Decision.NEEDS_TRANSFER,
        )
        self.refresh_outcome_counts(row.upload)
        if self._balance_verification_service is not None:
            self._balance_verification_service.verify_completed(row.upload)
        return row

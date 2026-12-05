"""Statement rows closed by a movement, and credit-card repayment rows."""

from collections.abc import Sequence
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money.finance_account.models import (
    Account,
    TransferMoneyLog,
)
from hasta_la_vista_money.system.models import AuditOperationKind
from hasta_la_vista_money.system.services.audit_context import (
    audit_operation,
    current_operation_id,
)
from hasta_la_vista_money.transactions.models import Transaction
from hasta_la_vista_money.users.models import (
    BankStatementDecisionAudit,
    BankStatementRow,
    BankStatementUpload,
)
from hasta_la_vista_money.users.protocols.services import (
    BankStatementReconciliationServiceProtocol,
    StatementBalanceVerificationServiceProtocol,
)
from hasta_la_vista_money.users.repositories.statement_row_repository import (
    LockedStatementRow,
    StatementRowRepository,
)
from hasta_la_vista_money.users.services.bank_statement_reconciliation import (
    ReconciliationDecisionConflictError,
    StaleStatementCandidateError,
    ensure_upload_available,
)
from hasta_la_vista_money.users.services.bank_statement_retention import (
    CREATED_DECISIONS,
    scrub_movement_audit_copy,
)


def _released_decision(
    row: LockedStatementRow,
    repayment_ids: set[int],
) -> str:
    """Choose the decision a released row returns to."""
    if row.retention_cleaned_at is not None:
        return BankStatementRow.Decision.EXPIRED
    if row.pk in repayment_ids:
        return BankStatementRow.Decision.NEEDS_TRANSFER
    if row.markup_origin:
        return BankStatementRow.Decision.AWAITING_MARKUP
    return BankStatementRow.Decision.PENDING


class StatementRowLinkService:
    """Keep statement rows consistent with the movements that close them."""

    def __init__(
        self,
        statement_row_repository: StatementRowRepository,
        reconciliation_service: BankStatementReconciliationServiceProtocol,
        balance_verification_service: (
            StatementBalanceVerificationServiceProtocol
        ),
    ) -> None:
        self.statement_row_repository = statement_row_repository
        self.reconciliation_service = reconciliation_service
        self._balance_verification_service = balance_verification_service

    def has_linked_row(self, movement: Transaction | TransferMoneyLog) -> bool:
        """Return whether a statement row is closed by this movement."""
        return self.statement_row_repository.has_linked_row(movement)

    def release_linked_rows(
        self,
        movement: Transaction | TransferMoneyLog,
    ) -> bool:
        """Release rows closed by the movement and recount their uploads.

        A cleaned upload kept no bank payload, so its rows become
        ``EXPIRED`` instead of an unresolvable pending decision and the
        upload stays completed with unresolved rows. A credit-account
        repayment goes back to waiting for a transfer, every other row
        goes back to the pending decision. Rows that are exact repeat
        observations of a released row are released too, so a closed row
        never outlives its movement.

        Returns whether the movement was created from a cleaned upload;
        only such a movement proves its deletion audit copy is a bank copy.
        A movement merely linked as ``LINKED`` keeps its own audit.
        """
        locked = self.statement_row_repository.lock_released_rows(movement)
        if not locked.linked:
            return False
        self.statement_row_repository.invalidate_upload_checks(
            [upload.pk for upload in locked.uploads],
            BankStatementUpload.BalanceReason.ACCOUNTING_REOPENED,
        )
        scrub_audit = any(
            row.retention_cleaned_at is not None
            and row.decision in CREATED_DECISIONS
            for row in locked.linked
        )
        released = [
            (
                row.pk,
                row.decision,
                _released_decision(row, locked.repayment_ids),
            )
            for row in locked.linked
        ]
        released += [
            (
                row.pk,
                row.decision,
                _released_decision(row, set()),
            )
            for row in locked.repeats
        ]
        self._apply_release(released, locked.uploads)
        self.statement_row_repository.record_release_decisions(
            movement,
            released,
            release_operation_id=current_operation_id(),
        )
        return scrub_audit

    def release_receipt_rows(self, receipt_id: int, user_id: int) -> None:
        """Reopen the rows whose receipt is deleted, without any money."""
        uploads, rows = self.statement_row_repository.lock_receipt_rows(
            receipt_id,
        )
        if not rows:
            return
        self.statement_row_repository.invalidate_upload_checks(
            [upload.pk for upload in uploads],
            BankStatementUpload.BalanceReason.ACCOUNTING_REOPENED,
        )
        released = [
            (row.pk, row.decision, _released_decision(row, set()))
            for row in rows
        ]
        self._apply_release(released, uploads)
        BankStatementDecisionAudit.objects.bulk_create(
            [
                BankStatementDecisionAudit(
                    row_id=pk,
                    actor_id=user_id,
                    previous_decision=previous,
                    decision=decision,
                )
                for pk, previous, decision in released
            ],
        )

    def _apply_release(
        self,
        released: list[tuple[int, str, str]],
        uploads: list[BankStatementUpload],
    ) -> None:
        """Give the released rows the queue they came from and recount."""
        expired_ids = [
            pk
            for pk, _, decision in released
            if decision == BankStatementRow.Decision.EXPIRED
        ]
        markup_ids = [
            pk
            for pk, _, decision in released
            if decision == BankStatementRow.Decision.AWAITING_MARKUP
        ]
        needs_transfer_ids = [
            pk
            for pk, _, decision in released
            if decision == BankStatementRow.Decision.NEEDS_TRANSFER
        ]
        pending_ids = [
            pk
            for pk, _, decision in released
            if decision == BankStatementRow.Decision.PENDING
        ]
        if expired_ids:
            self.statement_row_repository.expire_rows(
                expired_ids,
                timezone.now(),
            )
            cleaned_upload_ids = {
                upload.pk
                for upload in uploads
                if upload.retention_cleaned_at is not None
            }
            self.statement_row_repository.update_upload_status(
                cleaned_upload_ids,
                BankStatementUpload.Status.COMPLETED_WITH_UNRESOLVED,
            )
        if markup_ids:
            self.statement_row_repository.reopen_rows(
                markup_ids,
                BankStatementRow.Decision.AWAITING_MARKUP,
                clear_canonical=True,
            )
        if needs_transfer_ids:
            self.statement_row_repository.reopen_rows(
                needs_transfer_ids,
                BankStatementRow.Decision.NEEDS_TRANSFER,
                clear_canonical=False,
            )
        if pending_ids:
            self.statement_row_repository.reopen_rows(
                pending_ids,
                BankStatementRow.Decision.PENDING,
                clear_canonical=True,
            )
        for upload in uploads:
            self.reconciliation_service.refresh_outcome_counts(upload)

    def scrub_deleted_movement_audit(
        self,
        *,
        user_id: int,
        model_name: str,
        object_id: int,
    ) -> None:
        """Scrub bank values from the deletion copy of a cleaned movement."""
        scrub_movement_audit_copy(
            user_id=user_id,
            model_name=model_name,
            object_id=object_id,
        )

    def invalidate_linked_checks(
        self,
        movement: Transaction | TransferMoneyLog,
    ) -> None:
        """Invalidate statement checks affected by a date change."""
        self.statement_row_repository.invalidate_linked_checks(movement)

    def lock_repayment_row(
        self,
        row_id: int,
        *,
        to_account: Account,
        amount: Decimal,
    ) -> BankStatementRow:
        """Lock the open repayment row that a transfer is about to close."""
        row = self.statement_row_repository.lock_account_row(
            row_id,
            to_account,
        )
        if row is None:
            raise ValidationError(
                _('Строка выписки не относится к счёту получателя.'),
            )
        ensure_upload_available(row_id, row.upload)
        if row.decision != BankStatementRow.Decision.NEEDS_TRANSFER:
            raise ValidationError(_('Строка выписки уже закрыта.'))
        if row.amount != amount:
            raise ValidationError(
                _('Сумма перевода должна совпадать с суммой строки выписки.'),
            )
        return row

    def close_repayment_row(
        self,
        row: BankStatementRow,
        transfer: TransferMoneyLog,
    ) -> None:
        """Close a locked repayment row by the transfer that paid it."""
        previous_decision = row.decision
        self.statement_row_repository.close_row(row, transfer)
        self.statement_row_repository.record_decision(
            row,
            transfer.user_id,
            previous_decision=previous_decision,
        )
        self.reconciliation_service.refresh_outcome_counts(row.upload)
        self._balance_verification_service.verify_completed(row.upload)

    def repayment_candidates(
        self,
        rows: Sequence[BankStatementRow],
    ) -> dict[int, list[TransferMoneyLog]]:
        """Recorded transfers that may have paid each repayment row."""
        return self.statement_row_repository.repayment_candidates(rows)

    def link_repayment(
        self,
        row_id: int,
        transfer_id: int,
        user_id: int,
    ) -> BankStatementRow:
        """Close a repayment row by a transfer the owner picked.

        Raises ``BankStatementRow.DoesNotExist`` for a foreign row.
        """
        with (
            audit_operation(
                kind=AuditOperationKind.STATEMENT_IMPORT_RESOLUTION,
            ),
            transaction.atomic(),
        ):
            # The transfer is locked before the statement: deleting a
            # transfer takes it first and only then the statement rows and
            # uploads, so the opposite order would deadlock with it.
            transfer = self.statement_row_repository.lock_owned_transfer(
                transfer_id,
                user_id,
            )
            if transfer is None:
                raise StaleStatementCandidateError(transfer_id)
            row = self.statement_row_repository.lock_owned_row(
                row_id,
                user_id,
            )
            ensure_upload_available(row_id, row.upload)
            if row.decision != BankStatementRow.Decision.NEEDS_TRANSFER:
                raise ReconciliationDecisionConflictError(row.decision)
            # The lock keeps two rows of one account from taking one transfer.
            if transfer not in self.repayment_candidates([row])[row.pk]:
                raise StaleStatementCandidateError(transfer_id)
            self.close_repayment_row(row, transfer)
            return row

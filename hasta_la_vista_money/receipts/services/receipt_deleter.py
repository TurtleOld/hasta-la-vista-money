from django.db import transaction

from core.protocols.services import AccountServiceProtocol
from hasta_la_vista_money.receipts.models import Receipt
from hasta_la_vista_money.receipts.services.receipt_creator import (
    receipt_balance_delta,
)
from hasta_la_vista_money.system.models import AuditOperationKind
from hasta_la_vista_money.system.services.audit_context import audit_operation
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.protocols.services import (
    StatementRowLinkServiceProtocol,
)


class ReceiptDeleterService:
    """Service for deleting receipts and refunding account balance."""

    def __init__(
        self,
        account_service: AccountServiceProtocol,
        statement_row_links: StatementRowLinkServiceProtocol,
    ) -> None:
        self.account_service = account_service
        self.statement_row_links = statement_row_links

    @audit_operation(kind=AuditOperationKind.RECEIPT_DELETE)
    @transaction.atomic
    def delete_receipt(self, *, user: User, receipt: Receipt) -> None:
        """Delete receipt and reverse its balance effect."""
        receipt = Receipt.objects.select_for_update().get(pk=receipt.pk)
        if receipt.user_id != user.pk:
            raise Receipt.DoesNotExist
        self.statement_row_links.release_receipt_rows(
            receipt.pk,
            receipt.user_id,
        )
        self.account_service.apply_account_deltas(
            {
                receipt.account_id: -receipt_balance_delta(
                    receipt.operation_type,
                    receipt.total_sum,
                ),
            },
        )
        receipt.product.all().delete()
        receipt.delete()

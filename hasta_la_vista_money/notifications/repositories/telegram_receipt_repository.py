from django.db.models import Count

from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.receipts.models import (
    Receipt,
    ReceiptProcessingLog,
)
from hasta_la_vista_money.users.models import User


class TelegramReceiptRepository:
    def get_receipt_for_user(
        self,
        user: User,
        receipt_id: int,
    ) -> Receipt | None:
        return (
            Receipt.objects.select_related('account', 'seller')
            .annotate(product_count=Count('product'))
            .filter(user=user, pk=receipt_id)
            .first()
        )

    def get_processing_log_with_details(
        self,
        log_id: int,
    ) -> ReceiptProcessingLog | None:
        return (
            ReceiptProcessingLog.objects.select_related(
                'user',
                'account',
                'receipt',
                'receipt__seller',
                'receipt__account',
            )
            .filter(pk=log_id)
            .first()
        )

    def get_receipt_product_count(self, receipt_id: int) -> int:
        return (
            Receipt.objects.filter(pk=receipt_id)
            .annotate(product_count=Count('product'))
            .values_list('product_count', flat=True)
            .first()
            or 0
        )

    def find_existing_receipt_by_fiscal_key(
        self,
        user: User,
        fiscal_key: str,
    ) -> Receipt | None:
        if not fiscal_key:
            return None
        return (
            Receipt.objects.select_related('account', 'seller')
            .filter(user=user, fiscal_key=fiscal_key)
            .first()
        )

    def get_regular_accounts(self, user: User) -> list[Account]:
        return list(
            Account.objects.by_user(user)
            .available_for_regular_operations()
            .order_by('name_account', 'pk'),
        )

    def get_account_for_user(
        self,
        user: User,
        account_id: int,
    ) -> Account | None:
        return (
            Account.objects.by_user(user)
            .available_for_regular_operations()
            .filter(pk=account_id)
            .first()
        )

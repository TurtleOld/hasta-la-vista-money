from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING

from django.db.models import Q, QuerySet

from hasta_la_vista_money.receipts.models import (
    Receipt,
    ReceiptProcessingLog,
    ReceiptProcessingStatus,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


class ReceiptErrorsRuleRepository:
    def recent_failed_logs(
        self,
        users: Iterable['User'],
        *,
        since: datetime,
        until: datetime,
    ) -> QuerySet[ReceiptProcessingLog]:
        return (
            ReceiptProcessingLog.objects.filter(
                user__in=list(users),
                status=ReceiptProcessingStatus.FAILED,
            )
            .filter(
                Q(failed_at__gte=since, failed_at__lte=until)
                | Q(
                    failed_at__isnull=True,
                    created_at__gte=since,
                    created_at__lte=until,
                ),
            )
            .select_related('account', 'user')
            .order_by('created_at', 'pk')
        )

    def receipt_fiscal_keys(
        self,
        users: Iterable['User'],
        fiscal_keys: Iterable[str],
    ) -> set[tuple[int, str]]:
        keys = list(fiscal_keys)
        if not keys:
            return set()
        return {
            (user_id, fiscal_key)
            for user_id, fiscal_key in (
                Receipt.objects.filter(
                    user__in=list(users),
                    fiscal_key__in=keys,
                ).values_list('user_id', 'fiscal_key')
            )
            if fiscal_key is not None
        }

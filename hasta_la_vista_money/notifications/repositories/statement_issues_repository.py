from collections.abc import Iterable
from typing import TYPE_CHECKING

from django.db.models import Count, QuerySet

from hasta_la_vista_money import constants
from hasta_la_vista_money.users.models import (
    BankStatementRow,
    BankStatementUpload,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


class StatementIssueRuleRepository:
    def uploads(
        self,
        users: Iterable['User'],
    ) -> QuerySet[BankStatementUpload]:
        return (
            BankStatementUpload.objects.filter(
                user__in=list(users),
                retention_cleaned_at__isnull=True,
            )
            .select_related('account', 'user')
            .order_by('pk')
        )

    def row_counts(
        self,
        upload_ids: Iterable[int],
    ) -> dict[int, dict[str, int]]:
        ids = list(upload_ids)
        if not ids:
            return {}
        rows = (
            BankStatementRow.objects.filter(upload_id__in=ids)
            .values('upload_id', 'decision')
            .annotate(count=Count('pk'))
        )
        counts: dict[int, dict[str, int]] = {
            upload_id: {
                'awaiting_markup': 0,
                'pending': 0,
                'needs_transfer': 0,
            }
            for upload_id in ids
        }
        for row in rows:
            upload_counts = counts[row['upload_id']]
            if row['decision'] == BankStatementRow.Decision.AWAITING_MARKUP:
                upload_counts['awaiting_markup'] = int(row['count'])
            elif row['decision'] == BankStatementRow.Decision.PENDING:
                upload_counts['pending'] = int(row['count'])
            elif row['decision'] == BankStatementRow.Decision.NEEDS_TRANSFER:
                upload_counts['needs_transfer'] = int(row['count'])
        return counts

    def pending_repayment_rows(
        self,
        users: Iterable['User'],
    ) -> QuerySet[BankStatementRow]:
        return (
            BankStatementRow.objects.filter(
                upload__user__in=list(users),
                upload__retention_cleaned_at__isnull=True,
                upload__account__type_account__in=(
                    constants.CREDIT_ACCOUNT_TYPES
                ),
                decision=BankStatementRow.Decision.NEEDS_TRANSFER,
            )
            .select_related('upload', 'upload__account', 'upload__user')
            .order_by('pk')
        )

from collections.abc import Iterable, Mapping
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
    User,
)
from hasta_la_vista_money.users.protocols.services import (
    MerchantCategorizationServiceProtocol,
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
from hasta_la_vista_money.users.services.merchant_categorization import (
    MerchantCandidate,
    MerchantMemoryPolicy,
    MerchantRowQuery,
    MerchantSuggestion,
    MerchantSuggestionSource,
)
from hasta_la_vista_money.users.services.merchant_key import merchant_key

AUTO_LINK: Final = 'auto'
REFUND_CATEGORY_NAME: Final = 'Возвраты'
ABSENT_CATEGORY_LABEL: Final = 'без категории'
_NO_MERCHANT_KINDS: Final = constants.BANK_STATEMENT_ROW_KINDS_WITHOUT_MERCHANT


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
class MarkupSuggestion:
    """What the markup screen says about the category of one row.

    ``can_bulk_post`` marks the one source the mass button may post: a
    proven rule of this exact merchant. ``policy`` is the memory the page
    offers by default, empty when the row has no merchant to remember.
    """

    source: str
    category_id: int | None = None
    reason: str = ''
    candidates: tuple[MerchantCandidate, ...] = ()
    policy: str = ''
    can_bulk_post: bool = False


_UNSURE_POLICY_SOURCES: Final = frozenset(
    {
        MerchantSuggestionSource.UNIVERSAL_MERCHANT,
        MerchantSuggestionSource.ALWAYS_ASK,
    },
)


def _markup_suggestion(
    suggestion: MerchantSuggestion,
    has_merchant: bool,
) -> MarkupSuggestion:
    """Describe one suggestion the way the markup screen shows it."""
    return MarkupSuggestion(
        source=suggestion.source,
        category_id=suggestion.category_id,
        can_bulk_post=suggestion.can_bulk_post,
        candidates=suggestion.candidates,
        policy=_default_policy(suggestion) if has_merchant else '',
        reason=_suggestion_reason(suggestion),
    )


def _default_policy(suggestion: MerchantSuggestion) -> str:
    """Return the memory the page offers before the owner chooses."""
    if suggestion.is_universal or suggestion.source in _UNSURE_POLICY_SOURCES:
        return MerchantMemoryPolicy.ONCE
    return MerchantMemoryPolicy.REMEMBER


def _suggestion_reason(suggestion: MerchantSuggestion) -> str:
    """Explain in one line why the page offers this category."""
    if suggestion.source == MerchantSuggestionSource.EXACT_RULE:
        return _('Запомнено для %(merchant)s') % {
            'merchant': suggestion.matched_key,
        }
    if suggestion.source == MerchantSuggestionSource.SIMILAR_MERCHANT:
        if suggestion.is_ambiguous:
            return _('Несколько похожих вариантов — выберите вручную')
        return _('Похоже на %(merchant)s — проверьте категорию') % {
            'merchant': suggestion.matched_key,
        }
    if suggestion.source in _UNSURE_POLICY_SOURCES:
        return _suggestion_choice_reason(suggestion)
    if suggestion.source == MerchantSuggestionSource.BANK_HINT:
        return _('По подсказке банка')
    return ''


def _suggestion_choice_reason(suggestion: MerchantSuggestion) -> str:
    """Explain why the page asks for the category of this row."""
    if suggestion.source == MerchantSuggestionSource.ALWAYS_ASK:
        return _(
            'Вы просили всегда спрашивать категорию для %(merchant)s',
        ) % {'merchant': suggestion.matched_key}
    return _('Универсальный магазин — выберите категорию вручную')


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


def _bank_hint(suggested_category: str) -> str:
    """Return the bank label of a row, or an empty hint when it has none.

    Rows imported before the label was dropped name the missing category
    themselves, so the stored label is never matched against the user's
    categories.
    """
    hint = suggested_category.strip()
    if hint.casefold() == ABSENT_CATEGORY_LABEL:
        return ''
    return hint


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
        merchant_categorization_service: (
            MerchantCategorizationServiceProtocol
        ),
        planned_link_service: PlannedOperationActionServiceProtocol,
    ) -> None:
        self._balance_service = balance_service
        self._account_repository = account_repository
        self._transfer_log_repository = transfer_log_repository
        self._statement_row_repository = statement_row_repository
        self._balance_verification_service = balance_verification_service
        self._merchant_categorization = merchant_categorization_service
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
        own_transfers = set(
            BankStatementRow.objects.filter(
                transfer__isnull=False,
                upload_id=upload.pk,
            ).values_list('transfer_id', flat=True),
        )
        own_receipts = set(
            BankStatementRow.objects.filter(
                receipt__isnull=False,
                upload_id=upload.pk,
            ).values_list('receipt_id', flat=True),
        )
        other_transfers = taken_transfers - own_transfers
        other_receipts = taken_receipts - own_receipts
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
        transfers = list(
            TransferMoneyLog.objects.filter(
                Q(from_account_id=account_id) | Q(to_account_id=account_id),
                user_id=upload.user_id,
                exchange_date__date__range=(start, end),
            )
            .exclude(pk__in=own_transfers)
            .select_related('from_account', 'to_account')
            .order_by('exchange_date', 'pk'),
        )
        transfers.sort(key=lambda transfer: transfer.pk in other_transfers)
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
                    claimed=transfer.pk in other_transfers,
                ),
            )
            for transfer in transfers
        )
        receipts = list(
            Receipt.objects.filter(
                account_id=account_id,
                user_id=upload.user_id,
                operation_type__in=[value for value, _label in OPERATION_TYPES],
                receipt_date__date__range=(start, end),
            )
            .exclude(pk__in=own_receipts)
            .select_related('seller')
            .order_by('receipt_date', 'pk'),
        )
        receipts.sort(key=lambda receipt: receipt.pk in other_receipts)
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
                    claimed=receipt.pk in other_receipts,
                ),
            )
            for receipt in receipts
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
        duplicates: Mapping[int, ProbableDuplicate] | None = None,
        for_update: bool = False,
    ) -> dict[int, int]:
        """Map pending row ids to the category proven for their exact key.

        Only a confirmed rule of this very merchant reaches the mass
        button: a similar merchant, a bank label, a universal marketplace
        and a merchant that asks for a choice stay a hint of the page, and
        a row whose movement is probably recorded never counts here.

        Args:
            upload: Statement the rows belong to.
            duplicates: Recorded movements already matched to rows.
            for_update: Lock the rules that prove the categories, so the
                caller posts them while no one else can change them.
        """
        recorded = (
            self.probable_duplicates(upload)
            if duplicates is None
            else duplicates
        )
        queries = self._lookup_queries(self.pending_rows(upload))
        if not queries:
            return {}
        found = self._merchant_categorization.exact_suggestions(
            user_id=upload.user_id,
            rows=queries,
            for_update=for_update,
        )
        known: dict[int, int] = {}
        for query in queries:
            suggestion = found.get(query.row_id)
            if (
                suggestion is None
                or not suggestion.can_bulk_post
                or suggestion.category_id is None
                or query.row_id in recorded
            ):
                continue
            known[query.row_id] = suggestion.category_id
        return known

    def suggestions(
        self,
        upload: BankStatementUpload,
        rows: Iterable[BankStatementRow] | None = None,
    ) -> dict[int, MarkupSuggestion]:
        """Return what the markup screen offers the given pending rows.

        A row offers a category through its merchant: the proven rule of
        that merchant, a similar merchant with the rules it could mean, or
        the bank label naming a category of the user. A row of a person
        transfer has no merchant and never reaches this memory.

        Args:
            upload: Statement the rows belong to.
            rows: Rows to describe; every pending row of the upload by
                default. The page passes its own page of rows, so one big
                statement never asks the similarity search for all of it.
        """
        queries = self._lookup_queries(
            self.pending_rows(upload) if rows is None else rows,
        )
        if not queries:
            return {}
        found = self._merchant_categorization.suggest(
            user_id=upload.user_id,
            rows=queries,
        )
        described: dict[int, MarkupSuggestion] = {}
        for query in queries:
            suggestion = found.get(query.row_id)
            if suggestion is None:
                continue
            if (
                suggestion.source == MerchantSuggestionSource.NONE
                and not query.merchant_key
            ):
                continue
            described[query.row_id] = _markup_suggestion(
                suggestion,
                bool(query.merchant_key),
            )
        return described

    @staticmethod
    def _lookup_queries(
        rows: Iterable[BankStatementRow],
    ) -> list[MerchantRowQuery]:
        """Return the merchant memory lookup of every row that can have one."""
        queries: list[MerchantRowQuery] = []
        for row in rows:
            if row.kind in _NO_MERCHANT_KINDS:
                continue
            key = merchant_key(row.merchant_key)
            hint = _bank_hint(row.suggested_category)
            if not key and not hint:
                continue
            queries.append(
                MerchantRowQuery(
                    row_id=row.pk,
                    merchant_key=key,
                    transaction_type=row.transaction_type or '',
                    bank_hint=hint,
                ),
            )
        return queries

    def _memory_policies(
        self,
        upload: BankStatementUpload,
        row_ids: Iterable[int],
        chosen: Mapping[int, str] | None,
    ) -> dict[int, str]:
        """Resolve what posting each row does with its merchant memory.

        A valid choice of the page wins. A row it sent no choice for — and
        a value the page cannot have offered — keeps the default of the
        merchant: a universal marketplace and a merchant that asks for a
        choice are posted once, every other merchant is remembered.
        """
        ids = list(row_ids)
        chosen = chosen or {}
        policies = {
            row_id: chosen[row_id]
            for row_id in ids
            if chosen.get(row_id) in MerchantMemoryPolicy.VALUES
        }
        pending = [row_id for row_id in ids if row_id not in policies]
        if not pending:
            return policies
        queries = self._lookup_queries(
            BankStatementRow.objects.filter(pk__in=pending, upload=upload),
        )
        defaults = self._merchant_categorization.exact_suggestions(
            user_id=upload.user_id,
            rows=queries,
        )
        for query in queries:
            suggestion = defaults.get(query.row_id)
            if suggestion is None or not query.merchant_key:
                continue
            policies[query.row_id] = _default_policy(suggestion)
        return policies

    @transaction.atomic
    def post_many(
        self,
        row_ids: list[int],
        user_id: int,
        category_id: int | None,
        planned_links: Mapping[int, int] | None = None,
        policies: Mapping[int, str] | None = None,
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
        uploads = {row.upload_id: row.upload for row in rows}
        memory: dict[int, str] = {}
        for upload_id, upload in uploads.items():
            memory.update(
                self._memory_policies(
                    upload,
                    [row.pk for row in rows if row.upload_id == upload_id],
                    policies,
                ),
            )
        with audit_operation(kind=AuditOperationKind.STATEMENT_MARKUP):
            posted = [
                self._decide(
                    row_id,
                    user_id,
                    category_id,
                    skip=False,
                    finalize=False,
                    planned_id=(planned_links or {}).get(row_id),
                    policy=memory.get(row_id),
                )
                for row_id in row_ids
            ]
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
        """Post rows with a proven category rule as one operation.

        The rules are read again while the upload and the account are
        locked, so a merchant that started asking for a choice in the
        meantime keeps its memory: the posting itself never rewrites it.
        The account is locked before the rules, the same order a manual
        decision takes them in, so two of them running at once wait for
        each other instead of deadlocking.

        Returns the posted and the skipped (conflicting) row counts.
        """
        posted = 0
        remembered: dict[int, int] = {}
        with (
            audit_operation(kind=AuditOperationKind.STATEMENT_MARKUP),
            transaction.atomic(),
        ):
            upload = BankStatementUpload.objects.select_for_update(
                of=('self',),
            ).get(pk=upload_id, user_id=user_id)
            self._account_repository.get_by_ids_for_update(
                {upload.account_id},
            )
            duplicates = self.probable_duplicates(upload)
            remembered = self.remembered_categories(
                upload,
                duplicates,
                for_update=True,
            )
            try:
                for row_id, category_id in remembered.items():
                    if row_id in (deferred_ids or set()):
                        continue
                    try:
                        self._decide(
                            row_id,
                            user_id,
                            category_id,
                            skip=False,
                            finalize=False,
                            planned_id=(planned_links or {}).get(row_id),
                            policy=MerchantMemoryPolicy.ONCE,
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
        policies: Mapping[int, str] | None = None,
    ) -> tuple[int, int]:
        """Apply per-row decisions of the markup page as one operation.

        A decision is ``('post', category_id)``, ``('transfer', account_id)``,
        ``('skip', exclusion_code)`` or ``('linked', None)``. A row that the
        owner also asked to link posts and closes its planned date together.
        ``policies`` names what posting a row does with the memory of its
        merchant; a row without a readable policy keeps the default of that
        merchant. Returns the decided and the failed row counts.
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
            memory = self._memory_policies(
                upload,
                [
                    row_id
                    for row_id, (decision, _) in live.items()
                    if decision == 'post'
                ],
                policies,
            )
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
                            policy=memory.get(row_id),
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
        policy: str | None = None,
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
            self._remember(row, upload.user, row.transaction, policy)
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
            if not link.claimed and link.kind == RecordedMovement.RECEIPT:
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

    def _remember(
        self,
        row: BankStatementRow,
        user: User,
        movement: Transaction,
        policy: str | None = None,
    ) -> None:
        """Store the memory the owner chose for a merchant just posted."""
        # A transfer to a person has no merchant key: nothing to remember.
        if not row.merchant_key or row.kind in _NO_MERCHANT_KINDS:
            return
        key = merchant_key(row.merchant_key)
        if not key:
            return
        self._merchant_categorization.apply_policy(
            user_id=user.pk,
            merchant_key=key,
            transaction_type=movement.type,
            category_id=movement.category_id,
            policy=(
                MerchantMemoryPolicy.REMEMBER if policy is None else policy
            ),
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

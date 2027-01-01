"""Protocol interfaces for user statistics services."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Collection,
        Iterable,
        Mapping,
        Sequence,
    )
    from datetime import date, datetime
    from decimal import Decimal
    from uuid import UUID

    from django.core.files.uploadedfile import UploadedFile
    from django.db.models import QuerySet
    from django.http import HttpRequest

    from config.containers import ApplicationContainer
    from hasta_la_vista_money.finance_account.models import (
        Account,
        StatementPeriodCoverage,
        TransferMoneyLog,
    )
    from hasta_la_vista_money.notifications.models import Notification
    from hasta_la_vista_money.transactions.models import Category, Transaction
    from hasta_la_vista_money.users.models import (
        BankStatementRow,
        BankStatementUpload,
        DashboardWidget,
        MerchantCategory,
        User,
        UserSession,
    )
    from hasta_la_vista_money.users.services import (
        bank_statement_reconciliation,
    )
    from hasta_la_vista_money.users.services.accounting_control import (
        AccountingControlSummary,
    )
    from hasta_la_vista_money.users.services.bank_statement_import import (
        StatementImportResult,
    )
    from hasta_la_vista_money.users.services.merchant_categorization import (
        MerchantRowQuery,
        MerchantSuggestion,
    )
    from hasta_la_vista_money.users.services.monthly_statistics_service import (
        DashboardSummaryStatisticsDict,
        StatisticsFilters,
    )
    from hasta_la_vista_money.users.services.statement_balance_verification import (  # noqa: E501
        BalanceVerificationState,
    )
    from hasta_la_vista_money.users.services.statement_coverage import (
        CoverageSummary,
    )
    from hasta_la_vista_money.users.services.statement_markup import (
        MarkupSuggestion,
        ProbableDuplicate,
    )
    from hasta_la_vista_money.users.services.statistics import UserStatistics
    from hasta_la_vista_money.users.services.summary_statistics_service import (
        UserDetailedStatisticsDict,
    )
    from hasta_la_vista_money.users.services.user_session import (
        SessionCheckStatus,
        UserSessionsOverview,
    )


@runtime_checkable
class UserStatisticsServiceProtocol(Protocol):
    """Protocol for cached profile statistics service."""

    def get_user_statistics(
        self,
        user: User,
        currency: str,
    ) -> UserStatistics: ...

    def invalidate_cache(self, user: User, currency: str) -> None: ...


@runtime_checkable
class DashboardSummaryStatisticsServiceProtocol(Protocol):
    """Callable protocol for dashboard summary statistics."""

    def __call__(
        self,
        user: User,
        currency: str,
    ) -> DashboardSummaryStatisticsDict: ...


@runtime_checkable
class UserDetailedStatisticsServiceProtocol(Protocol):
    """Callable protocol for detailed user statistics."""

    def __call__(
        self,
        user: User,
        container: ApplicationContainer,
        *,
        stats_filter: StatisticsFilters | None = None,
        page_number: int = 1,
        income_expense_page_number: int = 1,
        transfer_page_number: int = 1,
    ) -> UserDetailedStatisticsDict: ...


@runtime_checkable
class DashboardWidgetServiceProtocol(Protocol):
    """Protocol for dashboard widget defaults and visibility."""

    def visible_widgets(self, user: User) -> QuerySet[DashboardWidget]: ...

    def ensure_default_widgets(self, user: User) -> None: ...

    def restore_default_widgets(
        self,
        user: User,
    ) -> list[DashboardWidget]: ...


@runtime_checkable
class StatementMarkupServiceProtocol(Protocol):
    """Protocol for posting RosDorBank rows after user markup."""

    def pending_rows(
        self,
        upload: BankStatementUpload,
    ) -> QuerySet[BankStatementRow]: ...

    def pending_summary(self, user_id: int) -> tuple[int, int | None]: ...

    def categories(
        self,
        user: User,
        transaction_type: str,
    ) -> list[Category]: ...

    def post_many(
        self,
        row_ids: list[int],
        user_id: int,
        category_id: int | None,
        planned_links: Mapping[int, int] | None = None,
        policies: Mapping[int, str] | None = None,
    ) -> list[BankStatementRow]: ...

    def remembered_categories(
        self,
        upload: BankStatementUpload,
        duplicates: Mapping[int, ProbableDuplicate] | None = None,
        for_update: bool = False,
    ) -> dict[int, int]: ...

    def probable_duplicates(
        self,
        upload: BankStatementUpload,
    ) -> dict[int, ProbableDuplicate]: ...

    def post_remembered(
        self,
        upload_id: int,
        user_id: int,
        deferred_ids: set[int] | None = None,
        planned_links: Mapping[int, int] | None = None,
    ) -> tuple[int, int]: ...

    def decide_many(
        self,
        upload_id: int,
        user_id: int,
        decisions: dict[int, tuple[str, int | str | None]],
        planned_links: Mapping[int, int] | None = None,
        policies: Mapping[int, str] | None = None,
    ) -> tuple[int, int]: ...

    def suggestions(
        self,
        upload: BankStatementUpload,
        rows: Iterable[BankStatementRow] | None = None,
    ) -> dict[int, MarkupSuggestion]: ...

    def close_duplicates(
        self,
        upload_id: int,
        user_id: int,
        deferred_ids: set[int] | None = None,
    ) -> int: ...

    def confirmed_exclusions(
        self,
        upload: BankStatementUpload,
    ) -> QuerySet[BankStatementRow]: ...

    def legacy_skipped_rows(
        self,
        upload: BankStatementUpload,
    ) -> QuerySet[BankStatementRow]: ...

    def undo_exclusion(
        self,
        row_id: int,
        user_id: int,
        upload_id: int | None = None,
    ) -> BankStatementRow: ...


@runtime_checkable
class BankStatementReconciliationServiceProtocol(Protocol):
    """Protocol for statement reconciliation decisions."""

    def upload_history(
        self,
        user_id: int,
    ) -> QuerySet[BankStatementUpload]: ...

    def available_uploads(
        self,
        user_id: int,
    ) -> QuerySet[BankStatementUpload]: ...

    def resolve_outcome(
        self,
        upload: BankStatementUpload,
        requested: str | None,
    ) -> str: ...

    def reconciliation_rows(
        self,
        upload: BankStatementUpload,
        outcome: str,
    ) -> QuerySet[BankStatementRow]: ...

    def decide(
        self,
        row_id: int,
        decision: str,
        user_id: int,
        candidate_id: int | None = None,
        exclusion_code: str = '',
    ) -> BankStatementRow: ...

    def bulk_decide(
        self,
        row_ids: list[int],
        decision: str,
        user_id: int,
        upload_id: int,
    ) -> list[bank_statement_reconciliation.BulkDecisionResult]: ...

    def revise_linked_to_new(
        self,
        row_id: int,
        user_id: int,
    ) -> BankStatementRow: ...

    def mark_not_payment(
        self,
        row_id: int,
        user_id: int,
    ) -> BankStatementRow: ...

    def pending_transfers_for_user(
        self,
        user: User,
    ) -> QuerySet[BankStatementRow]: ...

    def current_candidates(
        self,
        row: BankStatementRow,
    ) -> QuerySet[Transaction]: ...

    def refresh_candidates(
        self,
        rows: Sequence[BankStatementRow],
    ) -> dict[
        int,
        bank_statement_reconciliation.RowCandidates,
    ]: ...

    def manual_link_movements(
        self,
        row: BankStatementRow,
    ) -> QuerySet[Transaction]: ...

    def link_recorded_movement(
        self,
        row_id: int,
        transaction_id: int,
        user_id: int,
    ) -> BankStatementRow: ...

    def refresh_outcome_counts(self, upload: BankStatementUpload) -> None: ...


@runtime_checkable
class StatementRowLinkServiceProtocol(Protocol):
    """Statement rows closed by movements; credit-card repayment rows."""

    def has_linked_row(
        self,
        movement: Transaction | TransferMoneyLog,
    ) -> bool: ...

    def release_linked_rows(
        self,
        movement: Transaction | TransferMoneyLog,
    ) -> bool: ...

    def release_receipt_rows(self, receipt_id: int, user_id: int) -> None: ...

    def scrub_deleted_movement_audit(
        self,
        *,
        user_id: int,
        model_name: str,
        object_id: int,
    ) -> None: ...

    def lock_repayment_row(
        self,
        row_id: int,
        *,
        to_account: Account,
        amount: Decimal,
    ) -> BankStatementRow: ...

    def close_repayment_row(
        self,
        row: BankStatementRow,
        transfer: TransferMoneyLog,
    ) -> None: ...

    def repayment_candidates(
        self,
        rows: Sequence[BankStatementRow],
    ) -> dict[int, list[TransferMoneyLog]]: ...

    def link_repayment(
        self,
        row_id: int,
        transfer_id: int,
        user_id: int,
    ) -> BankStatementRow: ...

    def invalidate_linked_checks(
        self,
        movement: Transaction | TransferMoneyLog,
    ) -> None: ...


@runtime_checkable
class BankStatementRetentionServiceProtocol(Protocol):
    """Protocol for statement retention cleanup."""

    def cleanup_expired(self, now: datetime | None = None) -> int: ...


@runtime_checkable
class BankStatementImportServiceProtocol(Protocol):
    """Protocol for the unified bank statement import pipeline."""

    def start_run(self, upload: BankStatementUpload) -> str: ...

    def prepare_known_replay(
        self,
        upload: BankStatementUpload,
        pdf_file: UploadedFile,
    ) -> bool: ...

    def has_overlapping_period(self, upload: BankStatementUpload) -> bool: ...

    def import_statement(
        self,
        upload: BankStatementUpload,
    ) -> StatementImportResult: ...


@runtime_checkable
class StatementCoverageServiceProtocol(Protocol):
    """Protocol for independent statement period coverage."""

    def record_statement_period(
        self,
        upload: BankStatementUpload,
        period_start: date | None,
        period_end: date | None,
        *,
        run_id: str | None = None,
    ) -> StatementPeriodCoverage | None: ...

    def confirm_manual(
        self,
        user: User,
        account: Account,
        period_start: date,
        period_end: date,
    ) -> StatementPeriodCoverage: ...

    def revoke_manual(
        self,
        user: User,
        account: Account,
        coverage_id: int,
        reason: str,
    ) -> None: ...

    def summary(
        self,
        account: Account,
        period_start: date,
        period_end: date,
    ) -> CoverageSummary: ...


@runtime_checkable
class StatementBalanceVerificationServiceProtocol(Protocol):
    """Protocol for statement balance checks and explanations."""

    def verify(
        self,
        upload: BankStatementUpload,
        *,
        strict: bool = False,
    ) -> BankStatementUpload: ...

    def verify_completed(self, upload: BankStatementUpload) -> None: ...

    def inspect_actuality(
        self,
        upload: BankStatementUpload,
    ) -> BankStatementUpload: ...

    def refresh_actuality(
        self,
        upload: BankStatementUpload,
    ) -> BankStatementUpload: ...

    def explain(
        self,
        upload: BankStatementUpload,
        user: User,
        code: str,
    ) -> BankStatementUpload: ...

    def describe(
        self,
        upload: BankStatementUpload,
    ) -> BalanceVerificationState: ...


@runtime_checkable
class AccountingControlServiceProtocol(Protocol):
    """Protocol for the accounting control summary."""

    def build(
        self,
        account: Account,
        period_start: date,
        period_end: date,
    ) -> AccountingControlSummary: ...


@runtime_checkable
class MerchantCategorizationServiceProtocol(Protocol):
    """Protocol for merchant category memory and statement suggestions."""

    def suggest(
        self,
        *,
        user_id: int,
        rows: Sequence[MerchantRowQuery],
    ) -> dict[int, MerchantSuggestion]: ...

    def remember_category(
        self,
        *,
        user_id: int,
        merchant_key: str,
        transaction_type: str,
        category_id: int,
    ) -> MerchantCategory: ...

    def apply_policy(
        self,
        *,
        user_id: int,
        merchant_key: str,
        transaction_type: str,
        category_id: int | None,
        policy: str,
    ) -> MerchantCategory | None: ...

    def exact_suggestions(
        self,
        *,
        user_id: int,
        rows: Sequence[MerchantRowQuery],
        for_update: bool = False,
    ) -> dict[int, MerchantSuggestion]: ...

    def ask_always(
        self,
        *,
        user_id: int,
        merchant_key: str,
        transaction_type: str,
    ) -> MerchantCategory: ...

    def skip(
        self,
        *,
        user_id: int,
        merchant_key: str,
        transaction_type: str,
    ) -> MerchantCategory | None: ...

    def forget_rule(
        self,
        *,
        user_id: int,
        merchant_key: str,
        transaction_type: str,
    ) -> bool: ...

    def list_rules(
        self,
        *,
        user_id: int,
        search: str = '',
        transaction_type: str = '',
    ) -> QuerySet[MerchantCategory]: ...

    def category_options(
        self,
        *,
        user_id: int,
        transaction_types: Collection[str],
    ) -> dict[str, list[tuple[int, str]]]: ...

    def update_rule(
        self,
        *,
        user_id: int,
        rule_id: int,
        category_id: int | None = None,
        mode: str | None = None,
    ) -> MerchantCategory: ...

    def delete_rule(self, *, user_id: int, rule_id: int) -> None: ...


@runtime_checkable
class PasswordResetChannelProtocol(Protocol):
    """Protocol for a password reset delivery channel."""

    def is_configured(self) -> bool: ...

    def send_reset_link(self, *, user: User, reset_url: str) -> bool: ...


@runtime_checkable
class PasswordResetTaskSchedulerProtocol(Protocol):
    """Protocol for scheduling password reset delivery tasks."""

    def submit(self, task: Callable[[], None]) -> None: ...


@runtime_checkable
class PasswordResetServiceProtocol(Protocol):
    """Protocol for password reset request orchestration."""

    def is_available(self) -> bool: ...

    def request_reset(self, identifier: str) -> None: ...

    def apply_new_password(
        self,
        *,
        user_id: int,
        token: str,
        new_password: str,
    ) -> User | None: ...


@runtime_checkable
class PasswordResetRateLimiterProtocol(Protocol):
    """Protocol for password reset rate limiting."""

    def consume_request(
        self,
        request: HttpRequest,
        identifier: str,
    ) -> bool: ...

    def consume_confirm(self, request: HttpRequest, uidb64: str) -> bool: ...

    def consume_delivery(self, user_id: int) -> bool: ...


@runtime_checkable
class UserSessionServiceProtocol(Protocol):
    """Protocol for tracking and revoking user sessions."""

    def lock_user(self, user_id: int) -> User | None: ...

    def register_web_session(
        self,
        request: HttpRequest,
        user: User,
        *,
        notify_new_login: bool = True,
    ) -> UserSession: ...

    def issue_api_session_tokens(
        self,
        request: HttpRequest,
        user_id: int,
        verified_password: str,
    ) -> tuple[UserSession, str, str] | None: ...

    def lock_and_validate_refresh(
        self,
        payload: dict[str, Any],
    ) -> tuple[User, UserSession | None]: ...

    def resolve_session_for_legacy_refresh(
        self,
        request: HttpRequest,
        user: User,
    ) -> UserSession: ...

    def bind_refresh_jti(
        self,
        session_id: int,
        refresh_jti: str,
        *,
        raw_token: str = '',
    ) -> None: ...

    def touch_and_bind_refresh_jti(
        self,
        session_id: int,
        refresh_jti: str,
    ) -> None: ...

    def register_login_session(
        self,
        *,
        user: User,
        channel: str = 'web',
        session_key: str = '',
        user_agent: str,
        browser: str,
        os: str,
        device_label: str,
        ip_address: str | None,
        ip_subnet: str,
        now: datetime | None = None,
        notify_new_login: bool = True,
    ) -> UserSession: ...

    def notify_if_new_login_under_lock(
        self,
        locked_user: User,
        session: UserSession,
        *,
        now: datetime,
    ) -> Notification | None: ...

    def rotate_web_session_key(
        self,
        request: HttpRequest,
        user: User,
        *,
        old_session_key: str,
        new_session_key: str,
    ) -> bool: ...

    def check_active_web_session(
        self,
        request: HttpRequest,
        user: User,
    ) -> SessionCheckStatus: ...

    def expire_stale_web_sessions(
        self,
        *,
        user_id: int | None = None,
        exclude_session_key: str = '',
        now: datetime | None = None,
    ) -> int: ...

    def expire_stale_api_sessions(
        self,
        *,
        user_id: int | None = None,
        now: datetime | None = None,
    ) -> int: ...

    def list_sessions_for_user(
        self,
        user: User,
        *,
        current_session_key: str = '',
        now: datetime | None = None,
    ) -> UserSessionsOverview: ...

    def has_session_by_sid(self, user: User, sid: UUID) -> bool: ...

    def revoke_session_by_sid(
        self,
        user: User,
        sid: UUID,
        *,
        current_session_key: str,
    ) -> bool: ...

    def revoke_all_other_sessions(
        self,
        user: User,
        *,
        current_session_key: str,
        reason: str = ...,
    ) -> int: ...

    def revoke_current_session_on_logout(
        self,
        request: HttpRequest,
    ) -> bool: ...

    def cleanup_expired_sessions(
        self,
        now: datetime | None = None,
    ) -> int: ...

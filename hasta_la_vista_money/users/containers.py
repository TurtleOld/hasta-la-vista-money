"""Dependency injection container for users application."""

from dependency_injector import containers, providers

from hasta_la_vista_money.finance_account.repositories import (
    AccountRepository,
    TransferMoneyLogRepository,
)
from hasta_la_vista_money.finance_account.services.balance_service import (
    BalanceService,
)
from hasta_la_vista_money.finance_account.services.protocols import (
    BalanceHistoryServiceProtocol,
)
from hasta_la_vista_money.notifications.protocols import (
    NewLoginNotificationServiceProtocol,
)
from hasta_la_vista_money.users.protocols.services import (
    AccountingControlServiceProtocol,
    BankStatementImportServiceProtocol,
    BankStatementReconciliationServiceProtocol,
    BankStatementRetentionServiceProtocol,
    DashboardWidgetServiceProtocol,
    MerchantCategorizationServiceProtocol,
    PasswordResetChannelProtocol,
    PasswordResetRateLimiterProtocol,
    PasswordResetServiceProtocol,
    StatementBalanceVerificationServiceProtocol,
    StatementCoverageServiceProtocol,
    StatementMarkupServiceProtocol,
    StatementRowLinkServiceProtocol,
    UserSessionServiceProtocol,
    UserStatisticsServiceProtocol,
)
from hasta_la_vista_money.users.repositories.dashboard_widget_repository import (  # noqa: E501
    DashboardWidgetRepository,
)
from hasta_la_vista_money.users.repositories.merchant_category_repository import (  # noqa: E501
    MerchantCategoryRepository,
)
from hasta_la_vista_money.users.repositories.password_reset_repository import (
    PasswordResetRepository,
)
from hasta_la_vista_money.users.repositories.statement_coverage_repository import (  # noqa: E501
    StatementCoverageRepository,
)
from hasta_la_vista_money.users.repositories.statement_row_repository import (
    StatementRowRepository,
)
from hasta_la_vista_money.users.repositories.statistics_repository import (
    StatisticsRepository,
)
from hasta_la_vista_money.users.repositories.user_session_repository import (
    UserSessionRepository,
)
from hasta_la_vista_money.users.services.accounting_control import (
    AccountingControlService,
)
from hasta_la_vista_money.users.services.bank_statement_import import (
    BankStatementImportService,
)
from hasta_la_vista_money.users.services.bank_statement_reconciliation import (
    BankStatementReconciliationService,
)
from hasta_la_vista_money.users.services.bank_statement_retention import (
    BankStatementRetentionService,
)
from hasta_la_vista_money.users.services.dashboard_widgets import (
    DashboardWidgetService,
)
from hasta_la_vista_money.users.services.merchant_categorization import (
    MerchantCategorizationService,
)
from hasta_la_vista_money.users.services.password_reset import (
    EmailPasswordResetChannel,
    PasswordResetRateLimiter,
    PasswordResetScheduler,
    PasswordResetService,
)
from hasta_la_vista_money.users.services.statement_balance_verification import (
    StatementBalanceVerificationService,
)
from hasta_la_vista_money.users.services.statement_coverage import (
    StatementCoverageService,
)
from hasta_la_vista_money.users.services.statement_identity import (
    StatementIdentityService,
)
from hasta_la_vista_money.users.services.statement_markup import (
    StatementMarkupService,
)
from hasta_la_vista_money.users.services.statement_row_links import (
    StatementRowLinkService,
)
from hasta_la_vista_money.users.services.statistics import (
    UserStatisticsService,
)
from hasta_la_vista_money.users.services.user_session import (
    UserSessionService,
)


class UsersContainer(containers.DeclarativeContainer):
    """DI-контейнер для приложения users."""

    balance_history_service: providers.Dependency[
        BalanceHistoryServiceProtocol
    ] = providers.Dependency()

    recurring: providers.DependenciesContainer = (
        providers.DependenciesContainer()
    )

    telegram_password_reset_channel: providers.Dependency[
        PasswordResetChannelProtocol
    ] = providers.Dependency()
    new_login_notification_service: providers.Dependency[
        NewLoginNotificationServiceProtocol
    ] = providers.Dependency()

    statistics_repository = providers.Singleton(StatisticsRepository)

    user_statistics_service: providers.Factory[
        UserStatisticsServiceProtocol
    ] = providers.Factory(
        UserStatisticsService,
        statistics_repository=statistics_repository,
    )

    dashboard_widget_repository = providers.Singleton(
        DashboardWidgetRepository,
    )

    dashboard_widget_service: providers.Factory[
        DashboardWidgetServiceProtocol
    ] = providers.Factory(
        DashboardWidgetService,
        widget_repository=dashboard_widget_repository,
    )

    statement_identity_service = providers.Factory(StatementIdentityService)

    statement_row_repository = providers.Singleton(StatementRowRepository)
    statement_coverage_repository = providers.Singleton(
        StatementCoverageRepository,
    )
    merchant_category_repository = providers.Singleton(
        MerchantCategoryRepository,
    )

    merchant_categorization_service: providers.Factory[
        MerchantCategorizationServiceProtocol
    ] = providers.Factory(
        MerchantCategorizationService,
        category_repository=merchant_category_repository,
    )

    statement_coverage_service: providers.Factory[
        StatementCoverageServiceProtocol
    ] = providers.Factory(
        StatementCoverageService,
        coverage_repository=statement_coverage_repository,
    )

    statement_balance_verification_service: providers.Factory[
        StatementBalanceVerificationServiceProtocol
    ] = providers.Factory(
        StatementBalanceVerificationService,
        balance_history_service=balance_history_service,
    )

    account_repository = providers.Singleton(AccountRepository)
    balance_service = providers.Factory(BalanceService)

    bank_statement_reconciliation_service: providers.Factory[
        BankStatementReconciliationServiceProtocol
    ] = providers.Factory(
        BankStatementReconciliationService,
        balance_service=balance_service,
        balance_verification_service=statement_balance_verification_service,
    )

    accounting_control_service: providers.Factory[
        AccountingControlServiceProtocol
    ] = providers.Factory(
        AccountingControlService,
        coverage_service=statement_coverage_service,
        balance_verification_service=statement_balance_verification_service,
    )

    statement_row_link_service: providers.Factory[
        StatementRowLinkServiceProtocol
    ] = providers.Factory(
        StatementRowLinkService,
        statement_row_repository=statement_row_repository,
        reconciliation_service=bank_statement_reconciliation_service,
        balance_verification_service=statement_balance_verification_service,
    )

    bank_statement_retention_service: providers.Factory[
        BankStatementRetentionServiceProtocol
    ] = providers.Factory(
        BankStatementRetentionService,
        reconciliation_service=bank_statement_reconciliation_service,
    )

    statement_markup_service: providers.Factory[
        StatementMarkupServiceProtocol
    ] = providers.Factory(
        StatementMarkupService,
        balance_service=balance_service,
        account_repository=account_repository,
        transfer_log_repository=providers.Singleton(
            TransferMoneyLogRepository,
        ),
        statement_row_repository=statement_row_repository,
        balance_verification_service=statement_balance_verification_service,
        merchant_categorization_service=merchant_categorization_service,
        planned_link_service=recurring.planned_operation_action_service,
    )

    bank_statement_import_service: providers.Factory[
        BankStatementImportServiceProtocol
    ] = providers.Factory(
        BankStatementImportService,
        account_repository=account_repository,
        statement_row_repository=statement_row_repository,
        identity_service=statement_identity_service,
        coverage_service=statement_coverage_service,
        balance_service=balance_service,
    )

    user_session_repository = providers.Singleton(UserSessionRepository)
    user_session_service: providers.Factory[UserSessionServiceProtocol] = (
        providers.Factory(
            UserSessionService,
            repository=user_session_repository,
            new_login_notification_service=new_login_notification_service,
        )
    )

    password_reset_repository = providers.Singleton(PasswordResetRepository)
    email_password_reset_channel = providers.Singleton(
        EmailPasswordResetChannel,
    )
    password_reset_scheduler = providers.Singleton(PasswordResetScheduler)
    password_reset_rate_limiter: providers.Factory[
        PasswordResetRateLimiterProtocol
    ] = providers.Factory(PasswordResetRateLimiter)
    password_reset_service: providers.Factory[PasswordResetServiceProtocol] = (
        providers.Factory(
            PasswordResetService,
            repository=password_reset_repository,
            channels=providers.List(
                email_password_reset_channel,
                telegram_password_reset_channel,
            ),
            scheduler=password_reset_scheduler,
            rate_limiter=password_reset_rate_limiter,
            user_session_service=user_session_service,
        )
    )

from dependency_injector import containers, providers

from hasta_la_vista_money.notifications.protocols import (
    FamilyTelegramChatServiceProtocol,
    NewLoginNotificationServiceProtocol,
    NotificationChannelProtocol,
    NotificationDispatchServiceProtocol,
    NotificationEvaluationServiceProtocol,
    NotificationServiceProtocol,
    TelegramBotClientProtocol,
    TelegramCommandServiceProtocol,
    TelegramLinkServiceProtocol,
    TelegramQuickEntryServiceProtocol,
    TelegramReceiptServiceProtocol,
    TelegramWebhookAdminServiceProtocol,
    TelegramWebhookServiceProtocol,
)
from hasta_la_vista_money.notifications.repositories import (
    FamilyTelegramAlertLogRepository,
    FamilyTelegramChatRepository,
    FamilyTelegramLinkTokenRepository,
    LowBalanceRuleRepository,
    NotificationDeliveryLogRepository,
    NotificationPreferenceRepository,
    NotificationRepository,
    NotificationSummaryRepository,
    ObligationsRepository,
    ReceiptErrorsRuleRepository,
    SpendingRuleRepository,
    StatementIssueRuleRepository,
    TelegramCallbackEventRepository,
    TelegramCommandRepository,
    TelegramConnectionRepository,
    TelegramLinkTokenRepository,
    TelegramQuickEntryRepository,
    TelegramReceiptRepository,
)
from hasta_la_vista_money.notifications.services import (
    NotificationDispatchService,
    NotificationEvaluationService,
    NotificationService,
)
from hasta_la_vista_money.notifications.services.channels import (
    EmailNotificationChannel,
    TelegramNotificationChannel,
)
from hasta_la_vista_money.notifications.services.channels.telegram_new_login_channel import (  # noqa: E501
    TelegramNewLoginChannel,
)
from hasta_la_vista_money.notifications.services.channels.telegram_password_reset_channel import (  # noqa: E501
    TelegramPasswordResetChannel,
)
from hasta_la_vista_money.notifications.services.family_telegram_service import (  # noqa: E501
    FamilyTelegramChatService,
)
from hasta_la_vista_money.notifications.services.new_login_notification_service import (  # noqa: E501
    NewLoginNotificationService,
)
from hasta_la_vista_money.notifications.services.rules import (
    BudgetLimitRule,
    CashflowGapRule,
    CreditCardGraceRule,
    DepositInterestRule,
    DepositMaturityRule,
    ExpenseAnomalyRule,
    LoanPaymentRule,
    LowBalanceRule,
    ReceiptErrorRule,
    RecurringOperationRule,
    StatementIssueRule,
)
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotClient,
)
from hasta_la_vista_money.notifications.services.telegram_command_service import (  # noqa: E501
    TelegramCommandService,
)
from hasta_la_vista_money.notifications.services.telegram_link_service import (
    TelegramLinkService,
)
from hasta_la_vista_money.notifications.services.telegram_quick_entry_service import (  # noqa: E501
    TelegramQuickEntryService,
)
from hasta_la_vista_money.notifications.services.telegram_receipt_service import (  # noqa: E501
    TelegramReceiptService,
)
from hasta_la_vista_money.notifications.services.telegram_webhook_admin_service import (  # noqa: E501
    TelegramWebhookAdminService,
)
from hasta_la_vista_money.notifications.services.telegram_webhook_service import (  # noqa: E501
    TelegramWebhookService,
)
from hasta_la_vista_money.users.protocols.services import (
    PasswordResetChannelProtocol,
)


class NotificationsContainer(containers.DeclarativeContainer):
    budget = providers.DependenciesContainer()
    core = providers.DependenciesContainer()
    receipts = providers.DependenciesContainer()
    recurring = providers.DependenciesContainer()
    transactions = providers.DependenciesContainer()
    users = providers.DependenciesContainer()

    notification_repository = providers.Singleton(NotificationRepository)
    preference_repository = providers.Singleton(
        NotificationPreferenceRepository,
    )
    delivery_log_repository = providers.Singleton(
        NotificationDeliveryLogRepository,
    )
    summary_repository = providers.Singleton(NotificationSummaryRepository)
    obligations_repository = providers.Singleton(ObligationsRepository)
    spending_repository = providers.Singleton(SpendingRuleRepository)
    low_balance_repository = providers.Singleton(LowBalanceRuleRepository)
    statement_issues_repository = providers.Singleton(
        StatementIssueRuleRepository,
    )
    receipt_errors_repository = providers.Singleton(
        ReceiptErrorsRuleRepository,
    )
    notification_service: providers.Factory[NotificationServiceProtocol] = (
        providers.Factory(
            NotificationService,
            notification_repository=notification_repository,
            preference_repository=preference_repository,
        )
    )
    credit_card_grace_rule = providers.Factory(
        CreditCardGraceRule,
        obligations_repository=obligations_repository,
        account_service=core.account_service,
    )
    loan_payment_rule = providers.Factory(
        LoanPaymentRule,
        obligations_repository=obligations_repository,
    )
    deposit_maturity_rule = providers.Factory(
        DepositMaturityRule,
        obligations_repository=obligations_repository,
    )
    deposit_interest_rule = providers.Factory(
        DepositInterestRule,
        obligations_repository=obligations_repository,
    )
    recurring_operation_rule = providers.Factory(
        RecurringOperationRule,
        obligations_repository=obligations_repository,
        recurring_service=recurring.recurring_operation_service,
    )
    cashflow_gap_rule = providers.Factory(
        CashflowGapRule,
        obligations_repository=obligations_repository,
        account_service=core.account_service,
        recurring_service=recurring.recurring_operation_service,
    )
    budget_limit_rule = providers.Factory(
        BudgetLimitRule,
        spending_repository=spending_repository,
    )
    expense_anomaly_rule = providers.Factory(
        ExpenseAnomalyRule,
        spending_repository=spending_repository,
    )
    statement_issue_rule = providers.Factory(
        StatementIssueRule,
        statements_repository=statement_issues_repository,
        accounting_control_service=users.accounting_control_service,
    )
    low_balance_rule = providers.Factory(
        LowBalanceRule,
        low_balance_repository=low_balance_repository,
    )
    receipt_error_rule = providers.Factory(
        ReceiptErrorRule,
        receipt_errors_repository=receipt_errors_repository,
    )
    obligation_rules = providers.List(
        credit_card_grace_rule,
        loan_payment_rule,
        deposit_maturity_rule,
        deposit_interest_rule,
        recurring_operation_rule,
        cashflow_gap_rule,
        budget_limit_rule,
        expense_anomaly_rule,
        statement_issue_rule,
        low_balance_rule,
        receipt_error_rule,
    )
    notification_evaluation_service: providers.Factory[
        NotificationEvaluationServiceProtocol
    ] = providers.Factory(
        NotificationEvaluationService,
        notification_service=notification_service,
        rules=obligation_rules,
    )
    email_channel: providers.Factory[NotificationChannelProtocol] = (
        providers.Factory(EmailNotificationChannel)
    )
    telegram_callback_event_repository = providers.Singleton(
        TelegramCallbackEventRepository,
    )
    telegram_command_repository = providers.Singleton(
        TelegramCommandRepository,
    )
    telegram_connection_repository = providers.Singleton(
        TelegramConnectionRepository,
    )
    telegram_link_token_repository = providers.Singleton(
        TelegramLinkTokenRepository,
    )
    telegram_quick_entry_repository = providers.Singleton(
        TelegramQuickEntryRepository,
    )
    telegram_receipt_repository = providers.Singleton(
        TelegramReceiptRepository,
    )
    family_telegram_chat_repository = providers.Singleton(
        FamilyTelegramChatRepository,
    )
    family_telegram_link_token_repository = providers.Singleton(
        FamilyTelegramLinkTokenRepository,
    )
    family_telegram_alert_log_repository = providers.Singleton(
        FamilyTelegramAlertLogRepository,
    )
    telegram_bot_client: providers.Factory[TelegramBotClientProtocol] = (
        providers.Factory(TelegramBotClient)
    )
    family_telegram_chat_service: providers.Factory[
        FamilyTelegramChatServiceProtocol
    ] = providers.Factory(
        FamilyTelegramChatService,
        chat_repository=family_telegram_chat_repository,
        token_repository=family_telegram_link_token_repository,
        alert_log_repository=family_telegram_alert_log_repository,
        connection_repository=telegram_connection_repository,
        bot_client=telegram_bot_client,
    )
    telegram_link_service: providers.Factory[TelegramLinkServiceProtocol] = (
        providers.Factory(
            TelegramLinkService,
            connection_repository=telegram_connection_repository,
            token_repository=telegram_link_token_repository,
            preference_repository=preference_repository,
            bot_client=telegram_bot_client,
        )
    )
    telegram_command_service: providers.Factory[
        TelegramCommandServiceProtocol
    ] = providers.Factory(
        TelegramCommandService,
        command_repository=telegram_command_repository,
        account_service=core.account_service,
        budget_service=budget.budget_service,
        recurring_service=recurring.recurring_operation_service,
    )
    telegram_quick_entry_service: providers.Factory[
        TelegramQuickEntryServiceProtocol
    ] = providers.Factory(
        TelegramQuickEntryService,
        quick_entry_repository=telegram_quick_entry_repository,
        transaction_service=transactions.transaction_service,
    )
    telegram_receipt_service: providers.Factory[
        TelegramReceiptServiceProtocol
    ] = providers.Factory(
        TelegramReceiptService,
        connection_repository=telegram_connection_repository,
        quick_entry_repository=telegram_quick_entry_repository,
        receipt_repository=telegram_receipt_repository,
        receipt_processing_service=receipts.receipt_processing_service,
        receipt_updater_service=receipts.receipt_updater_service,
        bot_client=telegram_bot_client,
    )
    telegram_webhook_service: providers.Factory[
        TelegramWebhookServiceProtocol
    ] = providers.Factory(
        TelegramWebhookService,
        connection_repository=telegram_connection_repository,
        callback_event_repository=telegram_callback_event_repository,
        link_service=telegram_link_service,
        notification_service=notification_service,
        bot_client=telegram_bot_client,
        command_service=telegram_command_service,
        quick_entry_service=telegram_quick_entry_service,
        receipt_service=telegram_receipt_service,
        family_chat_service=family_telegram_chat_service,
        user_session_service=users.user_session_service,
    )
    telegram_webhook_admin_service: providers.Factory[
        TelegramWebhookAdminServiceProtocol
    ] = providers.Factory(
        TelegramWebhookAdminService,
        bot_client=telegram_bot_client,
    )
    telegram_channel: providers.Factory[NotificationChannelProtocol] = (
        providers.Factory(
            TelegramNotificationChannel,
            connection_repository=telegram_connection_repository,
            bot_client=telegram_bot_client,
        )
    )
    telegram_password_reset_channel: providers.Factory[
        PasswordResetChannelProtocol
    ] = providers.Factory(
        TelegramPasswordResetChannel,
        connection_repository=telegram_connection_repository,
        bot_client=telegram_bot_client,
    )
    telegram_new_login_channel = providers.Factory(
        TelegramNewLoginChannel,
        connection_repository=telegram_connection_repository,
        bot_client=telegram_bot_client,
    )
    new_login_notification_service: providers.Factory[
        NewLoginNotificationServiceProtocol
    ] = providers.Factory(
        NewLoginNotificationService,
        notification_service=notification_service,
        personal_channel=telegram_new_login_channel,
        family_chat_service=family_telegram_chat_service,
    )
    delivery_channels = providers.List(email_channel, telegram_channel)
    notification_dispatch_service: providers.Factory[
        NotificationDispatchServiceProtocol
    ] = providers.Factory(
        NotificationDispatchService,
        notification_repository=notification_repository,
        preference_repository=preference_repository,
        delivery_log_repository=delivery_log_repository,
        summary_repository=summary_repository,
        spending_repository=spending_repository,
        obligations_repository=obligations_repository,
        account_service=core.account_service,
        channels=delivery_channels,
        family_chat_service=family_telegram_chat_service,
    )

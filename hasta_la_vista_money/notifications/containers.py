from dependency_injector import containers, providers

from hasta_la_vista_money.notifications.protocols import (
    NotificationEvaluationServiceProtocol,
    NotificationServiceProtocol,
)
from hasta_la_vista_money.notifications.repositories import (
    NotificationPreferenceRepository,
    NotificationRepository,
)
from hasta_la_vista_money.notifications.repositories.obligations_repository import (  # noqa: E501
    ObligationsRepository,
)
from hasta_la_vista_money.notifications.services import (
    NotificationEvaluationService,
    NotificationService,
)
from hasta_la_vista_money.notifications.services.rules import (
    CashflowGapRule,
    CreditCardGraceRule,
    DepositInterestRule,
    DepositMaturityRule,
    LoanPaymentRule,
    RecurringOperationRule,
)


class NotificationsContainer(containers.DeclarativeContainer):
    core = providers.DependenciesContainer()
    recurring = providers.DependenciesContainer()

    notification_repository = providers.Singleton(NotificationRepository)
    preference_repository = providers.Singleton(
        NotificationPreferenceRepository,
    )
    obligations_repository = providers.Singleton(ObligationsRepository)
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
    obligation_rules = providers.List(
        credit_card_grace_rule,
        loan_payment_rule,
        deposit_maturity_rule,
        deposit_interest_rule,
        recurring_operation_rule,
        cashflow_gap_rule,
    )
    notification_evaluation_service: providers.Factory[
        NotificationEvaluationServiceProtocol
    ] = providers.Factory(
        NotificationEvaluationService,
        notification_service=notification_service,
        rules=obligation_rules,
    )

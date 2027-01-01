from dependency_injector import containers, providers

from hasta_la_vista_money.budget.protocols.services import BudgetServiceProtocol
from hasta_la_vista_money.budget.repositories import (
    BudgetRepository,
    DebtPlanRepository,
)
from hasta_la_vista_money.budget.services.budget import BudgetService


class BudgetContainer(containers.DeclarativeContainer):
    transactions = providers.DependenciesContainer()
    core = providers.DependenciesContainer()
    recurring = providers.DependenciesContainer()
    loan = providers.DependenciesContainer()
    finance_account = providers.DependenciesContainer()

    budget_repository = providers.Singleton(BudgetRepository)
    debt_plan_repository = providers.Singleton(DebtPlanRepository)

    budget_service: providers.Factory[BudgetServiceProtocol] = (
        providers.Factory(
            BudgetService,
            transaction_repository=transactions.transaction_repository,
            budget_repository=budget_repository,
            planned_operation_repository=(
                recurring.planned_operation_repository
            ),
            debt_plan_repository=debt_plan_repository,
            loan_repository=loan.loan_repository,
            payment_schedule_repository=loan.payment_schedule_repository,
            payment_make_loan_repository=loan.payment_make_loan_repository,
            account_repository=finance_account.account_repository,
            transfer_money_log_repository=(
                finance_account.transfer_money_log_repository
            ),
            account_service=core.account_service,
            balance_history_service=(finance_account.balance_history_service),
        )
    )

from dependency_injector import containers, providers

from hasta_la_vista_money.budget.protocols.services import BudgetServiceProtocol
from hasta_la_vista_money.budget.repositories import BudgetRepository
from hasta_la_vista_money.budget.services.budget import BudgetService


class BudgetContainer(containers.DeclarativeContainer):
    transactions = providers.DependenciesContainer()
    recurring = providers.DependenciesContainer()

    budget_repository = providers.Singleton(BudgetRepository)

    budget_service: providers.Factory[BudgetServiceProtocol] = (
        providers.Factory(
            BudgetService,
            transaction_repository=transactions.transaction_repository,
            budget_repository=budget_repository,
            planned_operation_repository=(
                recurring.planned_operation_repository
            ),
        )
    )

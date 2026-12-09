from dependency_injector import containers, providers

from hasta_la_vista_money.recurring.protocols import (
    RecurringOperationServiceProtocol,
)
from hasta_la_vista_money.recurring.repositories import (
    PlannedOperationRepository,
    RecurringOperationRepository,
)
from hasta_la_vista_money.recurring.services import RecurringOperationService


class RecurringContainer(containers.DeclarativeContainer):
    core = providers.DependenciesContainer()

    recurring_operation_repository = providers.Singleton(
        RecurringOperationRepository,
    )
    planned_operation_repository = providers.Singleton(
        PlannedOperationRepository,
    )
    recurring_operation_service: providers.Factory[
        RecurringOperationServiceProtocol
    ] = providers.Factory(
        RecurringOperationService,
        recurring_repository=recurring_operation_repository,
        planned_repository=planned_operation_repository,
        calendar=core.production_calendar,
    )

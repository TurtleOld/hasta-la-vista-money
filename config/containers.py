from dependency_injector import containers, providers

from core.protocols.services import AccountServiceProtocol
from hasta_la_vista_money.budget.containers import BudgetContainer
from hasta_la_vista_money.core.holidays_calendar import HolidaysCalendarClient
from hasta_la_vista_money.core.production_calendar import RfProductionCalendar
from hasta_la_vista_money.core.protocols.production_calendar import (
    ProductionCalendar,
)
from hasta_la_vista_money.core.repositories import (
    ProductionCalendarRepository,
)
from hasta_la_vista_money.deposits.containers import DepositContainer
from hasta_la_vista_money.finance_account.containers import (
    FinanceAccountContainer,
)
from hasta_la_vista_money.loan.containers import LoanContainer
from hasta_la_vista_money.notifications.containers import (
    NotificationsContainer,
)
from hasta_la_vista_money.receipts.containers import ReceiptsContainer
from hasta_la_vista_money.recurring.containers import RecurringContainer
from hasta_la_vista_money.transactions.containers import TransactionContainer
from hasta_la_vista_money.users.containers import UsersContainer


class CoreContainer(containers.DeclarativeContainer):
    config = providers.Configuration()

    account_service: providers.Dependency[AccountServiceProtocol] = (
        providers.Dependency()
    )

    production_calendar_repository = providers.Singleton(
        ProductionCalendarRepository,
    )
    holidays_calendar_client = providers.Singleton(HolidaysCalendarClient)
    production_calendar: providers.Factory[ProductionCalendar] = (
        providers.Factory(
            RfProductionCalendar,
            repository=production_calendar_repository,
            client=holidays_calendar_client,
        )
    )


class ApplicationContainer(containers.DeclarativeContainer):
    config = providers.Configuration()

    core = providers.Container(
        CoreContainer,
        config=config.core,
    )

    receipts = providers.Container(
        ReceiptsContainer,
        core=core,
        finance_account=providers.DependenciesContainer(),
        users=providers.DependenciesContainer(),
    )

    transactions = providers.Container(
        TransactionContainer,
        core=core,
        users=providers.DependenciesContainer(),
    )

    finance_account = providers.Container(
        FinanceAccountContainer,
        core=core,
        receipts=receipts,
        transactions=transactions,
        deposits=providers.DependenciesContainer(),
        users=providers.DependenciesContainer(),
        budget=providers.DependenciesContainer(),
    )

    core.account_service.override(finance_account.account_service)

    receipts.finance_account.override(finance_account)

    deposits = providers.Container(
        DepositContainer,
        core=core,
        finance_account=finance_account,
    )

    finance_account.deposits.override(deposits)

    recurring = providers.Container(
        RecurringContainer,
        core=core,
        transactions=transactions,
    )

    budget = providers.Container(
        BudgetContainer,
        transactions=transactions,
        core=core,
        recurring=recurring,
        loan=providers.DependenciesContainer(),
        finance_account=finance_account,
    )

    finance_account.budget.override(budget)

    loan = providers.Container(LoanContainer, core=core)

    budget.loan.override(loan)

    notifications = providers.Container(
        NotificationsContainer,
        budget=budget,
        core=core,
        receipts=receipts,
        recurring=recurring,
        transactions=transactions,
        users=providers.DependenciesContainer(),
    )

    users = providers.Container(
        UsersContainer,
        balance_history_service=finance_account.balance_history_service,
        recurring=recurring,
        telegram_password_reset_channel=(
            notifications.telegram_password_reset_channel
        ),
        new_login_notification_service=(
            notifications.new_login_notification_service
        ),
    )

    notifications.users.override(users)
    transactions.users.override(users)
    finance_account.users.override(users)
    receipts.users.override(users)

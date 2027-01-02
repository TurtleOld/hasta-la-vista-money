"""Protocol interfaces for budget services."""

from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal
from typing import Protocol, runtime_checkable

from django.contrib.auth.models import Group

from hasta_la_vista_money.budget.models import Budget, DebtPlan
from hasta_la_vista_money.budget.services.budget import (
    AggregateBudgetDataDict,
    AggregateExpenseApiDict,
    AggregateExpenseTableDict,
    AggregateIncomeApiDict,
    AggregateIncomeTableDict,
    BudgetAutofillPreviewDict,
    BudgetLimitOverviewDict,
    BudgetMatrixDict,
    BudgetOptimizationPreviewDict,
    BudgetOptimizationResultDict,
    BudgetTrendsDict,
    MonthBudgetDict,
)
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.loan.models import Loan
from hasta_la_vista_money.transactions.models import Category
from hasta_la_vista_money.users.models import User


@runtime_checkable
class BudgetServiceProtocol(Protocol):
    """Protocol for budget aggregation service."""

    def get_month_budget(
        self,
        user: User,
        month: date,
        currency: str,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        *,
        family_scope: bool = False,
    ) -> MonthBudgetDict: ...

    def upsert_category_budget(
        self,
        user: User,
        category: Category,
        period: date,
        currency: str,
        *,
        amount_limit: Decimal,
        alert_threshold: int | None = None,
    ) -> Budget: ...

    def save_debt_plan(
        self,
        *,
        user: User,
        period: date,
        currency: str,
        amount_plan: Decimal | None,
        loan: Loan | None = None,
        account: Account | None = None,
    ) -> DebtPlan | None: ...

    def preview_autofill(
        self,
        user: User,
        month: date,
        currency: str,
        *,
        source: str,
        mode: str = ...,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        family_scope: bool = False,
    ) -> BudgetAutofillPreviewDict: ...

    def apply_autofill(
        self,
        user: User,
        month: date,
        currency: str,
        *,
        source: str,
        mode: str = ...,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        family_scope: bool = False,
    ) -> BudgetAutofillPreviewDict: ...

    def get_optimization_preview(
        self,
        user: User,
        month: date,
        currency: str,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        *,
        target_amount: Decimal | None = None,
        family_scope: bool = False,
    ) -> BudgetOptimizationPreviewDict: ...

    def apply_optimization(
        self,
        user: User,
        month: date,
        currency: str,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        *,
        changes: Mapping[int, Decimal],
    ) -> BudgetOptimizationResultDict: ...

    def aggregate_budget_limit_overview(
        self,
        user: User,
        months: list[date],
        expense_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        family_scope: bool = False,
    ) -> BudgetLimitOverviewDict: ...

    def aggregate_budget_data(
        self,
        user: User,
        months: list[date],
        expense_categories: list[Category],
        income_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
        group: Group | None = None,
        family_scope: bool = False,
    ) -> AggregateBudgetDataDict: ...

    def aggregate_budget_matrix(
        self,
        user: User,
        months: list[date],
        *,
        type_value: str,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> BudgetMatrixDict: ...

    def aggregate_budget_trends(
        self,
        user: User,
        months: list[date],
        expense_categories: list[Category],
        income_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> BudgetTrendsDict: ...

    def aggregate_expense_table(
        self,
        user: User,
        months: list[date],
        expense_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> AggregateExpenseTableDict: ...

    def aggregate_income_table(
        self,
        user: User,
        months: list[date],
        income_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> AggregateIncomeTableDict: ...

    def aggregate_expense_api(
        self,
        user: User,
        months: list[date],
        expense_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> AggregateExpenseApiDict: ...

    def aggregate_income_api(
        self,
        user: User,
        months: list[date],
        income_categories: list[Category],
        *,
        currency: str,
        users: Iterable[User] | None = None,
    ) -> AggregateIncomeApiDict: ...

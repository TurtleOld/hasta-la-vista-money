"""Protocol interfaces for transaction services."""

from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from django.db.models import QuerySet

from hasta_la_vista_money.transactions.commands import (
    CreateTransactionCommand,
    UpdateTransactionCommand,
)
from hasta_la_vista_money.transactions.forms import CategoryForm
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
)
from hasta_la_vista_money.users.models import User


@runtime_checkable
class TransactionServiceProtocol(Protocol):
    """Protocol for the unified Transaction service."""

    def add_transaction(
        self,
        command: CreateTransactionCommand,
    ) -> Transaction: ...

    def update_transaction(
        self,
        command: UpdateTransactionCommand,
    ) -> Transaction: ...

    def delete_transaction(
        self,
        *,
        user: User,
        transaction_obj: Transaction,
    ) -> None: ...

    def copy_transaction(
        self,
        *,
        user: User,
        transaction_id: int,
    ) -> Transaction: ...


@runtime_checkable
class BalanceAdjustmentServiceProtocol(Protocol):
    """Protocol for aligning an account balance with the actual one."""

    def adjust_balance(
        self,
        *,
        user: User,
        account_id: int,
        actual_balance: Decimal,
    ) -> Transaction | None: ...


@runtime_checkable
class CategoryServiceProtocol(Protocol):
    """Protocol for category CRUD and mandatory flag operations."""

    def ensure_system_categories(self, user: User) -> None: ...

    def create_category(self, user: User, form: CategoryForm) -> Category: ...

    def update_category(
        self,
        user: User,
        category: Category,
        form: CategoryForm,
    ) -> Category: ...

    def toggle_mandatory(self, user: User, category: Category) -> Category: ...

    def get_available_parents(
        self,
        category: Category,
    ) -> QuerySet[Category]: ...

    def get_category_tree(
        self,
        user: User,
        type_value: str,
        *,
        depth: int = 3,
        use_cache: bool = True,
    ) -> list[dict[str, Any]]: ...

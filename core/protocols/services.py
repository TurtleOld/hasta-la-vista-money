from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from hasta_la_vista_money import constants

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import date, datetime
    from decimal import Decimal

    from django.db.models import QuerySet

    from hasta_la_vista_money.finance_account.models import (
        Account,
        TransferMoneyLog,
    )
    from hasta_la_vista_money.finance_account.services import (
        RaiffeisenbankScheduleDict,
    )
    from hasta_la_vista_money.finance_account.services.types import (
        BalanceReconcileCommand,
        CreditCardGraceObligation,
    )
    from hasta_la_vista_money.users.models import User


@runtime_checkable
class AccountServiceProtocol(Protocol):
    """Protocol for account service operations.

    Defines interface for account-related operations including balance
    management, credit card calculations, and user group handling.
    """

    def get_user_accounts(self, user: User) -> list[Account]:
        """Get all accounts for a user.

        Args:
            user: User to get accounts for.

        Returns:
            List of Account instances.
        """
        ...

    def get_account_by_id(self, account_id: int, user: User) -> Account | None:
        """Get account by ID for a user.

        Args:
            account_id: Account ID.
            user: User to verify ownership.

        Returns:
            Account instance if found and owned, None otherwise.
        """
        ...

    def get_credit_card_debt(
        self,
        account: Account,
        start_date: date | datetime | None = None,
        end_date: date | datetime | None = None,
    ) -> Decimal | None:
        """Calculate credit card debt for a period.

        Period-scoped debt; the total card debt is the credit limit minus
        the account balance.

        Args:
            account: Credit card account.
            start_date: Optional start date.
            end_date: Optional end date.

        Returns:
            Debt amount or None if not a credit account.
        """
        ...

    def get_credit_card_grace_obligations(
        self,
        account: Account,
        *,
        today: date | None = None,
    ) -> list[CreditCardGraceObligation]:
        """Current outstanding grace debt of one card."""
        ...

    def get_credit_card_grace_obligations_for_accounts(
        self,
        accounts: Iterable[Account],
        *,
        today: date | None = None,
    ) -> list[CreditCardGraceObligation]:
        """Current outstanding grace debt of the selected credit cards."""
        ...

    def get_credit_card_grace_obligations_for_users(
        self,
        users: Iterable[User],
        *,
        today: date | None = None,
    ) -> list[CreditCardGraceObligation]:
        """Current outstanding grace debt of the users' credit cards."""
        ...

    def calculate_raiffeisenbank_payment_schedule(
        self,
        account: Account,
        purchase_month: date | datetime,
    ) -> RaiffeisenbankScheduleDict:
        """Calculate Raiffeisenbank payment schedule.

        Args:
            account: Raiffeisenbank credit card account.
            purchase_month: Month to calculate for.

        Returns:
            Dictionary with payment schedule information.
        """
        ...

    def apply_receipt_spend(self, account: Account, amount: Decimal) -> Account:
        """Apply spending to account balance.

        Args:
            account: Account to charge.
            amount: Amount to subtract.

        Returns:
            Updated Account instance.
        """
        ...

    def refund_to_account(self, account: Account, amount: Decimal) -> Account:
        """Refund amount to account balance.

        Args:
            account: Account to refund to.
            amount: Amount to add.

        Returns:
            Updated Account instance.
        """
        ...

    def apply_account_deltas(
        self,
        deltas: dict[int, Decimal],
    ) -> dict[int, Account]:
        """Apply signed deltas to accounts atomically."""
        ...

    def archive_account(self, *, user: User, account_id: int) -> None:
        """Archive an own regular account with a zero balance."""
        ...

    def unarchive_account(self, *, user: User, account_id: int) -> None:
        """Return an own regular account from the archive."""
        ...

    def delete_account(self, *, user: User, account_id: int) -> None:
        """Delete an own regular account that has no movements."""
        ...

    def reconcile_account_balances(
        self,
        command: BalanceReconcileCommand,
    ) -> None:
        """Reconcile account balances when transaction changes.

        Args:
            old_account: Account before change.
            new_account: Account after change.
            old_total_sum: Amount before change.
            new_total_sum: Amount after change.
        """
        ...

    def get_transfer_money_log(
        self,
        user: User,
        limit: int = constants.TRANSFER_MONEY_LOG_LIMIT,
    ) -> QuerySet[TransferMoneyLog]:
        """Get transfer logs for a user.

        Args:
            user: User to get logs for.
            limit: Maximum number of logs.

        Returns:
            QuerySet of transfer logs.
        """
        ...

    def get_accounts_for_user_or_group(
        self,
        user: User,
        group_id: str | None = None,
    ) -> QuerySet[Account]:
        """Get accounts for user or group.

        Args:
            user: User instance.
            group_id: Optional group ID.

        Returns:
            QuerySet of accounts.
        """
        ...

    def get_balances_by_currency(
        self,
        accounts: QuerySet[Account],
    ) -> dict[str, Decimal]:
        """Calculate account balances grouped by currency.

        Args:
            accounts: QuerySet of accounts to aggregate.

        Returns:
            Account balance keyed by currency code.
        """
        ...

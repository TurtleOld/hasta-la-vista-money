from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from datetime import date, datetime
    from decimal import Decimal

    from hasta_la_vista_money.finance_account.models import Account


@dataclass(frozen=True, kw_only=True)
class BalanceReconcileCommand:
    """Input data required to reconcile balances after account changes."""

    old_account: Account
    new_account: Account
    old_total_sum: Decimal
    new_total_sum: Decimal


@dataclass(frozen=True, kw_only=True)
class FinancialMovement:
    """A single balance-affecting event on one account, as seen from
    outside the domain that owns it.

    Reported by a `FinancialMovementSourceProtocol` implementation so that
    `BalanceHistoryService` can reconstruct an account's balance at a past
    moment without reading that domain's own models directly.
    """

    effective_on: date
    delta: Decimal
    description: str
    account_id: int | None = None


@dataclass(frozen=True, kw_only=True)
class LedgerEvent:
    """One signed account movement within a period."""

    account_id: int
    at: datetime
    delta: Decimal
    source: str
    category_id: int | None = None


class BalanceTrendPoint(TypedDict):
    """Type definition for a balance trend data point."""

    date: str
    balance: float


@dataclass(frozen=True, kw_only=True)
class CreditCardGraceObligation:
    """Current outstanding credit-card debt with its bank due date."""

    account_id: int
    owner_id: int
    card_name: str
    currency: str
    period_key: str
    month: str
    amount: Decimal
    due_date: date
    evaluation_date: date | None = None


class BalanceTrendData(TypedDict):
    """Type definition for balance trend response."""

    current_balance: float
    delta_absolute: float
    delta_percent: float
    series: list[BalanceTrendPoint]
    has_data: bool


class GracePeriodInfoDict(TypedDict, total=False):
    """Information about credit card grace period.

    Attributes:
        purchase_month: Purchase month in MM.YYYY format.
        purchase_start: Start date of purchase period.
        purchase_end: End date of purchase period.
        grace_end: End date of grace period.
        debt_for_month: Debt amount for the purchase month.
        payments_for_period: Payments made during the grace period.
        final_debt: Final debt amount after grace period.
        is_overdue: Whether the debt is overdue.
        days_until_due: Number of days until payment is due.
    """

    purchase_month: str
    purchase_start: datetime
    purchase_end: datetime
    grace_end: datetime
    debt_for_month: Decimal
    payments_for_period: Decimal
    final_debt: Decimal
    is_overdue: bool
    days_until_due: int


class PaymentScheduleItemDict(TypedDict):
    """Payment schedule item.

    Attributes:
        date: Payment date.
        amount: Payment amount.
    """

    date: datetime
    amount: Decimal


class PaymentScheduleStatementDict(TypedDict):
    """Payment schedule statement item.

    Attributes:
        statement_date: Statement date.
        payment_due_date: Payment due date.
        remaining_debt: Remaining debt amount.
        min_payment: Minimum payment amount.
        statement_number: Statement number.
    """

    statement_date: datetime
    payment_due_date: datetime
    remaining_debt: Decimal
    min_payment: Decimal
    statement_number: int


class RaiffeisenbankScheduleDict(TypedDict, total=False):
    """Payment schedule for Raiffeisenbank credit card.

    Attributes:
        first_purchase_date: Date of first purchase in the period.
        grace_end_date: End date of grace period.
        total_initial_debt: Total initial debt amount.
        final_debt: Final debt amount after payments.
        payments_schedule: List of payment schedule statements.
        days_until_grace_end: Number of days until grace period ends.
        is_overdue: Whether the debt is overdue.
    """

    first_purchase_date: datetime
    grace_end_date: datetime
    total_initial_debt: Decimal
    final_debt: Decimal
    payments_schedule: list[PaymentScheduleItemDict]
    days_until_grace_end: int
    is_overdue: bool

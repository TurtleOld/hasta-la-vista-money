"""Values the recurring screen renders.

They hold no state of their own: the service builds them per request and
the templates only read them.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hasta_la_vista_money.recurring.models import (
        PlannedOperation,
        RecurringOperation,
    )
    from hasta_la_vista_money.transactions.models import Transaction


@dataclass(frozen=True, slots=True)
class CurrencyAmount:
    """A sum of money in one currency.

    Amounts of different currencies are never added together: each one
    keeps its own card.
    """

    currency: str
    amount: Decimal


@dataclass(frozen=True, slots=True)
class MovementCandidates:
    """One page of the movements a planned date may be linked to."""

    movements: 'list[Transaction]'
    has_more: bool
    page: int


@dataclass(frozen=True, slots=True)
class PlannedGroup:
    """Planned dates shown together under one heading."""

    label: str
    is_overdue: bool
    rows: 'list[PlannedOperation]' = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class RecurringBoard:
    """Everything the recurring screen shows in one pass."""

    active_rules: int
    visible_rules: 'list[RecurringOperation]'
    groups: 'list[PlannedGroup]'
    overdue: 'list[CurrencyAmount]'
    upcoming_expenses: 'list[CurrencyAmount]'
    upcoming_incomes: 'list[CurrencyAmount]'

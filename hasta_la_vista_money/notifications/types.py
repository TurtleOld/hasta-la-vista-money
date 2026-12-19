from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


@dataclass(frozen=True)
class RuleNotification:
    owner: 'User | None'
    kind: str
    severity: str
    dedup_key: str
    title: str
    message: str
    masked_message: str
    action_url: str
    action_label: str
    currency: str = ''
    payload: Mapping[str, Any] = field(default_factory=dict)
    is_critical: bool = False


@dataclass(frozen=True)
class DeliveryResult:
    status: str
    error_message: str = ''
    retry_after: int | None = None


@dataclass(frozen=True)
class DigestItem:
    notification_id: int
    kind: str
    severity: str
    title: str
    text: str
    action_url: str
    action_label: str


@dataclass(frozen=True)
class DigestGroup:
    severity: str
    label: str
    items: tuple[DigestItem, ...]


@dataclass(frozen=True)
class DailyDigestPayload:
    period_key: str
    digest_date: date
    hide_amounts: bool
    total_count: int
    groups: tuple[DigestGroup, ...]


@dataclass(frozen=True)
class WeeklyCurrencyTotal:
    currency: str
    expense_total: Decimal
    income_total: Decimal


@dataclass(frozen=True)
class WeeklyBudgetStatus:
    near_limit_count: int
    exceeded_count: int
    total_checked: int


@dataclass(frozen=True)
class UpcomingObligation:
    kind: str
    label: str
    due_date: date
    amount: Decimal | None
    currency: str
    action_url: str


@dataclass(frozen=True)
class WeeklySummaryPayload:
    period_key: str
    week_start: date
    week_end: date
    hide_amounts: bool
    currency_totals: tuple[WeeklyCurrencyTotal, ...]
    budget_status: WeeklyBudgetStatus
    upcoming_obligations: tuple[UpcomingObligation, ...]

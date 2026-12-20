from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Protocol

from django.db.models import QuerySet

from hasta_la_vista_money.deposits.commands import (
    AddFloatingRatePeriodCommand,
    CapitalizeInterestCommand,
    CloseDepositEarlyCommand,
    CloseMaturedDepositCommand,
    CloseMaturedDepositResult,
    ConfirmInterestPaymentCommand,
    CorrectForecastAmountCommand,
    CorrectPayoutScheduleCommand,
    CorrectPayoutScheduleResult,
    CreateDepositCommand,
    ForecastEarlyClosureCommand,
    ForecastEarlyClosureResult,
    FundDepositCommand,
    OpenExistingDepositCommand,
    RecalculateInterestForecastCommand,
    RenewDepositCommand,
    ReverseDepositEventCommand,
    SetForecastSkippedCommand,
    TopUpDepositCommand,
)
from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositCapitalizationEvent,
    DepositInterestForecast,
    DepositPrincipalEvent,
    DepositRatePeriod,
    DepositRenewalEvent,
    DepositTerm,
)
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from hasta_la_vista_money.deposits.services import DepositOverview


@dataclass(frozen=True, kw_only=True)
class DepositAccountSummary:
    """Current term rate and maturity for one deposit account."""

    annual_rate: Decimal | None
    matures_on: date | None


class DepositServiceProtocol(Protocol):
    def open_existing_term_deposit(
        self,
        command: OpenExistingDepositCommand,
    ) -> Deposit:
        """Record an already-active term deposit via a neutral opening position.

        Args:
            command: Details of the existing deposit to record.

        Returns:
            The created Deposit with an immutable opening-position event.
        """

    def create_funded_term_deposit(
        self,
        command: FundDepositCommand,
    ) -> Deposit:
        """Fund a new term deposit by transferring from an owned source account.

        Args:
            command: Funding details including source account and amount.

        Returns:
            The created Deposit with an immutable funding event.

        Raises:
            ValidationError: If the source account is invalid or insufficient.
        """

    def create_term_deposit(
        self,
        command: CreateDepositCommand,
    ) -> Deposit:
        """Create a term deposit with its initial balance.

        Args:
            command: Deposit creation parameters.

        Returns:
            The created Deposit.
        """

    def correct_payout_schedule(
        self,
        command: CorrectPayoutScheduleCommand,
    ) -> CorrectPayoutScheduleResult:
        """Correct an active term's payout schedule/destination in place.

        Args:
            command: Term identifier and the corrected schedule fields.

        Returns:
            The updated DepositTerm and whether the forecast recalculation
            succeeded.

        Raises:
            ValidationError: If the term is invalid, not owned, or not
                active.
        """

    def add_floating_rate_period(
        self,
        command: AddFloatingRatePeriodCommand,
    ) -> DepositRatePeriod:
        """Append a new effective-rate period to a floating-rate term.

        Args:
            command: Term identifier, new period's start date, rate, and
                note.

        Returns:
            The newly created DepositRatePeriod.

        Raises:
            ValidationError: If the term is invalid, not floating, matured,
                or the new period's parameters are invalid.
        """

    def get_user_deposits(self, user: User) -> QuerySet[Deposit]: ...

    def get_readable_deposits(self, user: User) -> QuerySet[Deposit]: ...

    def get_user_deposit_overview(self, user: User) -> 'DepositOverview': ...

    def get_user_deposit(self, deposit_id: int, user: User) -> Deposit: ...

    def get_account_summaries(
        self,
        account_ids: Iterable[int],
    ) -> dict[int, DepositAccountSummary]:
        """Current term rate and maturity keyed by deposit account ID."""
        ...

    def calculate_reconciliation(
        self,
        deposit: Deposit,
    ) -> dict[str, object]: ...

    def recalculate_forecast(
        self,
        command: RecalculateInterestForecastCommand,
    ) -> list[DepositInterestForecast]:
        """Rebuild a term's expected interest payout forecast.

        Args:
            command: Term identifier to recalculate the forecast for.

        Returns:
            The newly created forecast lines, in chronological order.

        Raises:
            ValidationError: If the term is invalid or not owned, or the
            custom payout schedule has no configured dates.
        """

    def correct_forecast_amount(
        self,
        command: CorrectForecastAmountCommand,
    ) -> DepositInterestForecast:
        """Correct one unconfirmed expected payout amount by hand.

        Args:
            command: Deposit, forecast row, and the corrected amount.

        Returns:
            The corrected forecast row.

        Raises:
            ValidationError: If the deposit/forecast is not owned, the
                forecast is already confirmed, the term is closed, or the
                amount is negative.
        """

    def set_forecast_skipped(
        self,
        command: SetForecastSkippedCommand,
    ) -> DepositInterestForecast:
        """Mark or unmark an unconfirmed expected payout row as skipped."""

    def renew_matured_deposit(
        self,
        command: RenewDepositCommand,
    ) -> DepositTerm: ...

    def is_renewal_available(self, deposit: Deposit) -> bool: ...

    def top_up_deposit_principal(
        self,
        command: TopUpDepositCommand,
    ) -> DepositPrincipalEvent: ...

    def reverse_deposit_event(
        self,
        command: ReverseDepositEventCommand,
    ) -> (
        DepositPrincipalEvent | DepositCapitalizationEvent | DepositRenewalEvent
    ): ...

    def capitalize_interest(
        self,
        command: CapitalizeInterestCommand,
    ) -> DepositCapitalizationEvent: ...

    def confirm_interest_payment(
        self,
        command: ConfirmInterestPaymentCommand,
    ) -> DepositCapitalizationEvent: ...

    def close_matured_deposit(
        self,
        command: CloseMaturedDepositCommand,
    ) -> CloseMaturedDepositResult: ...

    def forecast_early_closure(
        self,
        command: ForecastEarlyClosureCommand,
    ) -> ForecastEarlyClosureResult: ...

    def close_deposit_early(
        self,
        command: CloseDepositEarlyCommand,
    ) -> CloseMaturedDepositResult: ...

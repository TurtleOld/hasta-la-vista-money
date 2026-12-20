import contextlib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Final, TypeVar

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.production_calendar import WeekendOnlyCalendar
from hasta_la_vista_money.core.protocols.production_calendar import (
    ProductionCalendar,
)
from hasta_la_vista_money.deposits.commands import (
    UNSET,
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
    EarlyClosureTerms,
    ForecastEarlyClosureCommand,
    ForecastEarlyClosureResult,
    ForecastTerms,
    FundDepositCommand,
    OpenExistingDepositCommand,
    RecalculateInterestForecastCommand,
    RenewDepositCommand,
    ReverseDepositEventCommand,
    SetForecastSkippedCommand,
    TopUpDepositCommand,
    TopUpTerms,
    WithdrawalTerms,
    WithdrawDepositCommand,
)
from hasta_la_vista_money.deposits.interest_forecast import (
    MAX_ACCRUAL_YEARS,
    EarlyClosureRecalculationScope,
    ForecastLine,
    PrincipalChange,
    RateSegment,
    accrual_days,
    build_forecast,
    compute_accrued_interest,
    first_period_boundary,
    forecast_early_closure,
    paid_day_bounds,
    roll_to_business_day,
    round_to_money,
)
from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositAuditEvent,
    DepositCapitalizationEvent,
    DepositInterestForecast,
    DepositPrincipalEvent,
    DepositRatePeriod,
    DepositRenewalEvent,
    DepositTerm,
    InterestPayoutDestination,
)
from hasta_la_vista_money.deposits.protocols import DepositAccountSummary
from hasta_la_vista_money.deposits.repositories import DepositRepository
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.finance_account.repositories import (
    AccountRepository,
    TransferMoneyLogRepository,
)
from hasta_la_vista_money.finance_account.services.balance_service import (
    BalanceService,
)
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.cache import (
    invalidate_user_detailed_statistics_cache,
)
from hasta_la_vista_money.users.services.groups import readable_users

_PRINCIPAL_TRANSFER_NOTES: Final[dict[str, Promise]] = {
    DepositPrincipalEvent.Type.FUNDING: _('Финансирование вклада.'),
    DepositPrincipalEvent.Type.TOP_UP: _('Пополнение тела вклада.'),
    DepositPrincipalEvent.Type.WITHDRAWAL: _('Частичное снятие тела вклада.'),
    DepositPrincipalEvent.Type.PLANNED_CLOSURE: _(
        'Возврат тела вклада при закрытии.',
    ),
    DepositPrincipalEvent.Type.EARLY_CLOSURE: _(
        'Возврат тела вклада при закрытии.',
    ),
}

_Result = TypeVar('_Result')


class _CalendarPreparationChangedError(Exception):
    """The current term changed after the calendar was warmed."""


def _shift_day(day: date, days: int) -> date:
    """Move a date inside the representable range without overflowing."""
    try:
        return day + timedelta(days=days)
    except OverflowError:
        return date.max if days > 0 else date.min


def _roll_search_bounds(
    first_day: date,
    last_day: date,
    business_day_convention: str,
) -> tuple[date, date]:
    """Dates to load so a roll towards the convention cannot leave them.

    Only the direction the convention rolls towards gets a margin, which
    keeps a January PRECEDING term and a December FOLLOWING one inside the
    year they actually reach.
    """
    if business_day_convention == DepositTerm.BusinessDayConvention.PRECEDING:
        return (
            _shift_day(
                first_day,
                -constants.PRODUCTION_CALENDAR_ROLL_SEARCH_MARGIN_DAYS,
            ),
            last_day,
        )
    return (
        first_day,
        _shift_day(
            last_day,
            constants.PRODUCTION_CALENDAR_ROLL_SEARCH_MARGIN_DAYS,
        ),
    )


def _is_plannable_span(opened_on: date, matures_on: date) -> bool:
    """Whether a period of a periodic payout schedule can be planned.

    Values the domain rejects are never warmed: the locked part of the
    operation raises the validation error, and no cache is read for them.
    """
    if opened_on > matures_on:
        return False
    return matures_on.year <= opened_on.year + MAX_ACCRUAL_YEARS


def _calendar_search_ranges(
    opened_on: date,
    matures_on: date,
    business_day_convention: str,
    payout_schedule_kind: str,
    *,
    accrual_starts_on: date | None,
    custom_payout_dates: Sequence[date],
    paid_roll_days: Sequence[date],
) -> list[tuple[date, date]] | None:
    """Date ranges the warm-up must load for a term's actual roll dates.

    A maturity payout happens on `matures_on` alone, so a maturity term is
    warm even when it is longer than the periodic accrual limit. A custom
    schedule needs the years of its own payout dates, which the accrual
    limit does not bound either. Every end of the accrual still unpaid
    after a confirmed payout is rolled too, so each one is included.
    """
    accrual_start = accrual_starts_on or opened_on
    if payout_schedule_kind == DepositTerm.PayoutScheduleKind.MATURITY:
        ranges = [(matures_on, matures_on)]
    elif payout_schedule_kind == DepositTerm.PayoutScheduleKind.CUSTOM:
        if not custom_payout_dates:
            return None
        days = set(custom_payout_dates) | {matures_on}
        ranges = [(day, day) for day in sorted(days)]
    elif _is_plannable_span(accrual_start, matures_on):
        ranges = [(accrual_start, matures_on)]
    else:
        return None
    ranges.extend((day, day) for day in paid_roll_days)
    return [
        _roll_search_bounds(first_day, last_day, business_day_convention)
        for first_day, last_day in ranges
    ]


def _corrected_accrual_start(
    command: CorrectPayoutScheduleCommand,
    term: DepositTerm,
) -> date | None:
    """Resolve the accrual start the correction leaves on the term.

    The command separates an unset field from an explicit reset to the
    opening date, and the warm-up must follow the value the forecast will
    actually use.
    """
    requested = command.interest_accrual_starts_on
    if requested is UNSET:
        return term.interest_accrual_starts_on
    if isinstance(requested, date):
        return requested
    return None


def _paid_roll_days(
    paid_periods: Sequence[tuple[date, date]],
) -> list[date]:
    """Ends of the accrual segments a confirmed payout leaves unpaid.

    A paid interval splits the schedule line, and the forecast rolls the
    day before the paid start as well as the paid end.
    """
    days: set[date] = set()
    for starts_on, ends_on in paid_periods:
        days.add(_shift_day(starts_on, -1))
        days.add(ends_on)
    return sorted(days)


@dataclass(frozen=True)
class DepositOverview:
    active_deposits: tuple[Deposit, ...]
    archived_deposits: tuple[Deposit, ...]
    by_currency: dict[str, dict[str, Decimal]]


def _subtract_occupied_periods(
    period_starts_on: date,
    period_ends_on: date,
    occupied_periods: set[tuple[date, date]],
) -> list[tuple[date, date]]:
    """Return parts of a period not covered by confirmed intervals."""
    remaining: list[tuple[date, date]] = []
    cursor = period_starts_on
    for occupied_start, occupied_end in sorted(occupied_periods):
        if occupied_end < cursor:
            continue
        if occupied_start > period_ends_on:
            break
        if occupied_start > cursor:
            remaining.append(
                (
                    cursor,
                    min(
                        period_ends_on,
                        occupied_start - timedelta(days=1),
                    ),
                ),
            )
        if occupied_end >= period_ends_on:
            return remaining
        cursor = max(cursor, occupied_end + timedelta(days=1))
    if cursor <= period_ends_on:
        remaining.append((cursor, period_ends_on))
    return remaining


class DepositService:
    def __init__(
        self,
        deposit_repository: DepositRepository,
        account_repository: AccountRepository,
        transfer_money_log_repository: TransferMoneyLogRepository,
        calendar: ProductionCalendar | None = None,
    ) -> None:
        self.deposit_repository = deposit_repository
        self.account_repository = account_repository
        self.transfer_money_log_repository = transfer_money_log_repository
        self.calendar: ProductionCalendar = calendar or WeekendOnlyCalendar()
        self.balance_service = BalanceService()
        self._prepared_years: frozenset[int] = frozenset()

    def _prepare_calendar(self, first_day: date, last_day: date) -> None:
        """Load calendar years before the operation enters a transaction."""
        self.calendar.prepare(first_day, last_day)
        self._prepared_years |= frozenset(
            range(first_day.year, last_day.year + 1),
        )

    def _prepare_calendar_dates(
        self,
        opened_on: date,
        matures_on: date,
        business_day_convention: str,
        payout_schedule_kind: str,
        *,
        custom_payout_dates: Sequence[date] = (),
        accrual_starts_on: date | None = None,
    ) -> None:
        if business_day_convention == DepositTerm.BusinessDayConvention.NONE:
            return
        ranges = _calendar_search_ranges(
            opened_on,
            matures_on,
            business_day_convention,
            payout_schedule_kind,
            accrual_starts_on=accrual_starts_on,
            custom_payout_dates=custom_payout_dates,
            paid_roll_days=(),
        )
        if ranges is None:
            return
        for first_day, last_day in ranges:
            self._prepare_calendar(first_day, last_day)

    def _prepare_calendar_for_term(
        self,
        term: DepositTerm,
        payout_schedule_kind: str | None = None,
    ) -> None:
        self._prepare_calendar_schedule(
            term,
            term.interest_accrual_starts_on,
            payout_schedule_kind,
        )

    def _prepare_calendar_schedule(
        self,
        term: DepositTerm,
        accrual_starts_on: date | None,
        payout_schedule_kind: str | None = None,
    ) -> None:
        """Warm the calendar for a stored term's payouts.

        A schedule correction passes the schedule and the accrual start it
        is about to apply, so the warm-up follows the new payouts rather
        than the old ones.
        """
        kind = (
            term.payout_schedule_kind
            if payout_schedule_kind is None
            else payout_schedule_kind
        )
        if (
            term.business_day_convention
            == DepositTerm.BusinessDayConvention.NONE
        ):
            return
        ranges = _calendar_search_ranges(
            term.opened_on,
            term.matures_on,
            term.business_day_convention,
            kind,
            accrual_starts_on=accrual_starts_on,
            custom_payout_dates=self._custom_payout_dates_for(term.pk, kind),
            paid_roll_days=self._paid_roll_days_for(term.pk, kind),
        )
        if ranges is None:
            return
        for first_day, last_day in ranges:
            self._prepare_calendar(first_day, last_day)

    def _custom_payout_dates_for(
        self,
        term_id: int,
        payout_schedule_kind: str,
    ) -> list[date]:
        if payout_schedule_kind != DepositTerm.PayoutScheduleKind.CUSTOM:
            return []
        dates = self.deposit_repository.get_custom_payout_dates_for_preparation(
            term_id,
        )
        return list(dates)

    def _paid_roll_days_for(
        self,
        term_id: int,
        payout_schedule_kind: str,
    ) -> list[date]:
        if payout_schedule_kind not in {
            DepositTerm.PayoutScheduleKind.MATURITY,
            DepositTerm.PayoutScheduleKind.CUSTOM,
        }:
            return []
        periods = self.deposit_repository.get_paid_periods_for_preparation(
            term_id,
        )
        return _paid_roll_days(periods)

    def _prepare_calendar_for_deposit(
        self,
        deposit_id: int,
        user: User,
    ) -> None:
        term = self.deposit_repository.get_current_term_for_preparation(
            deposit_id,
            user,
        )
        if term is not None:
            self._prepare_calendar_for_term(term)

    def _prepare_calendar_for_term_id(self, term_id: int, user: User) -> None:
        term = self.deposit_repository.get_term_for_preparation(
            term_id,
            user,
        )
        if term is not None:
            self._prepare_calendar_for_term(term)

    def _require_prepared_calendar(
        self,
        term: DepositTerm,
        payout_schedule_kind: str | None = None,
    ) -> None:
        self._require_prepared_schedule(
            term,
            term.interest_accrual_starts_on,
            payout_schedule_kind,
        )

    def _require_prepared_schedule(
        self,
        term: DepositTerm,
        accrual_starts_on: date | None,
        payout_schedule_kind: str | None = None,
    ) -> None:
        """Refuse to work under a lock with a calendar warmed for another term.

        The current term can be replaced by a renewal between the unlocked
        warm-up and the lock, and no fetch may happen under that lock. A
        term that switched from weekend-only dates to a business-day rule
        needs its years loaded, so an empty warm-up is not a free pass.
        """
        if (
            term.business_day_convention
            == DepositTerm.BusinessDayConvention.NONE
        ):
            return
        kind = (
            term.payout_schedule_kind
            if payout_schedule_kind is None
            else payout_schedule_kind
        )
        ranges = _calendar_search_ranges(
            term.opened_on,
            term.matures_on,
            term.business_day_convention,
            kind,
            accrual_starts_on=accrual_starts_on,
            custom_payout_dates=self._custom_payout_dates_for(term.pk, kind),
            paid_roll_days=self._paid_roll_days_for(term.pk, kind),
        )
        if ranges is None:
            return
        needed = {
            year
            for first_day, last_day in ranges
            for year in range(first_day.year, last_day.year + 1)
        }
        if needed - self._prepared_years:
            raise _CalendarPreparationChangedError

    def _run_prepared(
        self,
        prepare: Callable[[], None],
        action: Callable[[], _Result],
    ) -> _Result:
        """Warm the calendar, then run the locked action.

        A term that changed since the warm-up is retried once: the retry
        reads the new dates and warms the calendar again outside the
        transaction that failed.
        """
        for attempt in range(
            constants.PRODUCTION_CALENDAR_PREPARATION_ATTEMPTS,
        ):
            self._prepared_years = frozenset()
            prepare()
            try:
                return action()
            except _CalendarPreparationChangedError:
                if (
                    attempt + 1
                    == constants.PRODUCTION_CALENDAR_PREPARATION_ATTEMPTS
                ):
                    break
        message = _(
            'Срок вклада изменился во время операции. Повторите попытку.',
        )
        raise ValidationError(message)

    def open_existing_term_deposit(
        self,
        command: OpenExistingDepositCommand,
    ) -> Deposit:
        return self._run_prepared(
            partial(
                self._prepare_calendar_dates,
                command.opened_on,
                command.matures_on,
                command.forecast_terms.business_day_convention,
                command.forecast_terms.payout_schedule_kind,
                custom_payout_dates=(
                    command.forecast_terms.custom_payout_dates
                ),
                accrual_starts_on=(
                    command.forecast_terms.interest_accrual_starts_on
                ),
            ),
            partial(self._open_existing_term_deposit_locked, command),
        )

    @transaction.atomic
    def _open_existing_term_deposit_locked(
        self,
        command: OpenExistingDepositCommand,
    ) -> Deposit:
        """Record an already-active term deposit via a neutral opening position.

        Creates the deposit agreement with its current balance and records
        an immutable opening-position event. No monetary delta is applied —
        no income, expense, or transfer is created.

        Args:
            command: Details of the existing deposit, including current
                balance and tracking start date.

        Returns:
            The created Deposit.

        Raises:
            ValidationError: If agreement parameters are invalid or
                tracking_started_on is before opened_on.
        """
        self._validate_agreement(
            opened_on=command.opened_on,
            matures_on=command.matures_on,
            annual_rate=command.annual_rate,
            balance=command.current_balance,
        )
        if command.tracking_started_on < command.opened_on:
            raise ValidationError(
                _(
                    'Дата начала учёта не может быть раньше даты '
                    'открытия вклада.',
                ),
            )
        self._validate_forecast_terms(
            opened_on=command.opened_on,
            matures_on=command.matures_on,
            forecast_terms=command.forecast_terms,
        )
        deposit = self._create_agreement(
            command=command,
            balance=command.current_balance,
        )
        self.deposit_repository.create_principal_event(
            deposit=deposit,
            type=DepositPrincipalEvent.Type.OPENING_POSITION,
            amount=command.current_balance,
            effective_on=command.tracking_started_on,
            source_account=None,
        )
        self._recalculate_forecast_for_term(deposit.current_term)
        return deposit

    def create_funded_term_deposit(
        self,
        command: FundDepositCommand,
    ) -> Deposit:
        return self._run_prepared(
            partial(
                self._prepare_calendar_dates,
                command.opened_on,
                command.matures_on,
                command.forecast_terms.business_day_convention,
                command.forecast_terms.payout_schedule_kind,
                custom_payout_dates=(
                    command.forecast_terms.custom_payout_dates
                ),
                accrual_starts_on=(
                    command.forecast_terms.interest_accrual_starts_on
                ),
            ),
            partial(self._create_funded_term_deposit_locked, command),
        )

    @transaction.atomic
    def _create_funded_term_deposit_locked(
        self,
        command: FundDepositCommand,
    ) -> Deposit:
        """Fund a new term deposit by transferring from an owned source account.

        Atomically decreases the source account balance and increases the
        deposit account balance, preserving total assets in the currency.
        Records an immutable funding event.

        Args:
            command: Funding details including source account, amount,
                and agreement parameters.

        Returns:
            The created Deposit.

        Raises:
            ValidationError: If the source account is invalid, in a different
                currency, has insufficient funds, or the amount is not positive.
        """
        self._validate_agreement(
            opened_on=command.opened_on,
            matures_on=command.matures_on,
            annual_rate=command.annual_rate,
            balance=command.amount,
        )
        if command.amount <= 0:
            raise ValidationError(
                _('Сумма финансирования должна быть больше нуля.'),
            )
        source_account = self.account_repository.get_by_id_and_user(
            command.source_account_id,
            command.user,
        )
        if source_account is None:
            raise ValidationError(_('Исходный счёт не найден или недоступен.'))
        if source_account.currency != command.currency:
            raise ValidationError(
                _('Исходный счёт должен быть в валюте вклада.'),
            )

        self._validate_forecast_terms(
            opened_on=command.opened_on,
            matures_on=command.matures_on,
            forecast_terms=command.forecast_terms,
        )
        deposit = self._create_agreement(
            command=command,
            balance=Decimal(),
        )
        locked_accounts = self.balance_service.apply_account_deltas(
            {
                source_account.pk: -command.amount,
                deposit.account.pk: command.amount,
            },
        )
        funding_event = self.deposit_repository.create_principal_event(
            deposit=deposit,
            type=DepositPrincipalEvent.Type.FUNDING,
            amount=command.amount,
            effective_on=command.opened_on,
            source_account=locked_accounts[source_account.pk],
        )
        self._record_principal_transfer(
            user=command.user,
            event=funding_event,
            from_account=locked_accounts[source_account.pk],
            to_account=deposit.account,
            occurred_on=command.opened_on,
        )
        self._recalculate_forecast_for_term(deposit.current_term)
        return deposit

    def correct_payout_schedule(
        self,
        command: CorrectPayoutScheduleCommand,
    ) -> CorrectPayoutScheduleResult:
        return self._run_prepared(
            partial(self._prepare_calendar_for_correction, command),
            partial(self._correct_payout_schedule_locked, command),
        )

    def _prepare_calendar_for_correction(
        self,
        command: CorrectPayoutScheduleCommand,
    ) -> None:
        term = self.deposit_repository.get_term_for_preparation(
            command.term_id,
            command.user,
        )
        if term is None:
            return
        self._prepare_calendar_schedule(
            term,
            _corrected_accrual_start(command, term),
            command.payout_schedule_kind,
        )

    @transaction.atomic
    def _correct_payout_schedule_locked(
        self,
        command: CorrectPayoutScheduleCommand,
    ) -> CorrectPayoutScheduleResult:
        """Correct an active term's payout schedule/destination in place.

        Points at an already existing DepositTerm — no new term is created
        (RenewDepositCommand is not applicable to an active, unfinished
        term) and no confirmed events are touched, since those are
        protected by ADR-0002 independently of `payout_schedule_kind`
        (see ADR-0008). Only unconfirmed forecast rows are recalculated
        afterwards; if the new schedule can't be forecast yet (e.g. CUSTOM
        without configured payout dates), the correction itself still
        succeeds — the result reports the recalculation as failed so the
        caller can tell the user the forecast is stale.

        Args:
            command: Term identifier and the corrected schedule fields.

        Returns:
            The updated DepositTerm and whether the forecast recalculation
            succeeded.

        Raises:
            ValidationError: If the term is not found or not owned by the
                user, or the term is not active.
        """
        try:
            term = self.deposit_repository.get_term_for_forecast_write(
                command.term_id,
                command.user,
            )
        except DepositTerm.DoesNotExist as error:
            raise ValidationError(
                _('Срок не найден или недоступен.'),
            ) from error
        self._require_prepared_schedule(
            term,
            _corrected_accrual_start(command, term),
            command.payout_schedule_kind,
        )
        if term.state != DepositTerm.State.ACTIVE:
            raise ValidationError(
                _(
                    'Исправление расписания выплат доступно только для '
                    'активного срока.',
                ),
            )
        previous_schedule_kind = term.payout_schedule_kind
        previous_destination = term.interest_payout_destination
        previous_accrual_start = term.interest_accrual_starts_on
        update_accrual_start = command.interest_accrual_starts_on is not UNSET
        new_accrual_start: date | None = None
        if update_accrual_start:
            new_accrual_start = (
                None
                if command.interest_accrual_starts_on is UNSET
                else command.interest_accrual_starts_on
            )
            if new_accrual_start is not None and not (
                term.opened_on <= new_accrual_start < term.matures_on
            ):
                raise ValidationError(
                    _(
                        'Дата начала начисления процентов должна быть не '
                        'раньше даты открытия и раньше даты окончания вклада.',
                    ),
                )
            if (
                command.payout_schedule_kind
                == DepositTerm.PayoutScheduleKind.CUSTOM
            ):
                effective_start = new_accrual_start or term.opened_on
                existing_payout_dates = term.payout_schedule_dates.values_list(
                    'payout_on',
                    flat=True,
                )
                if any(
                    not effective_start < payout_on <= term.matures_on
                    for payout_on in existing_payout_dates
                ):
                    raise ValidationError(
                        _('Дата выплаты должна попадать в срок начисления.'),
                    )
        self.deposit_repository.update_term_schedule(
            term.pk,
            payout_schedule_kind=command.payout_schedule_kind,
            interest_payout_destination=(command.interest_payout_destination),
            interest_accrual_starts_on=new_accrual_start,
            update_accrual_starts_on=update_accrual_start,
        )
        term.payout_schedule_kind = command.payout_schedule_kind
        term.interest_payout_destination = command.interest_payout_destination
        if update_accrual_start:
            term.interest_accrual_starts_on = new_accrual_start
        forecast_recalculated = True
        try:
            self._recalculate_forecast_for_term(term)
        except ValidationError:
            forecast_recalculated = False
        audit_parts = [
            str(
                _(
                    'Расписание выплат: {old_schedule} → {new_schedule}. '
                    'Получатель процентов: {old_destination} → '
                    '{new_destination}.',
                ).format(
                    old_schedule=DepositTerm.PayoutScheduleKind(
                        previous_schedule_kind,
                    ).label,
                    new_schedule=DepositTerm.PayoutScheduleKind(
                        command.payout_schedule_kind,
                    ).label,
                    old_destination=InterestPayoutDestination(
                        previous_destination,
                    ).label,
                    new_destination=InterestPayoutDestination(
                        command.interest_payout_destination,
                    ).label,
                ),
            ),
        ]
        if update_accrual_start and new_accrual_start != previous_accrual_start:
            audit_parts.append(
                str(
                    _('Начало начисления: {old_start} → {new_start}.').format(
                        old_start=(
                            date_format(previous_accrual_start, 'd.m.Y')
                            if previous_accrual_start is not None
                            else _('дата открытия')
                        ),
                        new_start=(
                            date_format(new_accrual_start, 'd.m.Y')
                            if new_accrual_start is not None
                            else _('дата открытия')
                        ),
                    ),
                ),
            )
        self._create_audit(
            deposit=term.deposit,
            event_type=DepositAuditEvent.Type.SCHEDULE_CORRECTION,
            description=' '.join(audit_parts),
        )
        return CorrectPayoutScheduleResult(
            term=term,
            forecast_recalculated=forecast_recalculated,
        )

    def create_term_deposit(self, command: CreateDepositCommand) -> Deposit:
        return self._run_prepared(
            partial(
                self._prepare_calendar_dates,
                command.opened_on,
                command.matures_on,
                command.forecast_terms.business_day_convention,
                command.forecast_terms.payout_schedule_kind,
                custom_payout_dates=(
                    command.forecast_terms.custom_payout_dates
                ),
                accrual_starts_on=(
                    command.forecast_terms.interest_accrual_starts_on
                ),
            ),
            partial(self._create_term_deposit_locked, command),
        )

    @transaction.atomic
    def _create_term_deposit_locked(
        self,
        command: CreateDepositCommand,
    ) -> Deposit:
        self._validate_agreement(
            opened_on=command.opened_on,
            matures_on=command.matures_on,
            annual_rate=command.annual_rate,
            balance=command.balance,
        )
        self._validate_forecast_terms(
            opened_on=command.opened_on,
            matures_on=command.matures_on,
            forecast_terms=command.forecast_terms,
        )
        deposit = self._create_agreement(
            command=command,
            balance=command.balance,
        )
        self.deposit_repository.create_principal_event(
            deposit=deposit,
            type=DepositPrincipalEvent.Type.OPENING_POSITION,
            amount=command.balance,
            effective_on=command.opened_on,
            source_account=None,
        )
        self._recalculate_forecast_for_term(deposit.current_term)
        return deposit

    @staticmethod
    def _validate_no_rate_period_overlap(
        existing_periods: list[DepositRatePeriod],
        new_starts_on: 'date',
        new_ends_on: 'date',
    ) -> None:
        """Ensure a new rate period does not overlap any existing one.

        Two periods [a, b] and [c, d] overlap when a <= d and c <= b,
        i.e. neither is completely before the other.

        Args:
            existing_periods: Already-persisted rate periods for the term.
            new_starts_on: Start date of the proposed new period.
            new_ends_on: End date of the proposed new period.

        Raises:
            ValidationError: If any existing period overlaps with the
                proposed interval.
        """
        for period in existing_periods:
            if (
                period.starts_on <= new_ends_on
                and new_starts_on <= period.ends_on
            ):
                raise ValidationError(
                    _(
                        'Новый период ставки ({new_starts} – {new_ends}) '
                        'пересекается с существующим периодом '
                        '({existing_starts} – {existing_ends}).',
                    ).format(
                        new_starts=new_starts_on,
                        new_ends=new_ends_on,
                        existing_starts=period.starts_on,
                        existing_ends=period.ends_on,
                    ),
                )

    def _validate_agreement(
        self,
        *,
        opened_on: date,
        matures_on: date,
        annual_rate: Decimal,
        balance: Decimal,
    ) -> None:
        """Validate common deposit agreement parameters.

        Args:
            opened_on: Date the deposit was opened.
            matures_on: Date the deposit matures.
            annual_rate: Annual interest rate (must be positive).
            balance: Initial balance (must be non-negative).

        Raises:
            ValidationError: If any parameter is invalid.
        """
        if matures_on <= opened_on:
            raise ValidationError(
                _('Дата окончания вклада должна быть позже даты открытия.'),
            )
        if annual_rate <= 0:
            raise ValidationError(_('Годовая ставка должна быть больше нуля.'))
        if balance < 0:
            raise ValidationError(
                _('Остаток вклада не может быть отрицательным.'),
            )

    @staticmethod
    def _validate_forecast_terms(
        *,
        opened_on: date,
        matures_on: date,
        forecast_terms: ForecastTerms,
    ) -> None:
        """Validate a payout schedule before any financial row is created."""
        schedule = DepositTerm.PayoutScheduleKind(
            forecast_terms.payout_schedule_kind,
        )
        accrual_start = forecast_terms.interest_accrual_starts_on or opened_on
        if accrual_start >= matures_on:
            raise ValidationError(
                _(
                    'Дата начала начисления процентов должна быть раньше '
                    'даты окончания вклада.',
                ),
            )
        if schedule != DepositTerm.PayoutScheduleKind.CUSTOM:
            if (
                schedule
                in {
                    DepositTerm.PayoutScheduleKind.MONTHLY,
                    DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY,
                }
                and matures_on.year > accrual_start.year + MAX_ACCRUAL_YEARS
            ):
                raise ValidationError(
                    _(
                        'Срок вклада не может превышать {years} лет.',
                    ).format(years=MAX_ACCRUAL_YEARS),
                )
            return
        custom_dates = forecast_terms.custom_payout_dates
        if not custom_dates:
            raise ValidationError(
                _(
                    'Для индивидуального расписания укажите хотя бы одну '
                    'дату выплаты.',
                ),
            )
        if len(custom_dates) != len(set(custom_dates)):
            raise ValidationError(
                _('Даты индивидуального расписания не должны повторяться.'),
            )
        if any(
            not accrual_start < payout_on <= matures_on
            for payout_on in custom_dates
        ):
            raise ValidationError(
                _('Дата выплаты должна попадать в срок начисления.'),
            )

    def _resolve_bank(self, bank: 'Bank | str') -> Bank:
        """Resolve a bank code or instance to a Bank instance."""
        if isinstance(bank, Bank):
            return bank
        return Bank.objects.get(code=bank)

    def _create_agreement(
        self,
        *,
        command: (
            CreateDepositCommand
            | FundDepositCommand
            | OpenExistingDepositCommand
        ),
        balance: Decimal,
    ) -> Deposit:
        """Create the deposit agreement: account, term, and rate period.

        Args:
            command: Deposit command carrying user, name, bank, currency,
                dates, and rate.
            balance: Starting balance for the deposit account.

        Returns:
            The persisted Deposit with associated account, term, and rate.
        """
        bank_instance = self._resolve_bank(command.bank)
        account = self.account_repository.create_deposit_account(
            user=command.user,
            name_account=command.name,
            bank=bank_instance,
            currency=command.currency,
            balance=balance,
        )
        deposit = self.deposit_repository.create_deposit(
            account=account,
            name=command.name,
            bank=bank_instance,
        )
        term = self.deposit_repository.create_term(
            deposit=deposit,
            opened_on=command.opened_on,
            matures_on=command.matures_on,
            is_current=True,
            rate_kind=command.rate_kind,
            **self._forecast_term_kwargs(command.forecast_terms),
            **self._withdrawal_term_kwargs(command.withdrawal_terms),
            **self._top_up_term_kwargs(command.top_up_terms),
            **self._early_closure_term_kwargs(command.early_closure_terms),
        )
        self.deposit_repository.create_rate_period(
            term=term,
            starts_on=command.opened_on,
            ends_on=command.matures_on,
            annual_rate=command.annual_rate,
        )
        self._create_custom_schedule_dates(term, command.forecast_terms)
        return deposit

    def _forecast_term_kwargs(
        self,
        forecast_terms: ForecastTerms,
    ) -> dict[str, object]:
        return {
            'day_count_convention': forecast_terms.day_count_convention,
            'accrual_start_included': forecast_terms.accrual_start_included,
            'accrual_end_included': forecast_terms.accrual_end_included,
            'payout_schedule_kind': forecast_terms.payout_schedule_kind,
            'business_day_convention': forecast_terms.business_day_convention,
            'interest_payout_destination': (
                forecast_terms.interest_payout_destination
            ),
            'interest_accrual_starts_on': (
                forecast_terms.interest_accrual_starts_on
            ),
        }

    def _withdrawal_term_kwargs(
        self,
        withdrawal_terms: WithdrawalTerms,
    ) -> dict[str, object]:
        return {
            'withdrawal_allowed': withdrawal_terms.withdrawal_allowed,
            'minimum_withdrawal_amount': (
                withdrawal_terms.minimum_withdrawal_amount
            ),
            'maximum_withdrawal_amount': (
                withdrawal_terms.maximum_withdrawal_amount
            ),
            'withdrawal_deadline': withdrawal_terms.withdrawal_deadline,
            'minimum_balance': withdrawal_terms.minimum_balance,
        }

    def _top_up_term_kwargs(
        self,
        top_up_terms: TopUpTerms,
    ) -> dict[str, object]:
        return {
            'top_up_allowed': top_up_terms.top_up_allowed,
            'minimum_top_up_amount': top_up_terms.minimum_top_up_amount,
            'maximum_top_up_amount': top_up_terms.maximum_top_up_amount,
            'top_up_deadline': top_up_terms.top_up_deadline,
            'maximum_balance': top_up_terms.maximum_balance,
        }

    def _early_closure_term_kwargs(
        self,
        terms: EarlyClosureTerms,
    ) -> dict[str, object]:
        return {
            'early_closure_annual_rate': terms.annual_rate,
            'early_closure_recalculation_scope': terms.recalculation_scope,
            'early_closure_withdrawn_amount': terms.withdrawn_amount,
        }

    def _create_custom_schedule_dates(
        self,
        term: DepositTerm,
        forecast_terms: ForecastTerms,
    ) -> None:
        if forecast_terms.payout_schedule_kind != (
            DepositTerm.PayoutScheduleKind.CUSTOM
        ):
            return
        for payout_on in forecast_terms.custom_payout_dates:
            self.deposit_repository.create_payout_schedule_date(
                term=term,
                payout_on=payout_on,
            )

    def renew_matured_deposit(
        self,
        command: RenewDepositCommand,
    ) -> DepositTerm:
        return self._run_prepared(
            partial(
                self._prepare_calendar_dates,
                command.opened_on,
                command.matures_on,
                command.forecast_terms.business_day_convention,
                command.forecast_terms.payout_schedule_kind,
                custom_payout_dates=(
                    command.forecast_terms.custom_payout_dates
                ),
                accrual_starts_on=(
                    command.forecast_terms.interest_accrual_starts_on
                ),
            ),
            partial(self._renew_matured_deposit_locked, command),
        )

    @transaction.atomic
    def _renew_matured_deposit_locked(
        self,
        command: RenewDepositCommand,
    ) -> DepositTerm:
        """Start a new term without moving the deposit's principal."""
        try:
            deposit = self.deposit_repository.get_by_id_and_user_for_update(
                command.deposit_id,
                command.user,
            )
        except Deposit.DoesNotExist as error:
            raise ValidationError(
                _('Вклад не найден или недоступен.'),
            ) from error

        current_term = deposit.current_term
        if not self.is_renewal_available(deposit):
            raise ValidationError(
                _(
                    'Пролонгация доступна только для завершившегося '
                    'вклада с ненулевым остатком.',
                ),
            )
        self._validate_agreement(
            opened_on=command.opened_on,
            matures_on=command.matures_on,
            annual_rate=command.annual_rate,
            balance=deposit.account.balance,
        )
        if command.opened_on <= current_term.matures_on:
            raise ValidationError(
                _('Новый срок должен начинаться после завершённого срока.'),
            )
        if self.deposit_repository.get_overlapping_terms(
            deposit.pk,
            command.opened_on,
            command.matures_on,
        ).exists():
            raise ValidationError(
                _('Новый срок не должен пересекаться с историей вклада.'),
            )
        self._validate_renewal_terms(command)
        self._validate_forecast_terms(
            opened_on=command.opened_on,
            matures_on=command.matures_on,
            forecast_terms=command.forecast_terms,
        )

        self.deposit_repository.mark_term_not_current(current_term.pk)
        new_term = self.deposit_repository.create_term(
            deposit=deposit,
            opened_on=command.opened_on,
            matures_on=command.matures_on,
            is_current=True,
            rate_kind=command.rate_kind,
            **self._forecast_term_kwargs(command.forecast_terms),
            **self._withdrawal_term_kwargs(command.withdrawal_terms),
            **self._top_up_term_kwargs(command.top_up_terms),
            **self._early_closure_term_kwargs(command.early_closure_terms),
        )
        self.deposit_repository.create_rate_period(
            term=new_term,
            starts_on=command.opened_on,
            ends_on=command.matures_on,
            annual_rate=command.annual_rate,
        )
        self._create_custom_schedule_dates(new_term, command.forecast_terms)
        self._recalculate_forecast_for_term(new_term)
        self.deposit_repository.create_renewal_event(
            deposit=deposit,
            previous_term=current_term,
            renewed_term=new_term,
            effective_on=command.opened_on,
        )
        self._create_audit(
            deposit=deposit,
            event_type=DepositAuditEvent.Type.RENEWAL,
            description=(
                _(
                    'Пролонгация вклада: новый срок с {opened} до {matures}.',
                ).format(
                    opened=command.opened_on,
                    matures=command.matures_on,
                )
            ),
        )
        return new_term

    @staticmethod
    def is_renewal_available(deposit: Deposit) -> bool:
        return (
            deposit.current_term.state == DepositTerm.State.MATURED
            and deposit.account.balance > 0
            and not deposit.account.is_archived
        )

    @staticmethod
    def _validate_renewal_terms(command: RenewDepositCommand) -> None:
        for payout_on in command.forecast_terms.custom_payout_dates:
            if not command.opened_on <= payout_on <= command.matures_on:
                raise ValidationError(
                    _('Дата выплаты должна попадать в новый срок вклада.'),
                )
        for deadline in (
            command.withdrawal_terms.withdrawal_deadline,
            command.top_up_terms.top_up_deadline,
        ):
            if deadline is not None and not (
                command.opened_on <= deadline <= command.matures_on
            ):
                raise ValidationError(
                    _('Срок операции должен попадать в новый срок вклада.'),
                )

    def add_floating_rate_period(
        self,
        command: AddFloatingRatePeriodCommand,
    ) -> DepositRatePeriod:
        return self._run_prepared(
            partial(
                self._prepare_calendar_for_term_id,
                command.term_id,
                command.user,
            ),
            partial(self._add_floating_rate_period_locked, command),
        )

    @transaction.atomic
    def _add_floating_rate_period_locked(
        self,
        command: AddFloatingRatePeriodCommand,
    ) -> DepositRatePeriod:
        """Append a new effective-rate period to a floating-rate term.

        The previous period's end date is trimmed to the day before the new
        period's start; earlier periods are never modified. The term's
        forecast is recalculated afterwards (replacing only unconfirmed
        rows) so it reflects the new rate; if the term's payout schedule
        is misconfigured (e.g. custom without dates), the rate change
        still succeeds and the forecast is simply left stale.

        Args:
            command: Term identifier, new period's start date, rate, and a
                free-text note on the reason for the change.

        Returns:
            The newly created DepositRatePeriod.

        Raises:
            ValidationError: If the term is not found or not owned, is not
                floating-rate, has already matured, the rate is not
                positive, the note is blank, starts_on falls outside the
                term's bounds, or starts_on does not come after the last
                recorded period's start date.
        """
        try:
            term = self.deposit_repository.get_term_for_forecast_write(
                command.term_id,
                command.user,
            )
        except DepositTerm.DoesNotExist as error:
            raise ValidationError(
                _('Срок не найден или недоступен.'),
            ) from error
        self._require_prepared_calendar(term)

        if term.rate_kind != DepositTerm.RateKind.FLOATING:
            raise ValidationError(
                _(
                    'Добавлять периоды ставки можно только для '
                    'плавающей ставки.',
                ),
            )
        if term.state in (
            DepositTerm.State.MATURED,
            DepositTerm.State.CLOSED,
        ):
            raise ValidationError(
                _('Срок уже завершён, изменить ставку нельзя.'),
            )
        if command.annual_rate <= 0:
            raise ValidationError(_('Годовая ставка должна быть больше нуля.'))
        if not command.note.strip():
            raise ValidationError(
                _('Укажите пояснение к изменению ставки.'),
            )
        if not (term.opened_on <= command.starts_on <= term.matures_on):
            raise ValidationError(
                _('Дата начала периода должна попадать в срок вклада.'),
            )

        existing_periods = self.deposit_repository.get_rate_periods_for_update(
            term.pk,
        )

        last_period = existing_periods[-1] if existing_periods else None
        if (
            last_period is not None
            and command.starts_on <= last_period.starts_on
        ):
            raise ValidationError(
                _(
                    'Дата начала нового периода должна быть позже даты '
                    'начала последнего периода.',
                ),
            )

        periods_to_check = (
            existing_periods[:-1]
            if last_period is not None
            else existing_periods
        )
        self._validate_no_rate_period_overlap(
            periods_to_check,
            command.starts_on,
            term.matures_on,
        )

        if last_period is not None:
            self.deposit_repository.trim_rate_period_end(
                last_period.pk,
                command.starts_on - timedelta(days=1),
            )

        new_period = self.deposit_repository.create_rate_period(
            term=term,
            starts_on=command.starts_on,
            ends_on=term.matures_on,
            annual_rate=command.annual_rate,
            note=command.note.strip(),
        )
        with contextlib.suppress(ValidationError):
            self._recalculate_forecast_for_term(term)
        return new_period

    def get_user_deposits(self, user: User) -> QuerySet[Deposit]:
        return self.deposit_repository.get_by_user(user)

    def get_readable_deposits(self, user: User) -> QuerySet[Deposit]:
        return self.deposit_repository.get_by_users(
            readable_users(user, 'family'),
        )

    def get_user_deposit_overview(self, user: User) -> DepositOverview:
        deposits = tuple(self.get_user_deposits(user))
        active_deposits = tuple(
            deposit
            for deposit in deposits
            if deposit.account.archived_at is None
        )
        archived_deposits = tuple(
            deposit
            for deposit in deposits
            if deposit.account.archived_at is not None
        )
        active_terms = {
            deposit.account.pk: deposit.current_term
            for deposit in active_deposits
        }
        by_currency: dict[str, dict[str, Decimal]] = {}
        accounts = self.account_repository.get_by_user_with_related(
            user,
        ).filter(
            archived_at__isnull=True,
            type_account__in=constants.ASSET_ACCOUNT_TYPES,
        )
        for account in accounts:
            totals = by_currency.setdefault(
                account.currency,
                {'assets': Decimal(), 'liquidity': Decimal()},
            )
            totals['assets'] += account.balance
            term = active_terms.get(account.pk)
            totals['liquidity'] += (
                term.liquid_amount if term is not None else account.balance
            )
        return DepositOverview(
            active_deposits=active_deposits,
            archived_deposits=archived_deposits,
            by_currency=by_currency,
        )

    def get_user_deposit(self, deposit_id: int, user: User) -> Deposit:
        return self.deposit_repository.get_by_id_and_user(deposit_id, user)

    def get_account_summaries(
        self,
        account_ids: Iterable[int],
    ) -> dict[int, DepositAccountSummary]:
        terms = self.deposit_repository.get_current_terms_for_accounts(
            account_ids,
        )
        today = timezone.localdate()
        summaries: dict[int, DepositAccountSummary] = {}
        for account_id, term in terms.items():
            active_rate = next(
                (
                    rate
                    for rate in term.rate_periods.all()
                    if rate.starts_on <= today <= rate.ends_on
                ),
                None,
            )
            summaries[account_id] = DepositAccountSummary(
                annual_rate=(
                    active_rate.annual_rate if active_rate is not None else None
                ),
                matures_on=term.matures_on,
            )
        return summaries

    def reverse_deposit_event(
        self,
        command: ReverseDepositEventCommand,
    ) -> (
        DepositPrincipalEvent | DepositCapitalizationEvent | DepositRenewalEvent
    ):
        return self._run_prepared(
            partial(
                self._prepare_calendar_for_deposit,
                command.deposit_id,
                command.user,
            ),
            partial(self._reverse_deposit_event_locked, command),
        )

    @transaction.atomic
    def _reverse_deposit_event_locked(
        self,
        command: ReverseDepositEventCommand,
    ) -> (
        DepositPrincipalEvent | DepositCapitalizationEvent | DepositRenewalEvent
    ):
        reason = command.reason.strip()
        if not reason:
            raise ValidationError(_('Укажите причину аннулирования.'))
        if command.event_kind == 'interest':
            reversal_interest = self._reverse_interest_event(
                command,
                reason,
            )
            self._create_audit(
                deposit=reversal_interest.deposit,
                event_type=DepositAuditEvent.Type.CANCELLATION,
                description=(
                    _(
                        'Аннулирование выплаты процентов: {reason}.',
                    ).format(reason=reason)
                ),
            )
            return reversal_interest
        if command.event_kind == 'renewal':
            reversal_renewal = self._reverse_renewal_event(
                command,
                reason,
            )
            self._create_audit(
                deposit=reversal_renewal.deposit,
                event_type=DepositAuditEvent.Type.CANCELLATION,
                description=(
                    _(
                        'Аннулирование пролонгации: {reason}.',
                    ).format(reason=reason)
                ),
            )
            return reversal_renewal
        if command.event_kind != 'principal':
            raise ValidationError(_('Неизвестный тип события вклада.'))
        result = self._reverse_principal_event(command, reason)
        self._create_audit(
            deposit=result.deposit,
            event_type=DepositAuditEvent.Type.CANCELLATION,
            description=str(
                _(
                    'Аннулирование события «{type}»: {reason}.',
                ).format(
                    type=result.get_type_display(),
                    reason=reason,
                ),
            ),
        )
        return result

    def _reverse_principal_event(
        self,
        command: ReverseDepositEventCommand,
        reason: str,
    ) -> DepositPrincipalEvent:
        try:
            event = self.deposit_repository.get_principal_event_for_update(
                command.event_id,
                command.user,
            )
        except DepositPrincipalEvent.DoesNotExist as error:
            raise ValidationError(
                _('Событие вклада не найдено или недоступно.'),
            ) from error
        self._validate_reversal_deposit(event.deposit_id, command.deposit_id)
        self._require_prepared_calendar(event.deposit.current_term)
        self._validate_reversal_source(event)
        self._validate_no_later_deposit_events(
            event.deposit_id,
            event.effective_on,
        )
        if command.reversed_on < event.effective_on:
            raise ValidationError(
                _('Дата аннулирования не может быть раньше даты события.'),
            )

        if event.type in (
            DepositPrincipalEvent.Type.PLANNED_CLOSURE,
            DepositPrincipalEvent.Type.EARLY_CLOSURE,
        ):
            return self._reverse_closure_event(command, event, reason)

        account_deltas: dict[int, Decimal] = {}
        if event.type in (
            DepositPrincipalEvent.Type.FUNDING,
            DepositPrincipalEvent.Type.TOP_UP,
        ):
            if event.source_account_id is None:
                raise ValidationError(_('Исходный счёт события не найден.'))
            account_deltas = {
                event.source_account_id: event.amount,
                event.deposit.account_id: -event.amount,
            }
        elif event.type == DepositPrincipalEvent.Type.WITHDRAWAL:
            if event.destination_account_id is None:
                raise ValidationError(_('Счёт назначения события не найден.'))
            account_deltas = {
                event.deposit.account_id: event.amount,
                event.destination_account_id: -event.amount,
            }
        if account_deltas:
            locked_accounts = self.balance_service.apply_account_deltas(
                account_deltas,
            )
        else:
            locked_accounts = {}

        reversal = self.deposit_repository.create_principal_event(
            deposit=event.deposit,
            type=event.type,
            amount=event.amount,
            effective_on=command.reversed_on,
            posting_on=command.reversed_on if event.posting_on else None,
            destination=event.destination,
            source_account=event.source_account,
            destination_account=event.destination_account,
            exception_reason='',
            reversal_of=event,
            reversal_reason=reason,
        )
        if locked_accounts:
            self._record_principal_reversal_transfer(
                command,
                event,
                reversal,
                locked_accounts,
            )
        with contextlib.suppress(ValidationError):
            self._recalculate_forecast_for_term(
                event.deposit.current_term,
                event.effective_on,
            )
        return reversal

    def _reverse_renewal_event(
        self,
        command: ReverseDepositEventCommand,
        reason: str,
    ) -> DepositRenewalEvent:
        try:
            event = self.deposit_repository.get_renewal_event_for_update(
                command.event_id,
                command.user,
            )
        except DepositRenewalEvent.DoesNotExist as error:
            raise ValidationError(
                _('Событие вклада не найдено или недоступно.'),
            ) from error
        self._validate_reversal_deposit(event.deposit_id, command.deposit_id)
        self._validate_reversal_source(event)
        if (
            event.previous_term.deposit_id != event.deposit_id
            or event.renewed_term.deposit_id != event.deposit_id
            or event.previous_term_id == event.renewed_term_id
        ):
            raise ValidationError(_('История пролонгации вклада повреждена.'))
        if command.reversed_on < event.effective_on:
            raise ValidationError(
                _('Дата аннулирования не может быть раньше даты события.'),
            )
        if not event.renewed_term.is_current:
            raise ValidationError(
                _('Сначала аннулируйте последующие события вклада.'),
            )
        self.deposit_repository.set_current_term(
            event.renewed_term_id,
            is_current=False,
        )
        self.deposit_repository.set_current_term(
            event.previous_term_id,
            is_current=True,
        )
        return self.deposit_repository.create_renewal_event(
            deposit=event.deposit,
            previous_term=event.previous_term,
            renewed_term=event.renewed_term,
            effective_on=command.reversed_on,
            reversal_of=event,
            reversal_reason=reason,
        )

    def _reverse_closure_event(
        self,
        command: ReverseDepositEventCommand,
        event: DepositPrincipalEvent,
        reason: str,
    ) -> DepositPrincipalEvent:
        try:
            interest_event = (
                self.deposit_repository.get_closure_interest_event_for_update(
                    event,
                )
            )
        except DepositCapitalizationEvent.DoesNotExist as error:
            raise ValidationError(
                _('Связанная финальная выплата не найдена.'),
            ) from error
        deposit = event.deposit
        term = deposit.current_term
        self._require_prepared_calendar(term)
        self.account_repository.unarchive(deposit.account_id)
        account_deltas = {deposit.account_id: event.amount}
        if event.destination_account_id is not None:
            account_deltas[event.destination_account_id] = -(
                event.amount + interest_event.net
            )
        self.balance_service.apply_account_deltas(account_deltas)
        principal_reversal = self.deposit_repository.create_principal_event(
            deposit=deposit,
            type=event.type,
            amount=event.amount,
            effective_on=command.reversed_on,
            posting_on=command.reversed_on,
            destination=event.destination,
            source_account=None,
            destination_account=event.destination_account,
            exception_reason='',
            reversal_of=event,
            reversal_reason=reason,
        )
        if event.destination_account is not None:
            self._record_principal_transfer(
                user=command.user,
                event=principal_reversal,
                from_account=event.destination_account,
                to_account=deposit.account,
                occurred_on=command.reversed_on,
            )
        self.deposit_repository.create_capitalization_event(
            deposit=deposit,
            forecast=interest_event.forecast,
            destination=interest_event.destination,
            destination_account=interest_event.destination_account,
            gross=interest_event.gross,
            withholding=interest_event.withholding,
            net=interest_event.net,
            posting_on=command.reversed_on,
            value_on=command.reversed_on,
            reason=interest_event.reason,
            is_final=True,
            prior_interest_adjustment=(
                interest_event.prior_interest_adjustment
            ),
            reversal_of=interest_event,
            reversal_reason=reason,
        )
        if interest_event.forecast_id is not None:
            self.deposit_repository.unconfirm_forecast(
                interest_event.forecast_id,
            )
            self.deposit_repository.detach_forecast(interest_event.pk)
        self.deposit_repository.reopen_term(term.pk)
        reopened_term = self.deposit_repository.get_term_for_forecast_write(
            term.pk,
            command.user,
        )
        with contextlib.suppress(ValidationError):
            self._recalculate_forecast_for_term(
                reopened_term,
                interest_event.value_on,
            )
        transaction.on_commit(
            lambda: invalidate_user_detailed_statistics_cache(command.user.pk),
        )
        return principal_reversal

    def _reverse_interest_event(
        self,
        command: ReverseDepositEventCommand,
        reason: str,
    ) -> DepositCapitalizationEvent:
        try:
            event = self.deposit_repository.get_interest_event_for_update(
                command.event_id,
                command.user,
            )
        except DepositCapitalizationEvent.DoesNotExist as error:
            raise ValidationError(
                _('Событие вклада не найдено или недоступно.'),
            ) from error
        self._validate_reversal_deposit(event.deposit_id, command.deposit_id)
        self._require_prepared_calendar(event.deposit.current_term)
        self._validate_reversal_source(event)
        if event.is_final:
            raise ValidationError(
                _(
                    'Финальную выплату при закрытии аннулируйте через '
                    'аннулирование закрытия вклада.',
                ),
            )
        if command.reversed_on < event.posting_on:
            raise ValidationError(
                _('Дата аннулирования не может быть раньше даты события.'),
            )

        account_id: int | None = None
        if event.destination == event.Destination.CAPITALIZATION:
            account_id = event.deposit.account_id
        elif event.destination_account_id is not None:
            account_id = event.destination_account_id
        if account_id is not None and event.net:
            self.balance_service.apply_account_deltas(
                {account_id: -event.net},
            )

        reversal = self.deposit_repository.create_capitalization_event(
            deposit=event.deposit,
            forecast=event.forecast,
            destination=event.destination,
            destination_account=event.destination_account,
            gross=event.gross,
            withholding=event.withholding,
            net=event.net,
            posting_on=command.reversed_on,
            value_on=command.reversed_on,
            reason=event.reason,
            is_final=event.is_final,
            prior_interest_adjustment=event.prior_interest_adjustment,
            reversal_of=event,
            reversal_reason=reason,
        )
        if event.forecast_id is not None:
            self.deposit_repository.unconfirm_forecast(event.forecast_id)
            self.deposit_repository.detach_forecast(event.pk)
        term = self.deposit_repository.get_term_for_forecast_write(
            event.deposit.current_term.pk,
            command.user,
        )
        recalc_from = None if event.forecast_id is not None else event.value_on
        with contextlib.suppress(ValidationError):
            self._recalculate_forecast_for_term(term, recalc_from)
        transaction.on_commit(
            lambda: invalidate_user_detailed_statistics_cache(command.user.pk),
        )
        return reversal

    @staticmethod
    def _validate_reversal_source(
        event: (
            DepositPrincipalEvent
            | DepositCapitalizationEvent
            | DepositRenewalEvent
        ),
    ) -> None:
        if event.reversal_of_id is not None:
            raise ValidationError(
                _('Компенсирующее событие нельзя аннулировать.'),
            )
        if hasattr(event, 'reversal'):
            raise ValidationError(_('Событие вклада уже аннулировано.'))

    @staticmethod
    def _validate_reversal_deposit(
        event_deposit_id: int,
        command_deposit_id: int,
    ) -> None:
        if event_deposit_id != command_deposit_id:
            raise ValidationError(
                _('Событие не принадлежит указанному вкладу.'),
            )

    @staticmethod
    def _validate_no_later_deposit_events(
        deposit_id: int,
        effective_on: date,
    ) -> None:
        """Ensure no later unreversed event of the deposit exists.

        Principal events are attached to the deposit rather than to a
        single term, so this checks across all of the deposit's terms —
        symmetric to the existing check for renewal reversal.
        """
        has_later_principal = DepositPrincipalEvent.objects.filter(
            deposit_id=deposit_id,
            effective_on__gt=effective_on,
            reversal_of__isnull=True,
            reversal__isnull=True,
        ).exists()
        has_later_interest = DepositCapitalizationEvent.objects.filter(
            deposit_id=deposit_id,
            value_on__gt=effective_on,
            reversal_of__isnull=True,
            reversal__isnull=True,
        ).exists()
        has_later_renewal = DepositRenewalEvent.objects.filter(
            deposit_id=deposit_id,
            effective_on__gt=effective_on,
            reversal_of__isnull=True,
            reversal__isnull=True,
        ).exists()
        if has_later_principal or has_later_interest or has_later_renewal:
            raise ValidationError(
                _('Сначала аннулируйте более поздние события вклада.'),
            )

    def _record_principal_transfer(
        self,
        *,
        user: User,
        event: DepositPrincipalEvent,
        from_account: Account,
        to_account: Account,
        occurred_on: date,
    ) -> None:
        """Record the account-to-account movement of a principal event.

        The log links back to its event, so the event is not published
        again as a standalone balance movement.
        """
        self.transfer_money_log_repository.create_log(
            user=user,
            from_account=from_account,
            to_account=to_account,
            amount=event.amount,
            exchange_date=datetime.combine(
                occurred_on,
                datetime.min.time(),
                tzinfo=UTC,
            ),
            notes=(
                constants.DEPOSIT_PRINCIPAL_REVERSAL_TRANSFER_NOTE
                if event.reversal_of_id
                else _PRINCIPAL_TRANSFER_NOTES[event.type]
            ),
            deposit_principal_event=event,
        )

    def _record_principal_reversal_transfer(
        self,
        command: ReverseDepositEventCommand,
        original: DepositPrincipalEvent,
        reversal: DepositPrincipalEvent,
        accounts: dict[int, Account],
    ) -> None:
        deposit_account_id = original.deposit.account_id
        if original.type in (
            DepositPrincipalEvent.Type.FUNDING,
            DepositPrincipalEvent.Type.TOP_UP,
        ):
            from_account_id: int | None = deposit_account_id
            to_account_id = original.source_account_id
        elif original.destination_account_id is not None:
            from_account_id = original.destination_account_id
            to_account_id = deposit_account_id
        else:
            return
        if from_account_id not in accounts or to_account_id not in accounts:
            return
        self._record_principal_transfer(
            user=command.user,
            event=reversal,
            from_account=accounts[from_account_id],
            to_account=accounts[to_account_id],
            occurred_on=command.reversed_on,
        )

    @staticmethod
    def _signed_principal_amount(event: DepositPrincipalEvent) -> Decimal:
        is_outflow = event.type in (
            DepositPrincipalEvent.Type.WITHDRAWAL,
            DepositPrincipalEvent.Type.PLANNED_CLOSURE,
            DepositPrincipalEvent.Type.EARLY_CLOSURE,
        )
        amount = -event.amount if is_outflow else event.amount
        return -amount if event.reversal_of_id else amount

    def withdraw_deposit_principal(
        self,
        command: WithdrawDepositCommand,
    ) -> DepositPrincipalEvent:
        return self._run_prepared(
            partial(
                self._prepare_calendar_for_deposit,
                command.deposit_id,
                command.user,
            ),
            partial(self._withdraw_deposit_principal_locked, command),
        )

    @transaction.atomic
    def _withdraw_deposit_principal_locked(
        self,
        command: WithdrawDepositCommand,
    ) -> DepositPrincipalEvent:
        try:
            deposit = self.deposit_repository.get_by_id_and_user_for_update(
                command.deposit_id,
                command.user,
            )
        except Deposit.DoesNotExist as error:
            raise ValidationError(
                _('Вклад не найден или недоступен.'),
            ) from error
        self._require_prepared_calendar(deposit.current_term)
        destination = self.account_repository.get_by_id_and_user(
            command.destination_account_id,
            command.user,
        )
        if destination is None:
            raise ValidationError(
                _('Счёт назначения не найден или недоступен.'),
            )
        if destination.is_archived:
            raise ValidationError(_('Счёт назначения находится в архиве.'))
        if destination.is_deposit:
            raise ValidationError(
                _('Средства можно вывести только на обычный счёт.'),
            )
        if destination.currency != deposit.account.currency:
            raise ValidationError(
                _('Счёт назначения должен быть в валюте вклада.'),
            )
        if command.amount <= 0:
            raise ValidationError(_('Сумма снятия должна быть больше нуля.'))
        term = deposit.current_term
        if term.state == DepositTerm.State.CLOSED:
            raise ValidationError(_('Закрытый вклад недоступен для операций.'))

        if command.external_id:
            existing = self._check_principal_idempotency(
                deposit_id=deposit.pk,
                external_id=command.external_id,
                event_type=DepositPrincipalEvent.Type.WITHDRAWAL,
                amount=command.amount,
                effective_on=command.effective_on,
            )
            if existing is not None:
                return existing

        exception_reason = command.exception_reason.strip()
        if not exception_reason:
            self._validate_withdrawal_terms(
                term,
                command.amount,
                command.effective_on,
            )
        locked_accounts = self.balance_service.apply_account_deltas(
            {
                deposit.account.pk: -command.amount,
                destination.pk: command.amount,
            },
        )
        source = locked_accounts[deposit.account.pk]
        self._validate_withdrawal_balance(
            source.balance,
            term,
            exception_reason,
        )
        event = self.deposit_repository.create_principal_event(
            deposit=deposit,
            type=DepositPrincipalEvent.Type.WITHDRAWAL,
            amount=command.amount,
            effective_on=command.effective_on,
            source_account=None,
            destination_account=locked_accounts[destination.pk],
            exception_reason=exception_reason,
            external_id=command.external_id,
        )
        self._record_principal_transfer(
            user=command.user,
            event=event,
            from_account=source,
            to_account=locked_accounts[destination.pk],
            occurred_on=command.effective_on,
        )
        self._recalculate_forecast_for_term(term, command.effective_on)
        if exception_reason:
            self._create_audit(
                deposit=deposit,
                event_type=DepositAuditEvent.Type.EXCLUSION,
                description=exception_reason,
            )
        return event

    def top_up_deposit_principal(
        self,
        command: TopUpDepositCommand,
    ) -> DepositPrincipalEvent:
        return self._run_prepared(
            partial(
                self._prepare_calendar_for_deposit,
                command.deposit_id,
                command.user,
            ),
            partial(self._top_up_deposit_principal_locked, command),
        )

    @transaction.atomic
    def _top_up_deposit_principal_locked(
        self,
        command: TopUpDepositCommand,
    ) -> DepositPrincipalEvent:
        try:
            deposit = self.deposit_repository.get_by_id_and_user_for_update(
                command.deposit_id,
                command.user,
            )
        except Deposit.DoesNotExist as error:
            raise ValidationError(
                _('Вклад не найден или недоступен.'),
            ) from error
        self._require_prepared_calendar(deposit.current_term)
        source = self.account_repository.get_by_id_and_user(
            command.source_account_id,
            command.user,
        )
        if source is None or source.is_deposit or source.is_archived:
            raise ValidationError(_('Исходный счёт не найден или недоступен.'))
        if source.currency != deposit.account.currency:
            raise ValidationError(
                _('Исходный счёт должен быть в валюте вклада.'),
            )
        if command.amount <= 0:
            raise ValidationError(
                _('Сумма пополнения должна быть больше нуля.'),
            )
        term = deposit.current_term
        if term.state == DepositTerm.State.CLOSED:
            raise ValidationError(_('Закрытый вклад недоступен для операций.'))

        if command.external_id:
            existing = self._check_principal_idempotency(
                deposit_id=deposit.pk,
                external_id=command.external_id,
                event_type=DepositPrincipalEvent.Type.TOP_UP,
                amount=command.amount,
                effective_on=command.effective_on,
            )
            if existing is not None:
                return existing

        account_ids = {source.pk, deposit.account.pk}
        locked_accounts = self.account_repository.get_by_ids_for_update(
            account_ids,
        )
        if len(locked_accounts) != len(account_ids):
            raise ValidationError(_('Счёт не найден или недоступен.'))
        source = locked_accounts[source.pk]
        deposit_account = locked_accounts[deposit.account.pk]
        if not term.opened_on <= command.effective_on <= term.matures_on:
            raise ValidationError(
                _('Дата пополнения должна попадать в срок вклада.'),
            )
        exception_reason = command.exception_reason.strip()
        if not exception_reason:
            self._validate_top_up_terms(
                term,
                command.amount,
                command.effective_on,
                deposit_account.balance,
            )
        locked_accounts = self.balance_service.apply_account_deltas(
            {
                source.pk: -command.amount,
                deposit.account.pk: command.amount,
            },
        )
        event = self.deposit_repository.create_principal_event(
            deposit=deposit,
            type=DepositPrincipalEvent.Type.TOP_UP,
            amount=command.amount,
            effective_on=command.effective_on,
            source_account=locked_accounts[source.pk],
            exception_reason=exception_reason,
            external_id=command.external_id,
        )
        self._record_principal_transfer(
            user=command.user,
            event=event,
            from_account=locked_accounts[source.pk],
            to_account=deposit_account,
            occurred_on=command.effective_on,
        )
        self._recalculate_forecast_for_term(term, command.effective_on)
        if exception_reason:
            self._create_audit(
                deposit=deposit,
                event_type=DepositAuditEvent.Type.EXCLUSION,
                description=exception_reason,
            )
        return event

    def capitalize_interest(
        self,
        command: CapitalizeInterestCommand,
    ) -> DepositCapitalizationEvent:
        return self.confirm_interest_payment(command)

    def confirm_interest_payment(
        self,
        command: ConfirmInterestPaymentCommand,
    ) -> DepositCapitalizationEvent:
        return self._run_prepared(
            partial(
                self._prepare_calendar_for_deposit,
                command.deposit_id,
                command.user,
            ),
            partial(self._confirm_interest_payment_locked, command),
        )

    @transaction.atomic
    def _confirm_interest_payment_locked(
        self,
        command: ConfirmInterestPaymentCommand,
    ) -> DepositCapitalizationEvent:
        try:
            deposit = self.deposit_repository.get_by_id_and_user_for_update(
                command.deposit_id,
                command.user,
            )
        except Deposit.DoesNotExist as error:
            raise ValidationError(
                _('Вклад не найден или недоступен.'),
            ) from error
        self._require_prepared_calendar(deposit.current_term)

        if deposit.current_term.state == DepositTerm.State.CLOSED:
            raise ValidationError(_('Закрытый вклад недоступен для операций.'))

        if command.external_id:
            existing = self._check_capitalization_idempotency(
                deposit_id=deposit.pk,
                external_id=command.external_id,
                gross=command.gross,
                withholding=command.withholding,
                net=command.net,
                posting_on=command.posting_on,
                value_on=command.value_on,
            )
            if existing is not None:
                return existing

        self._validate_capitalization_amounts(
            command,
            money_precision=deposit.current_term.money_precision,
        )
        forecast = self._resolve_capitalization_forecast(
            deposit,
            command,
        )
        destination_account = self._resolve_interest_destination(
            deposit,
            command,
        )
        account_deltas: dict[int, Decimal] = {}
        if (
            command.destination
            == DepositCapitalizationEvent.Destination.CAPITALIZATION
        ):
            account_deltas[deposit.account.pk] = command.net
        elif destination_account is not None:
            account_deltas[destination_account.pk] = command.net
        if account_deltas:
            self.balance_service.apply_account_deltas(account_deltas)
        event = self.deposit_repository.create_capitalization_event(
            deposit=deposit,
            forecast=forecast,
            gross=command.gross,
            withholding=command.withholding,
            net=command.net,
            posting_on=command.posting_on,
            value_on=command.value_on,
            reason=command.reason.strip(),
            destination=command.destination,
            destination_account=destination_account,
            external_id=command.external_id,
        )
        if forecast is not None:
            self.deposit_repository.confirm_forecast(
                forecast.pk,
                paid_day_bounds(
                    deposit.current_term,
                    period_starts_on=forecast.period_starts_on,
                    period_ends_on=forecast.period_ends_on,
                ),
            )
        transaction.on_commit(
            lambda: invalidate_user_detailed_statistics_cache(command.user.pk),
        )
        self._create_audit(
            deposit=deposit,
            event_type=DepositAuditEvent.Type.CONFIRMATION,
            description=(
                _('Выплата процентов: {net} (нетто).').format(
                    net=command.net,
                )
            ),
        )
        if (
            command.destination
            == DepositCapitalizationEvent.Destination.CAPITALIZATION
        ):
            with contextlib.suppress(ValidationError):
                self._recalculate_forecast_for_term(
                    deposit.current_term,
                    command.value_on,
                )
        return event

    def forecast_early_closure(
        self,
        command: ForecastEarlyClosureCommand,
    ) -> ForecastEarlyClosureResult:
        try:
            deposit = self.deposit_repository.get_by_id_and_user(
                command.deposit_id,
                command.user,
            )
        except Deposit.DoesNotExist as error:
            raise ValidationError(
                _('Вклад не найден или недоступен.'),
            ) from error
        term = deposit.current_term
        if term.state != DepositTerm.State.ACTIVE:
            raise ValidationError(
                _('Досрочное закрытие доступно только для активного вклада.'),
            )
        if not term.opened_on <= command.closure_on < term.matures_on:
            raise ValidationError(
                _('Дата досрочного закрытия должна попадать в срок вклада.'),
            )
        scope = EarlyClosureRecalculationScope(
            term.early_closure_recalculation_scope,
        )
        if (
            scope == EarlyClosureRecalculationScope.UNSUPPORTED
            or term.early_closure_annual_rate is None
        ):
            return ForecastEarlyClosureResult(
                principal=deposit.account.balance,
                gross=None,
                recalculation_scope=scope,
                is_uncertain=True,
                uncertainty_reason=str(
                    _('Формула банка не поддерживается.'),
                ),
            )
        current_period_opened_on = term.accrual_date
        previous_payment = self.deposit_repository.get_latest_interest_event(
            deposit.pk,
            term,
            command.closure_on,
        )
        if previous_payment is not None:
            current_period_opened_on = previous_payment.value_on
        forecast = forecast_early_closure(
            scope=scope,
            closure_on=command.closure_on,
            term_opened_on=term.accrual_date,
            current_period_opened_on=current_period_opened_on,
            principal=deposit.account.balance,
            withdrawn_amount=(
                term.early_closure_withdrawn_amount or deposit.account.balance
            ),
            annual_rate=term.early_closure_annual_rate,
            day_count_convention=DepositTerm.DayCountConvention(
                term.day_count_convention,
            ),
            accrual_start_included=term.accrual_start_included,
            accrual_end_included=term.accrual_end_included,
        )
        return ForecastEarlyClosureResult(
            principal=deposit.account.balance,
            gross=(
                None
                if forecast.gross is None
                else round_to_money(
                    forecast.gross,
                    precision=term.money_precision,
                    rounding=term.rounding_rule,
                )
            ),
            recalculation_scope=forecast.scope,
            is_uncertain=forecast.is_uncertain,
            uncertainty_reason=forecast.uncertainty_reason,
        )

    @transaction.atomic
    def close_deposit_early(
        self,
        command: CloseDepositEarlyCommand,
    ) -> CloseMaturedDepositResult:
        try:
            deposit = self.deposit_repository.get_by_id_and_user_for_update(
                command.deposit_id,
                command.user,
            )
        except Deposit.DoesNotExist as error:
            raise ValidationError(
                _('Вклад не найден или недоступен.'),
            ) from error
        term = deposit.current_term
        self._validate_early_closure(term, command)
        destination_account = self._resolve_closure_destination(
            deposit,
            command,
        )
        account_ids = {deposit.account.pk}
        if destination_account is not None:
            account_ids.add(destination_account.pk)
        closure_accounts = self.account_repository.get_by_ids_for_update(
            account_ids,
        )
        if len(closure_accounts) != len(account_ids):
            raise ValidationError(_('Счёт закрытия не найден или недоступен.'))
        deposit.account = closure_accounts[deposit.account.pk]
        if command.principal != deposit.account.balance:
            raise ValidationError(
                _('Возвращаемое тело должно совпадать с остатком вклада.'),
            )
        self._validate_closure_interest_amounts(
            command,
            money_precision=term.money_precision,
        )
        self._validate_early_closure_adjustment(command, term)

        account_deltas = {deposit.account.pk: -command.principal}
        if destination_account is not None:
            destination_account = closure_accounts[destination_account.pk]
            account_deltas[destination_account.pk] = (
                command.principal + command.net
            )
        locked_accounts = self.balance_service.apply_account_deltas(
            account_deltas,
        )
        closed_account = locked_accounts.get(
            deposit.account.pk,
            closure_accounts[deposit.account.pk],
        )
        if closed_account.balance != 0:
            raise ValidationError(
                _('После закрытия остаток счёта вклада должен быть нулевым.'),
            )
        principal_event = self.deposit_repository.create_principal_event(
            deposit=deposit,
            type=DepositPrincipalEvent.Type.EARLY_CLOSURE,
            amount=command.principal,
            posting_on=command.posting_on,
            effective_on=command.value_on,
            source_account=None,
            destination=command.destination,
            destination_account=destination_account,
            exception_reason=command.closure_reason.strip(),
            external_id=command.external_id,
        )
        if destination_account is not None:
            self._record_principal_transfer(
                user=command.user,
                event=principal_event,
                from_account=closed_account,
                to_account=destination_account,
                occurred_on=command.value_on,
            )
        interest_event = self.deposit_repository.create_capitalization_event(
            deposit=deposit,
            forecast=None,
            gross=command.gross,
            withholding=command.withholding,
            net=command.net,
            prior_interest_adjustment=command.prior_interest_adjustment,
            posting_on=command.posting_on,
            value_on=command.value_on,
            reason=command.closure_reason.strip(),
            destination=command.destination,
            destination_account=destination_account,
            is_final=True,
            external_id=command.external_id,
        )
        self.deposit_repository.delete_unconfirmed_forecasts(term.pk)
        self.deposit_repository.close_term(term.pk, command.value_on)
        self.account_repository.archive(deposit.account.pk)
        transaction.on_commit(
            lambda: invalidate_user_detailed_statistics_cache(command.user.pk),
        )
        self._create_audit(
            deposit=deposit,
            event_type=DepositAuditEvent.Type.CLOSURE,
            description=(
                _(
                    'Досрочное закрытие вклада: {reason}.',
                ).format(reason=command.closure_reason.strip())
            ),
        )
        return CloseMaturedDepositResult(
            principal_event=principal_event,
            interest_event=interest_event,
        )

    @staticmethod
    def _validate_early_closure(
        term: DepositTerm,
        command: CloseDepositEarlyCommand,
    ) -> None:
        if term.state != DepositTerm.State.ACTIVE:
            raise ValidationError(
                _('Досрочное закрытие доступно только для активного вклада.'),
            )
        if not command.closure_reason.strip():
            raise ValidationError(_('Укажите причину досрочного закрытия.'))
        if not term.opened_on <= command.value_on < term.matures_on:
            raise ValidationError(
                _('Дата досрочного закрытия должна попадать в срок вклада.'),
            )
        if command.posting_on >= term.matures_on:
            raise ValidationError(
                _('Дата проводки должна быть раньше окончания срока.'),
            )

    @staticmethod
    def _validate_early_closure_adjustment(
        command: CloseDepositEarlyCommand,
        term: DepositTerm,
    ) -> None:
        if command.prior_interest_adjustment != (
            command.prior_interest_adjustment.quantize(
                term.money_precision,
            )
        ):
            raise ValidationError(
                _(
                    'Корректировка должна быть кратна минимальной '
                    'единице валюты счёта.',
                ),
            )

    @transaction.atomic
    def close_matured_deposit(
        self,
        command: CloseMaturedDepositCommand,
    ) -> CloseMaturedDepositResult:
        try:
            deposit = self.deposit_repository.get_by_id_and_user_for_update(
                command.deposit_id,
                command.user,
            )
        except Deposit.DoesNotExist as error:
            raise ValidationError(
                _('Вклад не найден или недоступен.'),
            ) from error

        existing_result = self._existing_closure_result(deposit.pk, command)
        if existing_result is not None:
            return existing_result
        term = deposit.current_term
        destination_account = self._resolve_closure_destination(
            deposit,
            command,
        )
        account_ids = {deposit.account.pk}
        if destination_account is not None:
            account_ids.add(destination_account.pk)
        closure_accounts = self.account_repository.get_by_ids_for_update(
            account_ids,
        )
        if len(closure_accounts) != len(account_ids):
            raise ValidationError(_('Счёт закрытия не найден или недоступен.'))
        deposit.account = closure_accounts[deposit.account.pk]
        if destination_account is not None:
            destination_account = closure_accounts[destination_account.pk]
            if destination_account.is_archived:
                raise ValidationError(
                    _('Счёт назначения находится в архиве.'),
                )
        forecast = self._resolve_closure_forecast(deposit, command.forecast_id)
        self._validate_closure_lifecycle(
            deposit,
            term,
            command,
            forecast=forecast,
        )
        self._validate_closure_interest_amounts(
            command,
            money_precision=term.money_precision,
        )

        account_deltas = {deposit.account.pk: -command.principal}
        if destination_account is not None:
            account_deltas[destination_account.pk] = (
                command.principal + command.net
            )
        locked_accounts = self.balance_service.apply_account_deltas(
            account_deltas,
        )
        closed_account = locked_accounts.get(
            deposit.account.pk,
            closure_accounts[deposit.account.pk],
        )
        if closed_account.balance != 0:
            raise ValidationError(
                _('После закрытия остаток счёта вклада должен быть нулевым.'),
            )

        principal_event = self.deposit_repository.create_principal_event(
            deposit=deposit,
            type=DepositPrincipalEvent.Type.PLANNED_CLOSURE,
            amount=command.principal,
            posting_on=command.posting_on,
            effective_on=command.value_on,
            source_account=None,
            destination=command.destination,
            destination_account=destination_account,
            external_id=command.external_id,
        )
        if destination_account is not None:
            self._record_principal_transfer(
                user=command.user,
                event=principal_event,
                from_account=closed_account,
                to_account=destination_account,
                occurred_on=command.value_on,
            )
        interest_event = self.deposit_repository.create_capitalization_event(
            deposit=deposit,
            forecast=forecast,
            gross=command.gross,
            withholding=command.withholding,
            net=command.net,
            posting_on=command.posting_on,
            value_on=command.value_on,
            reason=str(_('Финальная выплата при плановом закрытии.')),
            destination=command.destination,
            destination_account=destination_account,
            is_final=True,
            external_id=command.external_id,
        )
        if forecast is not None:
            self.deposit_repository.confirm_forecast(
                forecast.pk,
                paid_day_bounds(
                    term,
                    period_starts_on=forecast.period_starts_on,
                    period_ends_on=forecast.period_ends_on,
                ),
            )
        self.deposit_repository.delete_unconfirmed_forecasts(term.pk)
        self.deposit_repository.close_term(term.pk, command.value_on)
        self.account_repository.archive(deposit.account.pk)
        transaction.on_commit(
            lambda: invalidate_user_detailed_statistics_cache(command.user.pk),
        )
        self._create_audit(
            deposit=deposit,
            event_type=DepositAuditEvent.Type.CLOSURE,
            description=str(_('Плановое закрытие вклада.')),
        )
        return CloseMaturedDepositResult(
            principal_event=principal_event,
            interest_event=interest_event,
        )

    def _existing_closure_result(
        self,
        deposit_id: int,
        command: CloseMaturedDepositCommand,
    ) -> CloseMaturedDepositResult | None:
        principal_event = self.deposit_repository.get_planned_closure_event(
            deposit_id,
        )
        interest_event = self.deposit_repository.get_final_interest_event(
            deposit_id,
        )
        if principal_event is not None and interest_event is not None:
            if not self._closure_matches_command(
                principal_event,
                interest_event,
                command,
            ):
                raise ValidationError(
                    _('Вклад уже закрыт с другими фактическими данными.'),
                )
            return CloseMaturedDepositResult(
                principal_event=principal_event,
                interest_event=interest_event,
            )
        if principal_event is not None or interest_event is not None:
            raise ValidationError(
                _('История закрытия вклада содержит неполные данные.'),
            )
        return None

    @staticmethod
    def _closure_matches_command(
        principal_event: DepositPrincipalEvent,
        interest_event: DepositCapitalizationEvent,
        command: CloseMaturedDepositCommand,
    ) -> bool:
        return (
            principal_event.destination == command.destination
            and principal_event.destination_account_id
            == command.destination_account_id
            and principal_event.amount == command.principal
            and principal_event.posting_on == command.posting_on
            and principal_event.effective_on == command.value_on
            and interest_event.forecast_id == command.forecast_id
            and interest_event.gross == command.gross
            and interest_event.withholding == command.withholding
            and interest_event.net == command.net
            and interest_event.posting_on == command.posting_on
            and interest_event.value_on == command.value_on
        )

    def _validate_closure_lifecycle(
        self,
        deposit: Deposit,
        term: DepositTerm,
        command: CloseMaturedDepositCommand,
        *,
        forecast: DepositInterestForecast | None = None,
    ) -> None:
        if term.state != DepositTerm.State.MATURED:
            raise ValidationError(
                _('Плановое закрытие доступно только после окончания срока.'),
            )
        earliest_on = term.matures_on
        if forecast is not None:
            earliest_on = min(earliest_on, forecast.payout_on)
        if command.posting_on < earliest_on or command.value_on < earliest_on:
            raise ValidationError(
                _('Фактические даты закрытия не могут быть раньше срока.'),
            )
        if command.principal < 0:
            raise ValidationError(
                _('Возвращаемое тело вклада не может быть отрицательным.'),
            )
        if command.principal != deposit.account.balance:
            raise ValidationError(
                _('Возвращаемое тело должно совпадать с остатком вклада.'),
            )

    def _resolve_closure_destination(
        self,
        deposit: Deposit,
        command: CloseMaturedDepositCommand | CloseDepositEarlyCommand,
    ) -> Account | None:
        if command.destination == InterestPayoutDestination.EXTERNAL:
            if command.destination_account_id is not None:
                raise ValidationError(
                    _('Для внешнего возврата счёт назначения не указывается.'),
                )
            return None
        if command.destination != InterestPayoutDestination.INTERNAL_ACCOUNT:
            raise ValidationError(_('Неизвестное назначение закрытия вклада.'))
        if command.destination_account_id is None:
            raise ValidationError(_('Выберите счёт для возврата вклада.'))
        destination = self.account_repository.get_by_id_and_user(
            command.destination_account_id,
            command.user,
        )
        if destination is None or destination.is_archived:
            raise ValidationError(
                _('Счёт назначения не найден или недоступен.'),
            )
        if destination.is_deposit:
            raise ValidationError(
                _('Закрытый вклад можно вернуть только на обычный счёт.'),
            )
        if destination.currency != deposit.account.currency:
            raise ValidationError(
                _('Счёт назначения должен быть в валюте вклада.'),
            )
        return destination

    def _validate_closure_interest_amounts(
        self,
        command: CloseMaturedDepositCommand | CloseDepositEarlyCommand,
        *,
        money_precision: Decimal = constants.MIN_MONEY_AMOUNT,
    ) -> None:
        self._validate_interest_amounts(
            command.gross,
            command.withholding,
            command.net,
            allow_zero_net=True,
            money_precision=money_precision,
        )

    def _resolve_closure_forecast(
        self,
        deposit: Deposit,
        forecast_id: int | None,
    ) -> DepositInterestForecast | None:
        if forecast_id is None:
            return None
        try:
            forecast = self.deposit_repository.get_forecast_for_update(
                forecast_id,
                deposit.current_term.pk,
            )
        except DepositInterestForecast.DoesNotExist as error:
            raise ValidationError(
                _('Ожидаемая финальная выплата не найдена.'),
            ) from error
        if forecast.confirmed:
            raise ValidationError(
                _('Эта ожидаемая выплата уже подтверждена.'),
            )
        if forecast.skipped:
            raise ValidationError(
                _('Пропущенную ожидаемую выплату нельзя подтвердить.'),
            )
        if forecast.period_ends_on != deposit.current_term.matures_on:
            raise ValidationError(
                _('Для закрытия выберите финальную ожидаемую выплату.'),
            )
        return forecast

    def _resolve_interest_destination(
        self,
        deposit: Deposit,
        command: CapitalizeInterestCommand,
    ) -> Account | None:
        if command.destination not in tuple(
            choice.value for choice in DepositCapitalizationEvent.Destination
        ):
            raise ValidationError(
                _('Неизвестное назначение выплаты процентов.'),
            )
        if (
            command.destination
            != DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
        ):
            if command.destination_account_id is not None:
                raise ValidationError(
                    _('Счёт можно указать только для внутренней выплаты.'),
                )
            return None
        if command.destination_account_id is None:
            raise ValidationError(
                _('Выберите собственный счёт для выплаты процентов.'),
            )
        account = self.account_repository.get_by_id_and_user(
            command.destination_account_id,
            command.user,
        )
        if account is None:
            raise ValidationError(
                _(
                    'Счёт выплаты не найден или принадлежит другому '
                    'пользователю.',
                ),
            )
        if account.is_archived:
            raise ValidationError(_('Счёт выплаты находится в архиве.'))
        if account.pk == deposit.account.pk:
            raise ValidationError(
                _('Для внутренней выплаты выберите другой собственный счёт.'),
            )
        if account.currency != deposit.account.currency:
            raise ValidationError(
                _('Валюта счёта выплаты должна совпадать с валютой вклада.'),
            )
        return account

    def _validate_capitalization_amounts(
        self,
        command: CapitalizeInterestCommand,
        *,
        money_precision: Decimal = constants.MIN_MONEY_AMOUNT,
    ) -> None:
        self._validate_interest_amounts(
            command.gross,
            command.withholding,
            command.net,
            allow_zero_net=False,
            money_precision=money_precision,
        )

    @staticmethod
    def _validate_interest_amounts(
        gross: Decimal,
        withholding: Decimal,
        net: Decimal,
        *,
        allow_zero_net: bool,
        money_precision: Decimal = constants.MIN_MONEY_AMOUNT,
    ) -> None:
        amounts = (gross, withholding, net)
        if min(amounts) < 0:
            raise ValidationError(
                _('Суммы процентов не могут быть отрицательными.'),
            )
        if not allow_zero_net and net == 0:
            raise ValidationError(_('Чистый доход должен быть больше нуля.'))
        if any(
            amount != amount.quantize(money_precision) for amount in amounts
        ):
            raise ValidationError(
                _(
                    'Суммы процентов должны быть кратны минимальной '
                    'единице валюты счёта.',
                ),
            )
        if gross - withholding != net:
            raise ValidationError(
                _(
                    'Сумма к зачислению должна равняться полученным '
                    'процентам минус удержание.',
                ),
            )

    def _resolve_capitalization_forecast(
        self,
        deposit: Deposit,
        command: CapitalizeInterestCommand,
    ) -> DepositInterestForecast | None:
        if command.forecast_id is None:
            if not command.reason.strip():
                raise ValidationError(
                    _('Для внеплановой выплаты укажите причину.'),
                )
            return None
        try:
            forecast = self.deposit_repository.get_forecast_for_update(
                command.forecast_id,
                deposit.current_term.pk,
            )
        except DepositInterestForecast.DoesNotExist as error:
            raise ValidationError(
                _(
                    'Ожидаемая выплата не найдена или не принадлежит вкладу.',
                ),
            ) from error
        if forecast.confirmed:
            raise ValidationError(
                _('Эта ожидаемая выплата уже подтверждена.'),
            )
        if forecast.skipped:
            raise ValidationError(
                _('Пропущенную ожидаемую выплату нельзя подтвердить.'),
            )
        return forecast

    def _validate_top_up_terms(
        self,
        term: DepositTerm,
        amount: Decimal,
        effective_on: date,
        balance: Decimal,
    ) -> None:
        if not term.top_up_allowed:
            raise ValidationError(
                _('Условия вклада не разрешают пополнение.'),
            )
        if term.top_up_deadline and effective_on > term.top_up_deadline:
            raise ValidationError(_('Срок разрешённого пополнения уже истёк.'))
        if (
            term.minimum_top_up_amount is not None
            and amount < term.minimum_top_up_amount
        ):
            raise ValidationError(_('Сумма меньше минимально разрешённой.'))
        if (
            term.maximum_top_up_amount is not None
            and amount > term.maximum_top_up_amount
        ):
            raise ValidationError(_('Сумма больше максимально разрешённой.'))
        if (
            term.maximum_balance is not None
            and balance + amount > term.maximum_balance
        ):
            raise ValidationError(
                _('Пополнение превысит максимальный остаток.'),
            )

    def _validate_withdrawal_terms(
        self,
        term: DepositTerm,
        amount: Decimal,
        effective_on: date,
    ) -> None:
        if not term.withdrawal_allowed:
            raise ValidationError(
                _('Условия вклада не разрешают частичное снятие.'),
            )
        if term.withdrawal_deadline and effective_on > term.withdrawal_deadline:
            raise ValidationError(_('Срок разрешённого снятия уже истёк.'))
        if (
            term.minimum_withdrawal_amount is not None
            and amount < term.minimum_withdrawal_amount
        ):
            raise ValidationError(_('Сумма меньше минимально разрешённой.'))
        if (
            term.maximum_withdrawal_amount is not None
            and amount > term.maximum_withdrawal_amount
        ):
            raise ValidationError(_('Сумма больше максимально разрешённой.'))

    @staticmethod
    def _validate_withdrawal_balance(
        balance: Decimal,
        term: DepositTerm,
        exception_reason: str,
    ) -> None:
        if balance < 0:
            raise ValidationError(
                _('Снятие не может привести к отрицательному остатку.'),
            )
        if not exception_reason and balance < term.minimum_balance:
            raise ValidationError(
                _('Снятие нарушает неснижаемый остаток вклада.'),
            )

    def recalculate_forecast(
        self,
        command: RecalculateInterestForecastCommand,
    ) -> list[DepositInterestForecast]:
        return self._run_prepared(
            partial(
                self._prepare_calendar_for_term_id,
                command.term_id,
                command.user,
            ),
            partial(self._recalculate_forecast_locked, command),
        )

    @transaction.atomic
    def _recalculate_forecast_locked(
        self,
        command: RecalculateInterestForecastCommand,
    ) -> list[DepositInterestForecast]:
        """Rebuild a term's expected interest payout forecast.

        Purely projective — never changes Account.balance, actual income
        or expense, or KPIs. Only unconfirmed forecast rows are replaced;
        rows already confirmed by an actual payout are left untouched.

        Args:
            command: Term identifier to recalculate the forecast for.

        Returns:
            The newly created forecast lines, in chronological order.

        Raises:
            ValidationError: If the term is not found or not owned by the
                user, or the term's payout schedule is custom without any
                configured schedule dates.
        """
        try:
            term = self.deposit_repository.get_term_for_forecast_write(
                command.term_id,
                command.user,
            )
        except DepositTerm.DoesNotExist as error:
            raise ValidationError(
                _('Срок не найден или недоступен.'),
            ) from error
        self._require_prepared_calendar(term)
        if term.state == DepositTerm.State.CLOSED:
            raise ValidationError(
                _('Прогноз закрытого вклада нельзя изменить.'),
            )
        return self._recalculate_forecast_for_term(term)

    @transaction.atomic
    def correct_forecast_amount(
        self,
        command: CorrectForecastAmountCommand,
    ) -> DepositInterestForecast:
        """Correct an unconfirmed expected payout amount by hand.

        The correction is projection metadata: it never changes
        Account.balance, actual income/expense, or KPIs. A later
        recalculation keeps the manual amount while the accrual period
        stays the same and recomputes it otherwise.

        Args:
            command: Deposit, forecast row, and the corrected amount.

        Returns:
            The corrected forecast row.

        Raises:
            ValidationError: If the deposit or forecast is not found or
                not owned by the user, the forecast is already confirmed,
                the term is closed, or the amount is negative.
        """
        try:
            deposit = self.deposit_repository.get_by_id_and_user_for_update(
                command.deposit_id,
                command.user,
            )
        except Deposit.DoesNotExist as error:
            raise ValidationError(
                _('Вклад не найден или недоступен.'),
            ) from error
        term = deposit.current_term
        if term.state == DepositTerm.State.CLOSED:
            raise ValidationError(
                _('Прогноз закрытого вклада нельзя изменить.'),
            )
        if command.amount < 0:
            raise ValidationError(
                _('Сумма ожидаемой выплаты не может быть отрицательной.'),
            )
        try:
            forecast = self.deposit_repository.get_forecast_for_update(
                command.forecast_id,
                term.pk,
            )
        except DepositInterestForecast.DoesNotExist as error:
            raise ValidationError(
                _(
                    'Ожидаемая выплата не найдена или не принадлежит вкладу.',
                ),
            ) from error
        if forecast.confirmed:
            raise ValidationError(
                _('Подтверждённую ожидаемую выплату нельзя изменить.'),
            )
        return self.deposit_repository.update_forecast_amount(
            forecast.pk,
            command.amount,
        )

    @transaction.atomic
    def set_forecast_skipped(
        self,
        command: SetForecastSkippedCommand,
    ) -> DepositInterestForecast:
        """Mark or unmark an unconfirmed forecast row as skipped."""
        try:
            deposit = self.deposit_repository.get_by_id_and_user_for_update(
                command.deposit_id,
                command.user,
            )
        except Deposit.DoesNotExist as error:
            raise ValidationError(
                _('Вклад не найден или недоступен.'),
            ) from error
        term = deposit.current_term
        if term.state == DepositTerm.State.CLOSED:
            raise ValidationError(
                _('Прогноз закрытого вклада нельзя изменить.'),
            )
        try:
            forecast = self.deposit_repository.get_forecast_for_update(
                command.forecast_id,
                term.pk,
            )
        except DepositInterestForecast.DoesNotExist as error:
            raise ValidationError(
                _(
                    'Ожидаемая выплата не найдена или не принадлежит вкладу.',
                ),
            ) from error
        if forecast.confirmed:
            raise ValidationError(
                _('Подтверждённую ожидаемую выплату нельзя пропустить.'),
            )
        return self.deposit_repository.set_forecast_skipped(
            forecast.pk,
            skipped=command.skipped,
        )

    def _apply_confirmed_coverage(
        self,
        term: DepositTerm,
        lines: list[ForecastLine],
        paid_periods: set[tuple[date, date]],
        rate_segments: list[RateSegment],
        principal_changes: list[PrincipalChange],
    ) -> list[ForecastLine]:
        """Remove already paid intervals from the generated schedule."""
        if not paid_periods or not lines:
            return lines
        day_count_convention = DepositTerm.DayCountConvention(
            term.day_count_convention,
        )
        business_day_convention = DepositTerm.BusinessDayConvention(
            term.business_day_convention,
        )
        first_start_included = first_period_boundary(
            accrual_starts_on=term.accrual_date,
            payout_schedule_kind=DepositTerm.PayoutScheduleKind(
                term.payout_schedule_kind,
            ),
            accrual_start_included=term.accrual_start_included,
        )[1]
        calendar_payout = (
            term.payout_schedule_kind
            == DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
        )
        last_line_index = len(lines) - 1
        adjusted_lines: list[ForecastLine] = []
        for index, line in enumerate(lines):
            for remaining_start, remaining_end in _subtract_occupied_periods(
                line.period_starts_on,
                line.period_ends_on,
                paid_periods,
            ):
                if (
                    remaining_start == line.period_starts_on
                    and remaining_end == line.period_ends_on
                ):
                    adjusted_lines.append(line)
                    continue
                start_included = (
                    first_start_included
                    if (index == 0 and remaining_start == line.period_starts_on)
                    else True
                )
                end_included = (
                    term.accrual_end_included
                    if (
                        index == last_line_index
                        and remaining_end == line.period_ends_on
                    )
                    else True
                )
                if not accrual_days(
                    remaining_start,
                    remaining_end,
                    start_included=start_included,
                    end_included=end_included,
                ):
                    continue
                amount, is_rate_undefined = compute_accrued_interest(
                    remaining_start,
                    remaining_end,
                    start_included=start_included,
                    end_included=end_included,
                    day_count_convention=day_count_convention,
                    principal=Decimal(),
                    rate_segments=rate_segments,
                    principal_changes=principal_changes,
                )
                payout_on = line.payout_on
                is_date_tentative = line.is_date_tentative
                if not calendar_payout and remaining_end != line.period_ends_on:
                    payout_on, is_date_tentative = roll_to_business_day(
                        remaining_end,
                        business_day_convention,
                        self.calendar,
                    )
                adjusted_lines.append(
                    replace(
                        line,
                        payout_on=payout_on,
                        amount=(
                            Decimal(0)
                            if is_rate_undefined
                            else round_to_money(
                                amount,
                                precision=term.money_precision,
                                rounding=term.rounding_rule,
                            )
                        ),
                        period_starts_on=remaining_start,
                        period_ends_on=remaining_end,
                        is_rate_undefined=is_rate_undefined,
                        is_date_tentative=is_date_tentative,
                    ),
                )
        return adjusted_lines

    def _recalculate_forecast_for_term(
        self,
        term: DepositTerm,
        effective_on: date | None = None,
    ) -> list[DepositInterestForecast]:
        """Rebuild a term's forecast; caller has already resolved `term`.

        Raises:
            ValidationError: If the term's payout schedule is custom
                without any configured schedule dates.
        """
        rate_segments = [
            RateSegment(
                starts_on=period.starts_on,
                ends_on=period.ends_on,
                annual_rate=period.annual_rate,
            )
            for period in term.rate_periods.all()
        ]
        custom_payout_dates = [
            scheduled.payout_on
            for scheduled in term.payout_schedule_dates.all()
        ]
        if (
            term.payout_schedule_kind == DepositTerm.PayoutScheduleKind.MONTHLY
            and term.matures_on.year
            > term.accrual_date.year + MAX_ACCRUAL_YEARS
        ):
            raise ValidationError(
                _('Срок вклада не может превышать {years} лет.').format(
                    years=MAX_ACCRUAL_YEARS,
                ),
            )
        if (
            term.payout_schedule_kind == DepositTerm.PayoutScheduleKind.CUSTOM
            and not custom_payout_dates
        ):
            raise ValidationError(
                _(
                    'Для индивидуального расписания укажите хотя бы одну '
                    'дату выплаты.',
                ),
            )

        same_day_types = {
            DepositPrincipalEvent.Type.OPENING_POSITION,
            DepositPrincipalEvent.Type.WITHDRAWAL,
        }
        principal_changes: list[PrincipalChange] = [
            PrincipalChange(
                effective_on=event.effective_on,
                amount=self._signed_principal_amount(event),
                include_effective_day=(
                    True
                    if event.type in same_day_types
                    else term.accrual_start_included
                ),
            )
            for event in term.deposit.principal_events.filter(
                reversal_of__isnull=True,
                reversal__isnull=True,
            )
        ]
        capitalization_changes = [
            PrincipalChange(
                effective_on=ce.value_on,
                amount=ce.net,
                include_effective_day=True,
            )
            for ce in term.deposit.capitalization_events.filter(
                destination=(
                    DepositCapitalizationEvent.Destination.CAPITALIZATION
                ),
                reversal_of__isnull=True,
                reversal__isnull=True,
            )
        ]
        principal_changes.extend(capitalization_changes)
        principal_changes.sort(key=lambda pc: pc.effective_on)

        lines = build_forecast(
            opened_on=term.opened_on,
            matures_on=term.matures_on,
            principal=Decimal(),
            rate_segments=rate_segments,
            day_count_convention=DepositTerm.DayCountConvention(
                term.day_count_convention,
            ),
            accrual_start_included=term.accrual_start_included,
            accrual_end_included=term.accrual_end_included,
            payout_schedule_kind=DepositTerm.PayoutScheduleKind(
                term.payout_schedule_kind,
            ),
            custom_payout_dates=custom_payout_dates,
            business_day_convention=DepositTerm.BusinessDayConvention(
                term.business_day_convention,
            ),
            calendar=self.calendar,
            principal_changes=principal_changes,
            money_precision=term.money_precision,
            rounding_rule=term.rounding_rule,
            accrual_starts_on=term.accrual_date,
        )
        confirmed_forecasts = list(
            term.interest_forecasts.filter(confirmed=True),
        )
        confirmed_periods = {
            (forecast.period_starts_on, forecast.period_ends_on)
            for forecast in confirmed_forecasts
        }
        # A confirmed payout covers only the days its period actually
        # accrues, which the term's boundary flags can narrow.
        paid_periods = {
            (
                forecast.paid_starts_on or forecast.period_starts_on,
                forecast.paid_ends_on or forecast.period_ends_on,
            )
            for forecast in confirmed_forecasts
        }
        lines = self._apply_confirmed_coverage(
            term,
            lines,
            paid_periods,
            rate_segments,
            principal_changes,
        )
        protected_forecasts = list(
            term.interest_forecasts.filter(
                confirmed=False,
                capitalization_event__isnull=False,
            ),
        )
        manually_adjusted_amounts = {
            (f.period_starts_on, f.period_ends_on): f.amount
            for f in term.interest_forecasts.filter(
                confirmed=False,
                amount_adjusted_manually=True,
            )
        }
        skipped_periods = set(
            term.interest_forecasts.filter(
                confirmed=False,
                skipped=True,
            ).values_list(
                'period_starts_on',
                'period_ends_on',
            ),
        )
        if effective_on is None:
            self.deposit_repository.delete_unconfirmed_forecasts(term.pk)
        else:
            self.deposit_repository.delete_future_unconfirmed_forecasts(
                term.pk,
                effective_on,
            )
            lines = [
                line for line in lines if line.period_ends_on >= effective_on
            ]

        lines = [
            (
                replace(
                    line,
                    amount=manually_adjusted_amounts[
                        (line.period_starts_on, line.period_ends_on)
                    ],
                )
                if (line.period_starts_on, line.period_ends_on)
                in manually_adjusted_amounts
                else line
            )
            for line in lines
        ]

        # A row released by a reversal stays referenced by its compensation
        # event, so it cannot be recreated. Refresh it in place by accrual
        # period instead, and drop it only when the period no longer exists.
        line_by_period = {
            (line.period_starts_on, line.period_ends_on): line for line in lines
        }
        for forecast in protected_forecasts:
            if (
                effective_on is not None
                and forecast.period_ends_on < effective_on
            ):
                continue
            period = (forecast.period_starts_on, forecast.period_ends_on)
            existing_line = line_by_period.get(period)
            if existing_line is not None:
                self.deposit_repository.update_forecast_from_line(
                    forecast.pk,
                    existing_line,
                )
                del line_by_period[period]
                continue
            self.deposit_repository.release_reversed_forecast_links(
                forecast.pk,
            )
            if not self.deposit_repository.forecast_has_active_event(
                forecast.pk,
            ):
                self.deposit_repository.delete_forecast(forecast.pk)
        lines = [
            line
            for period, line in line_by_period.items()
            if period not in confirmed_periods
        ]
        return self.deposit_repository.create_forecast_lines(
            term,
            lines,
            set(manually_adjusted_amounts),
            skipped_periods,
        )

    def _check_principal_idempotency(
        self,
        *,
        deposit_id: int,
        external_id: str,
        event_type: str,
        amount: Decimal,
        effective_on: 'date',
    ) -> DepositPrincipalEvent | None:
        existing = self.deposit_repository.get_principal_event_by_external_id(
            deposit_id,
            external_id,
        )
        if existing is None:
            return None
        if existing.reversal_of_id is not None:
            raise ValidationError(
                _(
                    'Компенсирующее событие нельзя повторно провести '
                    'с тем же внешним идентификатором.',
                ),
            )
        if hasattr(existing, 'reversal') and existing.reversal is not None:
            raise ValidationError(
                _(
                    'Событие с внешним идентификатором «{external_id}» '
                    'уже аннулировано.',
                ).format(external_id=external_id),
            )
        if (
            existing.type != event_type
            or existing.amount != amount
            or existing.effective_on != effective_on
        ):
            raise ValidationError(
                _(
                    'Событие с внешним идентификатором «{external_id}» '
                    'уже существует с другими параметрами.',
                ).format(external_id=external_id),
            )
        return existing

    def _check_capitalization_idempotency(
        self,
        *,
        deposit_id: int,
        external_id: str,
        gross: Decimal,
        withholding: Decimal,
        net: Decimal,
        posting_on: 'date',
        value_on: 'date',
    ) -> DepositCapitalizationEvent | None:
        existing = (
            self.deposit_repository.get_capitalization_event_by_external_id(
                deposit_id,
                external_id,
            )
        )
        if existing is None:
            return None
        if existing.reversal_of_id is not None:
            raise ValidationError(
                _(
                    'Компенсирующее событие нельзя повторно провести '
                    'с тем же внешним идентификатором.',
                ),
            )
        if hasattr(existing, 'reversal') and existing.reversal is not None:
            raise ValidationError(
                _(
                    'Событие с внешним идентификатором «{external_id}» '
                    'уже аннулировано.',
                ).format(external_id=external_id),
            )
        if (
            existing.gross != gross
            or existing.withholding != withholding
            or existing.net != net
            or existing.posting_on != posting_on
            or existing.value_on != value_on
        ):
            raise ValidationError(
                _(
                    'Событие с внешним идентификатором «{external_id}» '
                    'уже существует с другими параметрами.',
                ).format(external_id=external_id),
            )
        return existing

    def _create_audit(
        self,
        deposit: 'Deposit',
        event_type: str,
        description: str,
    ) -> None:
        self.deposit_repository.create_audit_event(
            deposit=deposit,
            event_type=event_type,
            description=description,
        )

    def calculate_reconciliation(
        self,
        deposit: Deposit,
    ) -> dict[str, object]:
        """Compute the deposit's balance from its immutable events."""
        calculated = Decimal()
        for event in deposit.principal_events.all():
            calculated += self._signed_principal_amount(event)
        for cap_event in deposit.capitalization_events.filter(
            destination=(DepositCapitalizationEvent.Destination.CAPITALIZATION),
        ):
            net = cap_event.net
            calculated += -net if cap_event.reversal_of_id else net
        account = deposit.account
        return {
            'calculated_balance': calculated,
            'account_balance': account.balance,
            'discrepancy': account.balance - calculated,
            'last_reconciled_at': account.last_reconciled_at,
        }

    def reconcile_deposit(
        self,
        deposit_id: int,
        user: 'User',
    ) -> dict[str, object]:
        deposit = self.deposit_repository.get_by_id_and_user(
            deposit_id,
            user,
        )
        now = timezone.now()
        account = deposit.account
        account.last_reconciled_at = now
        account.save(update_fields=['last_reconciled_at'])
        return self.calculate_reconciliation(deposit)

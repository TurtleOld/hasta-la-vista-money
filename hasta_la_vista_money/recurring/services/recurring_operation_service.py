"""Recurring schedules: creation, lazy materialisation and the board.

Materialisation happens on read, not on a timer: whenever the screen is
opened, every active schedule is walked from its start date up to the
horizon and the missing dates are stored. A user who has been away for
months therefore gets the periods that already arrived, still expected,
and decides himself what happened to them.

The lifecycle of a schedule only ever rewrites the dates that have not
arrived yet: editing, pausing and completing drop future expected dates
and keep every fulfilled, skipped and overdue one as history. Every step
reads and writes the schedule under a row lock, so a list request cannot
plan a date the user has just paused, and a resume cannot overwrite a
completion it did not see.
"""

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from hasta_la_vista_money import constants
from hasta_la_vista_money.recurring import schedule
from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
    RecurringOperationStatus,
    RollRule,
    StopRule,
)
from hasta_la_vista_money.recurring.types import (
    CurrencyAmount,
    PlannedGroup,
    RecurringBoard,
)
from hasta_la_vista_money.transactions.models import TransactionType

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from hasta_la_vista_money.core.protocols.production_calendar import (
        ProductionCalendar,
    )
    from hasta_la_vista_money.recurring.repositories import (
        PlannedOperationRepository,
        RecurringOperationRepository,
    )
    from hasta_la_vista_money.recurring.schedule import Occurrence
    from hasta_la_vista_money.users.models import User

OVERDUE_LABEL: Final = gettext_lazy('Просроченные')
# Fields the edit form may change. The type and the start date are not
# among them: the type decides what the schedule means, and the start date
# anchors both the day of the month and the repetition counter, so a new
# phase is asked for through pause and resume instead.
EDITABLE_FIELDS: Final = (
    'name',
    'amount',
    'account',
    'category',
    'comment',
    'interval',
    'frequency_unit',
    'roll_rule',
    'stop_rule',
    'stop_date',
    'repeat_count',
)


def horizon_end(today: date) -> date:
    """Last date planned ahead of today."""
    return schedule.add_months(today, constants.RECURRING_HORIZON_MONTHS)


def _shift_day(day: date, days: int) -> date:
    """Move a date inside the representable range without overflowing."""
    try:
        return day + timedelta(days=days)
    except OverflowError:
        return date.max if days > constants.ZERO else date.min


def _calendar_event(
    planned: PlannedOperation,
    today: date,
) -> dict[str, Any]:
    """One waiting date, described the way the payment calendar shows it.

    The sum and the currency are the ones the date was planned with, not
    the current terms of the schedule: what the calendar promises is what
    that date actually expected.
    """
    return {
        'date': planned.due_date,
        'type': constants.PAYMENT_CALENDAR_RECURRING,
        'title': planned.recurring.name,
        'amount': planned.amount,
        'currency': planned.snapshot_currency,
        'is_overdue': planned.due_date < today,
        'is_tentative': planned.is_tentative,
        'movement_type': planned.recurring.type,
    }


class _MissingCalendarYearError(RuntimeError):
    """A locked step needed a calendar year that was not prepared."""

    def __init__(self, year: int) -> None:
        super().__init__(f'calendar year {year} was not prepared')
        self.year = year


class _PreparedOnlyCalendar:
    """A calendar that answers only for the years prepared before a lock.

    Loading a year may wait for the network, which must never happen while
    a schedule is locked. Every method the roll rule may call is guarded:
    a year that is not in ``allowed_years`` is reported to the caller
    instead of being loaded, so it can leave the transaction, load the
    year, and try again.
    """

    def __init__(
        self,
        inner: 'ProductionCalendar',
        allowed_years: Collection[int],
    ) -> None:
        self._inner = inner
        self._allowed_years = allowed_years

    def is_working_day(self, day: date) -> bool:
        self._check(day)
        return self._inner.is_working_day(day)

    def is_complete_on(self, day: date) -> bool:
        self._check(day)
        return self._inner.is_complete_on(day)

    def prepare(self, first_day: date, last_day: date) -> None:
        self._check(first_day)
        self._inner.prepare(first_day, last_day)

    def _check(self, day: date) -> None:
        if day.year not in self._allowed_years:
            raise _MissingCalendarYearError(day.year)


class RecurringOperationService:
    """Create schedules, materialise their dates and summarise them."""

    def __init__(
        self,
        *,
        recurring_repository: 'RecurringOperationRepository',
        planned_repository: 'PlannedOperationRepository',
        calendar: 'ProductionCalendar',
    ) -> None:
        self._recurring_repository = recurring_repository
        self._planned_repository = planned_repository
        self._prepared_years: set[int] = set()
        self._calendar = calendar

    def create(
        self,
        user: 'User',
        values: Mapping[str, Any],
    ) -> RecurringOperation:
        """Store one schedule for its owner; the balance is untouched."""
        return self._recurring_repository.create(
            user=user,
            name=values['name'],
            type=values['type'],
            amount=values['amount'],
            account=values['account'],
            category=values['category'],
            comment=values.get('comment') or '',
            start_date=values['start_date'],
            interval=values['interval'],
            frequency_unit=values['frequency_unit'],
            roll_rule=values['roll_rule'],
            stop_rule=values['stop_rule'],
            stop_date=values.get('stop_date'),
            repeat_count=values.get('repeat_count'),
        )

    def get_owned(self, user: 'User') -> 'QuerySet[RecurringOperation]':
        """The schedules ``user`` may change: only his own."""
        return self._recurring_repository.owned_by(user)

    def upcoming(
        self,
        operation: RecurringOperation,
        today: date,
        *,
        limit: int = constants.RECURRING_PREVIEW_DATES_LIMIT,
    ) -> 'QuerySet[PlannedOperation]':
        """The nearest dates the schedule already promises."""
        return self._planned_repository.upcoming_for(
            operation,
            today,
            limit=limit,
        )

    def update(
        self,
        operation: RecurringOperation,
        values: Mapping[str, Any],
        today: date,
    ) -> RecurringOperation:
        """Apply edited terms to the dates that have not arrived yet.

        The past of an active schedule is completed under the terms the
        user lived with before anything changes; only then do the old
        future dates give way to the new ones, which are planned from today
        and never backfilled. A paused schedule has no past to complete:
        the dates its pause already dropped must not come back.
        """

        def step(locked: RecurringOperation) -> None:
            if locked.status == RecurringOperationStatus.COMPLETED:
                raise ValidationError(
                    constants.RECURRING_EDIT_COMPLETED_MESSAGE,
                )
            if locked.status == RecurringOperationStatus.ACTIVE:
                self._restore_the_past(locked, today)
            self._planned_repository.delete_future_expected(locked, today)
            for field in EDITABLE_FIELDS:
                setattr(locked, field, values[field])
            locked.effective_from = today
            locked.save(
                update_fields=[
                    *EDITABLE_FIELDS,
                    'effective_from',
                    'updated_at',
                ],
            )
            if locked.status == RecurringOperationStatus.ACTIVE:
                self._materialise(
                    locked,
                    today,
                    not_before=locked.effective_from,
                )

        return self._run_locked(
            operation,
            today,
            step,
            roll_rules=(str(values['roll_rule']),),
        )

    def pause(self, operation: RecurringOperation, today: date) -> None:
        """Stop planning future dates, keeping what already happened."""

        def step(locked: RecurringOperation) -> None:
            if locked.status != RecurringOperationStatus.ACTIVE:
                raise ValidationError(
                    constants.RECURRING_PAUSE_NOT_ACTIVE_MESSAGE,
                )
            self._restore_the_past(locked, today)
            self._planned_repository.delete_future_expected(locked, today)
            locked.status = RecurringOperationStatus.PAUSED
            locked.save(update_fields=['status', 'updated_at'])

        self._run_locked(operation, today, step)

    def resume(
        self,
        operation: RecurringOperation,
        next_date: date,
        today: date,
    ) -> None:
        """Plan the remaining repetitions from a new first date."""

        def step(locked: RecurringOperation) -> None:
            if locked.status != RecurringOperationStatus.PAUSED:
                raise ValidationError(
                    constants.RECURRING_RESUME_NOT_PAUSED_MESSAGE,
                )
            self._reject_a_finished_schedule(locked, next_date)
            self._planned_repository.delete_future_expected(locked, today)
            locked.status = RecurringOperationStatus.ACTIVE
            locked.start_date = next_date
            # The new phase begins on the day the user resumed, so nothing
            # earlier is planned: a schedule resumed on a Saturday with a
            # preceding roll must not open an overdue Friday, nor spend one
            # of its repetitions on it.
            locked.effective_from = today
            locked.save(
                update_fields=[
                    'status',
                    'start_date',
                    'effective_from',
                    'updated_at',
                ],
            )
            self._materialise(
                locked,
                today,
                not_before=locked.effective_from,
            )
            if self._refresh_tentative(locked, today):
                self._materialise(
                    locked,
                    today,
                    not_before=locked.effective_from,
                )

        self._run_locked(
            operation,
            today,
            step,
            start_dates=(next_date,),
        )

    def complete(self, operation: RecurringOperation, today: date) -> None:
        """Finish the schedule, keeping every past date as history."""

        def step(locked: RecurringOperation) -> None:
            if locked.status == RecurringOperationStatus.COMPLETED:
                raise ValidationError(
                    constants.RECURRING_COMPLETE_ALREADY_MESSAGE,
                )
            if locked.status == RecurringOperationStatus.ACTIVE:
                self._restore_the_past(locked, today)
            self._planned_repository.delete_future_expected(locked, today)
            locked.status = RecurringOperationStatus.COMPLETED
            locked.save(update_fields=['status', 'updated_at'])

        self._run_locked(operation, today, step)

    def build_board(
        self,
        *,
        users: Iterable['User'],
        statuses: Sequence[str],
        rule_status: str | None,
        today: date,
        search: str = '',
        movement_type: str = '',
        window_days: int | None = None,
    ) -> RecurringBoard:
        """Refresh every active schedule, then assemble the screen."""
        readable_users = list(users)
        operations = list(
            self._recurring_repository.list_for_users(readable_users),
        )
        active = [
            operation
            for operation in operations
            if operation.status == RecurringOperationStatus.ACTIVE
        ]
        for operation in active:
            try:
                self.ensure_planned(operation, today)
            except ValidationError:
                continue

        planned = list(
            self._planned_repository.list_for_users(
                readable_users,
                statuses=[PlannedOperationStatus.EXPECTED],
            ),
        )
        shown = (
            planned
            if tuple(statuses) == (PlannedOperationStatus.EXPECTED,)
            else list(
                self._planned_repository.list_for_users(
                    readable_users,
                    statuses=statuses,
                ),
            )
        )
        needle = search.strip().lower()
        filtered_shown = self._filter_planned(
            shown,
            needle=needle,
            movement_type=movement_type,
            window_days=window_days,
            today=today,
        )
        visible_rules = [
            operation
            for operation in operations
            if (rule_status is None or operation.status == rule_status)
            and (not movement_type or operation.type == movement_type)
            and self._rule_matches_search(operation, needle)
        ]
        return RecurringBoard(
            active_rules=len(active),
            visible_rules=visible_rules,
            groups=self._group(filtered_shown, today),
            overdue=self._totals(
                [row for row in planned if row.due_date < today],
            ),
            upcoming_expenses=self._totals(
                [
                    row
                    for row in planned
                    if row.recurring.type == TransactionType.EXPENSE
                    and today <= row.due_date <= self._upcoming_end(today)
                ],
            ),
            upcoming_incomes=self._totals(
                [
                    row
                    for row in planned
                    if row.recurring.type == TransactionType.INCOME
                    and today <= row.due_date <= self._upcoming_end(today)
                ],
            ),
        )

    @staticmethod
    def _rule_matches_search(
        operation: RecurringOperation,
        needle: str,
    ) -> bool:
        if not needle:
            return True
        haystack = (
            f'{operation.name} {operation.category.name} '
            f'{operation.account.name_account} {operation.comment}'
        ).lower()
        return needle in haystack

    @staticmethod
    def _planned_matches_search(
        row: PlannedOperation,
        needle: str,
    ) -> bool:
        if not needle:
            return True
        category_name = (
            row.category.name
            if row.category is not None
            else row.recurring.category.name
        )
        account_name = (
            row.account.name_account
            if row.account is not None
            else row.recurring.account.name_account
        )
        haystack = (
            f'{row.recurring.name} {category_name} '
            f'{account_name} {row.recurring.comment}'
        ).lower()
        return needle in haystack

    def _filter_planned(
        self,
        rows: Sequence[PlannedOperation],
        *,
        needle: str,
        movement_type: str,
        window_days: int | None,
        today: date,
    ) -> list[PlannedOperation]:
        cutoff = (
            today + timedelta(days=window_days)
            if window_days is not None
            else None
        )
        result: list[PlannedOperation] = []
        for row in rows:
            if movement_type and row.recurring.type != movement_type:
                continue
            if cutoff is not None and row.due_date > cutoff:
                continue
            if not self._planned_matches_search(row, needle):
                continue
            result.append(row)
        return result

    def planned_calendar_events(
        self,
        *,
        users: Iterable['User'],
        today: date,
        months: int,
    ) -> list[dict[str, Any]]:
        """Read already materialised expected dates without locking rules."""
        readable_users = list(users)
        rows = self._planned_repository.list_for_users(
            readable_users,
            statuses=[PlannedOperationStatus.EXPECTED],
            until=schedule.add_months(today, months),
        )
        return [
            _calendar_event(row, today)
            for row in rows
            if row.recurring.status == RecurringOperationStatus.ACTIVE
            or row.due_date < today
        ]

    def calendar_events(
        self,
        *,
        users: Iterable['User'],
        today: date,
        months: int,
    ) -> list[dict[str, Any]]:
        """The dates these users still expect, as the calendar shows them.

        The calendar is a read, so it refreshes what it shows the way the
        screen does: a schedule nobody opened for months still has its
        arrived dates stored as waiting, and they belong in the calendar
        marked overdue rather than missing. A schedule edited under this
        read is skipped, its dates are refreshed on the next visit and the
        rest of the calendar still shows.

        Only waiting dates are described; a date of a paused or finished
        schedule is history and only survives as an arrived one.
        """
        readable_users = list(users)
        for operation in self._recurring_repository.list_for_users(
            readable_users,
        ):
            if operation.status != RecurringOperationStatus.ACTIVE:
                continue
            try:
                self.ensure_planned(operation, today)
            except ValidationError:
                continue
        return self.planned_calendar_events(
            users=readable_users,
            today=today,
            months=months,
        )

    def preview(
        self,
        values: Mapping[str, Any],
        today: date,
    ) -> 'list[Occurrence]':
        """The next dates a rule described by raw form values would have."""
        start_date = values['start_date']
        dates = schedule.occurrences(
            start_date=start_date,
            interval=values['interval'],
            frequency_unit=values['frequency_unit'],
            roll_rule=values['roll_rule'],
            stop_rule=values['stop_rule'],
            stop_date=values.get('stop_date'),
            repeat_count=values.get('repeat_count'),
            until=max(horizon_end(today), start_date),
            calendar=self._calendar,
        )
        upcoming = [item for item in dates if item.due_date >= today]
        limit = constants.RECURRING_PREVIEW_DATES_LIMIT
        return (upcoming or dates)[:limit]

    def ensure_planned(
        self,
        operation: RecurringOperation,
        today: date,
        *,
        end_date: date | None = None,
        horizon_end: date | None = None,
    ) -> None:
        """Store the dates this schedule reached but has not stored yet."""
        until = end_date or horizon_end

        def step(locked: RecurringOperation) -> None:
            if locked.status != RecurringOperationStatus.ACTIVE:
                return
            self._materialise(
                locked,
                today,
                until=until,
                not_before=locked.effective_from,
            )
            if self._refresh_tentative(locked, today):
                self._materialise(
                    locked,
                    today,
                    until=until,
                    not_before=locked.effective_from,
                )

        self._run_locked(operation, today, step, until=until)

    def _run_locked(
        self,
        operation: RecurringOperation,
        today: date,
        step: 'Callable[[RecurringOperation], None]',
        *,
        start_dates: Sequence[date] = (),
        roll_rules: Sequence[str] = (),
        until: date | None = None,
    ) -> RecurringOperation:
        """Run one lifecycle step with the schedule locked and ready.

        The calendar is warmed before the lock, for the years the saved
        rule needs. A parallel edit can change the roll rule or the dates
        between the warm-up and the lock; the lock is then dropped, the
        calendar is warmed for what was just read, and the attempt is
        repeated. When every attempt still sees a change the step is
        refused rather than run with a calendar that would reach the
        network while the row is locked.
        """
        starts = [operation.start_date, *start_dates]
        rules = [operation.roll_rule, *roll_rules]
        conflicts = constants.ZERO
        extra_years = constants.ZERO
        while conflicts < constants.PRODUCTION_CALENDAR_PREPARATION_ATTEMPTS:
            self._prepare_calendar(
                start_dates=starts,
                roll_rules=rules,
                today=today,
                until=until,
            )
            try:
                with transaction.atomic():
                    locked = self._lock(operation)
                    if self._calendar_covers(
                        start_dates=[locked.start_date, *start_dates],
                        roll_rules=[locked.roll_rule, *roll_rules],
                        today=today,
                        until=until,
                    ):
                        self._run_step(locked, step)
                        return locked
                    starts = [locked.start_date, *start_dates]
                    rules = [locked.roll_rule, *roll_rules]
                    conflicts += constants.ONE
            except _MissingCalendarYearError as error:
                # Leaving the block rolled the step back. A year the rule
                # needed is loaded outside the transaction, and the step is
                # repeated: this is not a conflict between two writers, so
                # it does not spend their attempts.
                extra_years += constants.ONE
                if extra_years >= constants.RECURRING_CALENDAR_EXTRA_YEAR_LIMIT:
                    break
                self._prepare_calendar_years(error.year)
        raise ValidationError(constants.RECURRING_SCHEDULE_CHANGED_MESSAGE)

    def _run_step(
        self,
        locked: RecurringOperation,
        step: 'Callable[[RecurringOperation], None]',
    ) -> None:
        """Run the step with the calendar barred from the network.

        Under the row lock a year must never be loaded: loading may wait
        for the network and would hold the schedule meanwhile. The calendar
        is wrapped for the duration of the step, so a year that was not
        prepared before the lock is reported instead of fetched.
        """
        inner = self._calendar
        self._calendar = _PreparedOnlyCalendar(
            inner=inner,
            allowed_years=frozenset(self._prepared_years),
        )
        try:
            step(locked)
        finally:
            self._calendar = inner

    def _prepare_calendar_years(self, year: int) -> None:
        """Load one whole year after a locked step turned out to need it."""
        self._calendar.prepare(
            date(year, constants.ONE, constants.ONE),
            date(year, constants.TWELVE, constants.THIRTY_ONE),
        )
        self._prepared_years.add(year)

    def _lock(self, operation: RecurringOperation) -> RecurringOperation:
        """Read the schedule again under a row lock.

        Everything the caller decided came from a snapshot; the state that
        is about to be changed has to be read inside the lock, or a pause
        committed a moment ago would be undone by writing on top of it.
        """
        return self._recurring_repository.get_for_update(operation.pk)

    @staticmethod
    def _calendar_window(
        start_dates: Sequence[date],
        today: date,
        until: date | None = None,
    ) -> tuple[date, date]:
        """The days the roll rule may look at around the schedule.

        The window reaches past both ends by the roll search margin: a
        preceding roll can move the first of January into December of the
        previous year, and that year has to be loaded before the lock. It
        ends at the horizon because a schedule that starts beyond it plans
        nothing before it, and it never leaves the representable range.
        """
        margin = constants.PRODUCTION_CALENDAR_ROLL_SEARCH_MARGIN_DAYS
        first = _shift_day(min([*start_dates, today]), -margin)
        last = _shift_day(until or horizon_end(today), margin)
        return first, last

    def _prepare_calendar(
        self,
        *,
        start_dates: Sequence[date],
        roll_rules: Sequence[str],
        today: date,
        until: date | None = None,
    ) -> None:
        """Load the calendar for the years the work will touch.

        The lookup may wait for the network, so it happens before the
        transaction and its row lock: a slow calendar must not hold a
        schedule the user is editing.
        """
        if all(rule == RollRule.NONE for rule in roll_rules):
            return
        first, last = self._calendar_window(start_dates, today, until)
        self._calendar.prepare(first, last)
        self._prepared_years.update(range(first.year, last.year + 1))

    def _calendar_covers(
        self,
        *,
        start_dates: Sequence[date],
        roll_rules: Sequence[str],
        today: date,
        until: date | None = None,
    ) -> bool:
        """Whether every year the locked rule needs was already loaded."""
        if all(rule == RollRule.NONE for rule in roll_rules):
            return True
        first, last = self._calendar_window(start_dates, today, until)
        needed = set(range(first.year, last.year + 1))
        return needed <= self._prepared_years

    def _restore_the_past(
        self,
        operation: RecurringOperation,
        today: date,
    ) -> None:
        """Store the dates that already arrived, under the current terms.

        The search ends where a past date stops being possible. Only a
        preceding roll can move a schedule date backwards, and any date
        from the first working day at or after today onwards is a working
        day itself, so it never lands before today; every earlier date may.
        The previous edit's lower bound still applies, so the dates that
        already belong to the new terms are not recreated as overdue.
        """
        self._materialise(
            operation,
            today,
            until=self._anchor_search_end(operation, today),
            not_before=operation.effective_from,
            before=today,
        )

    def _anchor_search_end(
        self,
        operation: RecurringOperation,
        today: date,
    ) -> date:
        """The last schedule date that can still become a past date."""
        if operation.roll_rule != RollRule.PRECEDING:
            return _shift_day(today, -constants.ONE)
        return _shift_day(self._first_working_day(today), -constants.ONE)

    def _first_working_day(self, day: date) -> date:
        """The first day at or after ``day`` the calendar keeps working.

        The walk is bounded the way the roll rule itself is: only the edge
        of the representable range stops it, so a long holiday block is
        measured exactly instead of guessed from a margin.
        """
        candidate = day
        while not self._calendar.is_working_day(candidate):
            try:
                candidate += timedelta(days=constants.ONE)
            except OverflowError:
                return day
        return candidate

    def _materialise(
        self,
        operation: RecurringOperation,
        today: date,
        *,
        until: date | None = None,
        not_before: date | None = None,
        before: date | None = None,
    ) -> None:
        """Store the missing dates of one schedule up to the horizon.

        Stored dates are skipped one by one, so a single future date that
        is already fulfilled or skipped never hides the earlier dates still
        missing. A repetition limit counts every date the schedule already
        has — fulfilled, skipped and overdue included — so what is left to
        plan is the limit minus what is stored, not a fresh count from the
        start date. That keeps the total honest across pauses and edits,
        which drop future dates without consuming the limit.
        """
        limit = self._remaining_repetitions(operation)
        if limit == constants.ZERO:
            return
        missing = schedule.occurrences(
            start_date=operation.start_date,
            interval=operation.interval,
            frequency_unit=operation.frequency_unit,
            roll_rule=operation.roll_rule,
            stop_rule=operation.stop_rule,
            stop_date=operation.stop_date,
            repeat_count=(
                None if limit is not None else operation.repeat_count
            ),
            until=until or horizon_end(today),
            calendar=self._calendar,
            skip=set(self._planned_repository.anchor_dates(operation)),
            not_before=not_before,
            before=before,
            limit=limit,
        )
        self._planned_repository.create_many(
            [
                PlannedOperation(
                    recurring=operation,
                    anchor_date=occurrence.anchor_date,
                    due_date=occurrence.due_date,
                    amount=operation.amount,
                    account=operation.account,
                    category=operation.category,
                    currency=operation.account.currency,
                    is_tentative=occurrence.is_tentative,
                )
                for occurrence in missing
            ],
        )

    def _remaining_repetitions(
        self,
        operation: RecurringOperation,
    ) -> int | None:
        """How many more dates the repetition limit still allows."""
        repeat_count = operation.repeat_count
        if operation.stop_rule != StopRule.AFTER_COUNT or repeat_count is None:
            return None
        stored = self._planned_repository.count_for(operation)
        return max(constants.ZERO, repeat_count - stored)

    def _reject_a_finished_schedule(
        self,
        operation: RecurringOperation,
        next_date: date,
    ) -> None:
        """Refuse to continue a schedule its own terms already ended."""
        stop_date = operation.stop_date
        if (
            operation.stop_rule == StopRule.UNTIL_DATE
            and stop_date is not None
            and next_date > stop_date
        ):
            raise ValidationError(
                constants.RECURRING_RESUME_AFTER_STOP_DATE_MESSAGE,
            )
        if self._remaining_repetitions(operation) == constants.ZERO:
            raise ValidationError(
                constants.RECURRING_RESUME_EXHAUSTED_MESSAGE,
            )

    def _refresh_tentative(
        self,
        operation: RecurringOperation,
        today: date,
    ) -> bool:
        """Recompute future dates a more complete calendar may certify.

        A date planned against a calendar that did not yet know the year's
        holidays is marked tentative. Once the official data arrives the
        future dates are recomputed and lose the mark; the dates that
        already arrived are history and stay as they were. Each row is
        rewritten only while it is still an expected future date of a
        tentative roll.

        A recomputed date that falls before ``effective_from`` is dropped
        instead of moved: that phase of the schedule starts later, and the
        freed repetition belongs to a date the user may still see. Returns
        whether anything was dropped, so the caller can plan again.
        """
        if operation.roll_rule == RollRule.NONE:
            return False
        effective_from = operation.effective_from
        dropped = False
        for row in self._planned_repository.tentative_for(operation, today):
            due_date, is_tentative = schedule.roll_to_working_day(
                row.anchor_date,
                operation.roll_rule,
                self._calendar,
            )
            if due_date == row.due_date and is_tentative == row.is_tentative:
                continue
            if effective_from is not None and due_date < effective_from:
                # A date the rule can no longer keep in this phase goes, but
                # only once the calendar confirms it: while the roll is still
                # tentative the official data may yet move it back into the
                # phase, so the date waits instead of spending a repetition.
                if not is_tentative:
                    dropped = (
                        self._planned_repository.delete_tentative(row.pk)
                        or dropped
                    )
                continue
            self._planned_repository.update_tentative_date(
                row.pk,
                due_date=due_date,
                is_tentative=is_tentative,
                today=today,
            )
        return dropped

    @staticmethod
    def _upcoming_end(today: date) -> date:
        return today + timedelta(days=constants.RECURRING_UPCOMING_DAYS)

    @staticmethod
    def _totals(rows: 'Sequence[PlannedOperation]') -> list[CurrencyAmount]:
        """Sum rows per currency the date was planned in, never across."""
        totals: dict[str, Decimal] = defaultdict(Decimal)
        for row in rows:
            totals[row.currency] += row.amount
        return [
            CurrencyAmount(currency=currency, amount=amount)
            for currency, amount in sorted(totals.items())
        ]

    @staticmethod
    def _group(
        rows: 'Sequence[PlannedOperation]',
        today: date,
    ) -> list[PlannedGroup]:
        """Overdue dates first, then one group per month."""
        overdue = [
            row
            for row in rows
            if row.status == PlannedOperationStatus.EXPECTED
            and row.due_date < today
        ]
        groups: list[PlannedGroup] = []
        if overdue:
            groups.append(
                PlannedGroup(
                    label=str(OVERDUE_LABEL),
                    is_overdue=True,
                    rows=overdue,
                ),
            )
        by_month: dict[tuple[int, int], list[PlannedOperation]] = {}
        for row in rows:
            if row.status == PlannedOperationStatus.EXPECTED and (
                row.due_date < today
            ):
                continue
            by_month.setdefault(
                (row.due_date.year, row.due_date.month),
                [],
            ).append(row)
        for (year, month), month_rows in sorted(by_month.items()):
            groups.append(
                PlannedGroup(
                    label=_('%(month)s %(year)s')
                    % {
                        'month': constants.MONTH_NAMES[month],
                        'year': year,
                    },
                    is_overdue=False,
                    rows=month_rows,
                ),
            )
        return groups

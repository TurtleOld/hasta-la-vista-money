"""Recurring schedules: creation, lazy materialisation and the board.

Materialisation happens on read, not on a timer: whenever the screen is
opened, every active schedule is walked from its start date up to the
horizon and the missing dates are stored. A user who has been away for
months therefore gets the periods that already arrived, still expected,
and decides himself what happened to them.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from hasta_la_vista_money import constants
from hasta_la_vista_money.recurring import schedule
from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
    RecurringOperationStatus,
)
from hasta_la_vista_money.recurring.types import (
    CurrencyAmount,
    PlannedGroup,
    RecurringBoard,
)
from hasta_la_vista_money.transactions.models import TransactionType

if TYPE_CHECKING:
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


def horizon_end(today: date) -> date:
    """Last date planned ahead of today."""
    return schedule.add_months(today, constants.RECURRING_HORIZON_MONTHS)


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

    def build_board(
        self,
        *,
        users: Iterable['User'],
        statuses: Sequence[str],
        rule_status: str | None,
        today: date,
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
            self.ensure_planned(operation, today)

        planned = list(
            self._planned_repository.list_for_users(
                readable_users,
                statuses=[PlannedOperationStatus.EXPECTED],
            ),
        )
        shown = list(
            self._planned_repository.list_for_users(
                readable_users,
                statuses=statuses,
            ),
        )
        return RecurringBoard(
            active_rules=len(active),
            visible_rules=[
                operation
                for operation in operations
                if rule_status is None or operation.status == rule_status
            ],
            groups=self._group(shown, today),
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
    ) -> None:
        """Store the dates this schedule reached but has not stored yet."""
        last_anchor = self._recurring_repository.last_anchor_date(operation)
        missing = schedule.occurrences(
            start_date=operation.start_date,
            interval=operation.interval,
            frequency_unit=operation.frequency_unit,
            roll_rule=operation.roll_rule,
            stop_rule=operation.stop_rule,
            stop_date=operation.stop_date,
            repeat_count=operation.repeat_count,
            until=horizon_end(today),
            calendar=self._calendar,
            after=last_anchor,
        )
        self._planned_repository.create_many(
            [
                PlannedOperation(
                    recurring=operation,
                    anchor_date=occurrence.anchor_date,
                    due_date=occurrence.due_date,
                    amount=operation.amount,
                    is_tentative=occurrence.is_tentative,
                )
                for occurrence in missing
            ],
        )

    @staticmethod
    def _upcoming_end(today: date) -> date:
        return today + timedelta(days=constants.RECURRING_UPCOMING_DAYS)

    @staticmethod
    def _totals(rows: 'Sequence[PlannedOperation]') -> list[CurrencyAmount]:
        """Sum rows per account currency, never across currencies."""
        totals: dict[str, Decimal] = defaultdict(Decimal)
        for row in rows:
            totals[row.recurring.account.currency] += row.amount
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

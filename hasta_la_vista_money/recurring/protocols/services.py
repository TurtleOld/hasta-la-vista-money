"""What the views of the recurring screen may ask for."""

from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from hasta_la_vista_money.recurring.models import (
        PlannedOperation,
        RecurringOperation,
    )
    from hasta_la_vista_money.recurring.schedule import Occurrence
    from hasta_la_vista_money.recurring.types import (
        MovementCandidates,
        MovementCriteria,
        PlannedMatch,
        RecurringBoard,
    )
    from hasta_la_vista_money.transactions.models import Transaction
    from hasta_la_vista_money.users.models import User


class RecurringOperationServiceProtocol(Protocol):
    """Recurring schedules as the screen and the form see them."""

    def create(
        self,
        user: 'User',
        values: Mapping[str, Any],
    ) -> 'RecurringOperation':
        """Store a new schedule."""
        ...

    def get_owned(self, user: 'User') -> 'QuerySet[RecurringOperation]':
        """The schedules one user may change."""
        ...

    def upcoming(
        self,
        operation: 'RecurringOperation',
        today: date,
        *,
        limit: int,
    ) -> 'QuerySet[PlannedOperation]':
        """The nearest dates a saved schedule already promises."""
        ...

    def update(
        self,
        operation: 'RecurringOperation',
        values: Mapping[str, Any],
        today: date,
    ) -> 'RecurringOperation':
        """Apply edited terms to the dates that have not arrived yet."""
        ...

    def pause(self, operation: 'RecurringOperation', today: date) -> None:
        """Stop planning future dates."""
        ...

    def resume(
        self,
        operation: 'RecurringOperation',
        next_date: date,
        today: date,
    ) -> None:
        """Plan the remaining repetitions from a new first date."""
        ...

    def complete(self, operation: 'RecurringOperation', today: date) -> None:
        """Finish the schedule, keeping its history."""
        ...

    def ensure_planned(
        self,
        operation: 'RecurringOperation',
        today: date,
        *,
        end_date: date | None = None,
        horizon_end: date | None = None,
    ) -> None:
        """Store the dates the schedule reached but has not stored yet."""
        ...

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
    ) -> 'RecurringBoard':
        """Materialise what is missing and assemble the screen."""
        ...

    def preview(
        self,
        values: Mapping[str, Any],
        today: date,
    ) -> 'list[Occurrence]':
        """Return the next planned dates a not yet saved rule would have."""
        ...

    def calendar_events(
        self,
        *,
        users: Iterable['User'],
        today: date,
        months: int,
    ) -> list[dict[str, Any]]:
        """Materialise the horizon and describe the dates it still expects."""
        ...


class PlannedOperationActionServiceProtocol(Protocol):
    """What the user does with one planned date of a schedule."""

    def candidates(
        self,
        user: 'User',
        planned_id: int,
        search: str = '',
        page: int = 1,
    ) -> 'MovementCandidates':
        """One page of the movements the owner may link to this date."""
        ...

    def confirm(
        self,
        user: 'User',
        planned_id: int,
        values: Mapping[str, Any],
    ) -> 'PlannedOperation':
        """Create the movement the user confirmed and close the date."""
        ...

    def confirm_matching(
        self,
        user: 'User',
        planned_id: int,
        values: Mapping[str, Any],
    ) -> 'PlannedOperation':
        """Create the movement and close the date it was proposed for.

        The proposal is checked again under the lock: the movement has to
        still fit the date the matcher offered it for.
        """
        ...

    def skip(self, user: 'User', planned_id: int) -> None:
        """Mark a waiting date as skipped."""
        ...

    def restore(self, user: 'User', planned_id: int) -> None:
        """Return a skipped date to waiting."""
        ...

    def link(
        self,
        user: 'User',
        planned_id: int,
        movement_id: int,
    ) -> 'PlannedOperation':
        """Close a waiting date with an existing movement."""
        ...

    def link_matching(
        self,
        user: 'User',
        planned_id: int,
        movement_id: int,
    ) -> 'PlannedOperation':
        """Close a date a proposal was made for, if the movement still fits.

        The proposal is checked again under the lock: the movement has to
        still fit the date it was proposed for.
        """
        ...

    def unlink(self, user: 'User', planned_id: int) -> None:
        """Take the link off a closed date."""
        ...


class PlannedMatchServiceProtocol(Protocol):
    """What may be proposed as the movement of a planned date.

    Nothing in this protocol links anything: a proposal only ever becomes a
    pairing through :class:`PlannedOperationActionServiceProtocol`.
    """

    def suggestions(self, users: Iterable['User']) -> 'list[PlannedMatch]':
        """The best movement for each waiting date of the given users."""
        ...

    def matches_for_movement(
        self,
        user: 'User',
        criteria: 'MovementCriteria',
    ) -> 'list[PlannedOperation]':
        """The waiting dates the movement being typed may be closing."""
        ...

    def proposals_for_criteria(
        self,
        user: 'User',
        criteria: 'Mapping[int, MovementCriteria]',
    ) -> 'dict[int, PlannedOperation]':
        """The waiting date each movement about to be posted may close."""
        ...

    def proposals_for_movements(
        self,
        user: 'User',
        movements: 'Sequence[Transaction]',
    ) -> 'dict[int, PlannedMatch]':
        """The waiting date each recorded movement may close."""
        ...

    def dismiss(
        self,
        user: 'User',
        planned_id: int,
        movement_id: int,
    ) -> None:
        """Keep a pairing out of the proposals for good."""
        ...

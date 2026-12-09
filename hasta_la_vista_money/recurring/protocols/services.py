"""What the views of the recurring screen may ask for."""

from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from hasta_la_vista_money.recurring.models import (
        PlannedOperation,
        RecurringOperation,
    )
    from hasta_la_vista_money.recurring.schedule import Occurrence
    from hasta_la_vista_money.recurring.types import (
        MovementCandidates,
        RecurringBoard,
    )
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

    def build_board(
        self,
        *,
        users: Iterable['User'],
        statuses: Sequence[str],
        rule_status: str | None,
        today: date,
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

    def unlink(self, user: 'User', planned_id: int) -> None:
        """Take the link off a closed date."""
        ...

from collections.abc import Collection, Sequence
from datetime import date, datetime
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.models import (
        NotificationPreference,
    )
    from hasta_la_vista_money.notifications.types import RuleNotification
    from hasta_la_vista_money.users.models import User


class ObligationRuleProtocol(Protocol):
    kind: str
    preference_flag: str
    aggregates_owners: bool
    family_enabled: bool

    def evaluate(
        self,
        owners: Sequence['User'],
        preference: 'NotificationPreference',
        today: date,
        *,
        now: datetime | None = None,
        is_family: bool = False,
    ) -> 'list[RuleNotification]': ...


class NotificationEvaluationServiceProtocol(Protocol):
    def evaluate_user(
        self,
        user: 'User',
        *,
        now: datetime | None = None,
        kinds: Collection[str] | None = None,
    ) -> int: ...

    def evaluate_all(
        self,
        *,
        batch_size: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, int]: ...

"""Protocol interfaces for notification delivery channels and dispatch."""

from datetime import datetime
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.models import (
        Notification,
        NotificationPreference,
    )
    from hasta_la_vista_money.notifications.types import (
        DailyDigestPayload,
        DeliveryResult,
        WeeklySummaryPayload,
    )
    from hasta_la_vista_money.users.models import User


class NotificationChannelProtocol(Protocol):
    channel_name: str

    def is_configured(self) -> bool: ...

    def is_enabled_for(
        self,
        user: 'User',
        preference: 'NotificationPreference',
    ) -> bool: ...

    def send_instant(
        self,
        user: 'User',
        preference: 'NotificationPreference',
        notification: 'Notification',
        *,
        text: str,
        action_url: str,
        hide_amounts: bool,
    ) -> 'DeliveryResult': ...

    def send_daily_digest(
        self,
        user: 'User',
        preference: 'NotificationPreference',
        digest: 'DailyDigestPayload',
    ) -> 'DeliveryResult': ...

    def send_weekly_summary(
        self,
        user: 'User',
        preference: 'NotificationPreference',
        summary: 'WeeklySummaryPayload',
    ) -> 'DeliveryResult': ...


class NotificationDispatchServiceProtocol(Protocol):
    def dispatch_pending(
        self,
        *,
        batch_size: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, int]: ...

    def dispatch_for_user(
        self,
        user: 'User',
        *,
        now: datetime | None = None,
    ) -> dict[str, int]: ...

"""What the notification views and rules may ask for."""

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from hasta_la_vista_money.notifications.models import (
        Notification,
        NotificationPreference,
    )
    from hasta_la_vista_money.users.models import User, UserSession


class NotificationServiceProtocol(Protocol):
    def upsert_notification(
        self,
        user: 'User',
        *,
        kind: str,
        severity: str,
        dedup_key: str,
        title: str,
        message: str,
        masked_message: str = '',
        action_url: str = '',
        action_label: str = '',
        currency: str = '',
        payload: Mapping[str, Any] | None = None,
        now: datetime | None = None,
    ) -> 'Notification': ...

    def resolve_missing(
        self,
        user: 'User',
        kind: str,
        active_dedup_keys: Iterable[str],
        now: datetime | None = None,
    ) -> int: ...

    def resolve_by_key(
        self,
        user: 'User',
        dedup_key: str,
        now: datetime | None = None,
    ) -> int: ...

    def mark_read(
        self,
        user: 'User',
        notification_id: int,
    ) -> 'Notification': ...

    def reactivate_expired_snoozes(
        self,
        user: 'User',
        now: datetime | None = None,
    ) -> int: ...

    def mark_all_read(self, user: 'User') -> int: ...

    def snooze(
        self,
        user: 'User',
        notification_id: int,
        days: int = 1,
    ) -> 'Notification': ...

    def dismiss(
        self,
        user: 'User',
        notification_id: int,
    ) -> 'Notification': ...

    def unread_count(self, user: 'User') -> int: ...

    def list_for_user(
        self,
        user: 'User',
        *,
        filter_name: str = 'actual',
        limit: int | None = None,
    ) -> 'QuerySet[Notification]': ...

    def get_preferences(self, user: 'User') -> 'NotificationPreference': ...


class NewLoginNotificationServiceProtocol(Protocol):
    """Immediate in-app and Telegram notification for a new-device login."""

    def notify_new_login(
        self,
        user: 'User',
        session: 'UserSession',
    ) -> 'Notification': ...

    def deliver_telegram_alerts(
        self,
        user: 'User',
        session: 'UserSession',
    ) -> None: ...

"""Repositories of the notifications domain."""

from hasta_la_vista_money.notifications.repositories.notification_repository import (  # noqa: E501
    NotificationRepository,
)
from hasta_la_vista_money.notifications.repositories.preference_repository import (  # noqa: E501
    NotificationPreferenceRepository,
)

__all__ = [
    'NotificationPreferenceRepository',
    'NotificationRepository',
]

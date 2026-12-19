from typing import TYPE_CHECKING

from hasta_la_vista_money.notifications.models import NotificationPreference

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


class NotificationPreferenceRepository:
    def get_or_create(self, user: 'User') -> NotificationPreference:
        preference, _ = NotificationPreference.objects.get_or_create(
            user=user,
        )
        return preference

    def get_existing(self, user: 'User') -> NotificationPreference | None:
        return NotificationPreference.objects.filter(user=user).first()

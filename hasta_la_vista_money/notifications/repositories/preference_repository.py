from hasta_la_vista_money.notifications.models import NotificationPreference
from hasta_la_vista_money.users.models import User


class NotificationPreferenceRepository:
    def get_or_create(self, user: User) -> NotificationPreference:
        preference, _ = NotificationPreference.objects.get_or_create(
            user=user,
        )
        return preference

    def get_existing(self, user: User) -> NotificationPreference | None:
        return NotificationPreference.objects.filter(user=user).first()

    def active_user_batch(self, last_pk: int, batch_size: int) -> list[User]:
        return list(
            User.objects.filter(
                pk__gt=last_pk,
                is_active=True,
            ).order_by('pk')[:batch_size],
        )

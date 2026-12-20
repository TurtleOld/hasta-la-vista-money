from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationPreference,
)
from hasta_la_vista_money.notifications.repositories import (
    NotificationPreferenceRepository,
    NotificationRepository,
)
from hasta_la_vista_money.notifications.repositories.notification_repository import (  # noqa: E501
    is_family_notification_accessible,
)
from hasta_la_vista_money.users.services.groups import readable_users

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User

SNOOZE_DAYS: Final = frozenset({1, 3})
CONTROL_CHAR_EXCLUSIVE_MAX: Final = 32
DELETE_CONTROL_CHAR: Final = 127
UPSERT_UPDATE_FIELDS: Final = (
    'kind',
    'severity',
    'title',
    'message',
    'masked_message',
    'action_url',
    'action_label',
    'currency',
    'payload',
    'status',
    'occurrence_version',
    'resolved_at',
    'snoozed_until',
    'updated_at',
)


def _validate_action_url(action_url: str) -> None:
    if not action_url:
        return
    if any(
        ord(ch) < CONTROL_CHAR_EXCLUSIVE_MAX or ord(ch) == DELETE_CONTROL_CHAR
        for ch in action_url
    ):
        raise ValidationError(
            _('Ссылка действия должна быть внутренним путём.'),
        )
    if not action_url.startswith('/') or action_url.startswith(('//', '/\\')):
        raise ValidationError(
            _('Ссылка действия должна быть внутренним путём.'),
        )


class NotificationService:
    def __init__(
        self,
        notification_repository: NotificationRepository,
        preference_repository: NotificationPreferenceRepository,
    ) -> None:
        self.notification_repository = notification_repository
        self.preference_repository = preference_repository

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
    ) -> Notification:
        _validate_action_url(action_url)
        now = now or timezone.now()
        content: dict[str, Any] = {
            'kind': kind,
            'severity': severity,
            'title': title,
            'message': message,
            'masked_message': masked_message,
            'action_url': action_url,
            'action_label': action_label,
            'currency': currency,
            'payload': dict(payload or {}),
        }
        with transaction.atomic():
            notification, created = self.notification_repository.get_or_create(
                user,
                dedup_key,
                defaults={
                    **content,
                    'status': Notification.Status.ACTIVE,
                },
            )
            if created:
                return notification
            notification = self.notification_repository.get_by_key_for_update(
                user,
                dedup_key,
            )
            if notification.status == Notification.Status.DISMISSED:
                return notification
            for field_name, value in content.items():
                setattr(notification, field_name, value)
            if notification.status == Notification.Status.RESOLVED:
                notification.status = Notification.Status.ACTIVE
                notification.resolved_at = None
                notification.occurrence_version += 1
            elif notification.status == Notification.Status.SNOOZED and (
                notification.snoozed_until is None
                or notification.snoozed_until <= now
            ):
                notification.status = Notification.Status.ACTIVE
                notification.snoozed_until = None
            return self.notification_repository.save_fields(
                notification,
                UPSERT_UPDATE_FIELDS,
            )

    def resolve_missing(
        self,
        user: 'User',
        kind: str,
        active_dedup_keys: Iterable[str],
        now: datetime | None = None,
    ) -> int:
        return self.notification_repository.resolve_missing(
            user,
            kind,
            set(active_dedup_keys),
            now or timezone.now(),
        )

    def resolve_by_key(
        self,
        user: 'User',
        dedup_key: str,
        now: datetime | None = None,
    ) -> int:
        return self.notification_repository.resolve_by_key(
            user,
            dedup_key,
            now or timezone.now(),
        )

    def mark_read(
        self,
        user: 'User',
        notification_id: int,
    ) -> Notification:
        with transaction.atomic():
            notification = self.notification_repository.get_owned_for_update(
                user,
                notification_id,
            )
            self._ensure_family_accessible(user, notification)
            now = timezone.now()
            if notification.status in (
                Notification.Status.ACTIVE,
                Notification.Status.SNOOZED,
            ):
                notification.status = Notification.Status.READ
                notification.read_at = now
                notification.snoozed_until = None
                return self.notification_repository.save_fields(
                    notification,
                    ['status', 'read_at', 'snoozed_until', 'updated_at'],
                )
            if (
                notification.status == Notification.Status.READ
                and notification.read_at is None
            ):
                notification.read_at = now
                return self.notification_repository.save_fields(
                    notification,
                    ['read_at', 'updated_at'],
                )
            return notification

    def reactivate_expired_snoozes(
        self,
        user: 'User',
        now: datetime | None = None,
    ) -> int:
        return self.notification_repository.reactivate_expired_snoozes(
            user,
            now or timezone.now(),
        )

    def mark_all_read(self, user: 'User') -> int:
        return self.notification_repository.mark_all_read(
            user,
            timezone.now(),
            accessible_family_ids=self._accessible_family_ids(user),
        )

    def snooze(
        self,
        user: 'User',
        notification_id: int,
        days: int = 1,
    ) -> Notification:
        if days not in SNOOZE_DAYS:
            raise ValidationError(
                _('Отложить уведомление можно на 1 или 3 дня.'),
            )
        with transaction.atomic():
            notification = self.notification_repository.get_owned_for_update(
                user,
                notification_id,
            )
            self._ensure_family_accessible(user, notification)
            if notification.status in (
                Notification.Status.DISMISSED,
                Notification.Status.RESOLVED,
            ):
                return notification
            notification.status = Notification.Status.SNOOZED
            notification.snoozed_until = timezone.now() + timedelta(days=days)
            return self.notification_repository.save_fields(
                notification,
                ['status', 'snoozed_until', 'updated_at'],
            )

    def dismiss(
        self,
        user: 'User',
        notification_id: int,
    ) -> Notification:
        with transaction.atomic():
            notification = self.notification_repository.get_owned_for_update(
                user,
                notification_id,
            )
            self._ensure_family_accessible(user, notification)
            if notification.status in (
                Notification.Status.DISMISSED,
                Notification.Status.RESOLVED,
            ):
                return notification
            notification.status = Notification.Status.DISMISSED
            notification.snoozed_until = None
            return self.notification_repository.save_fields(
                notification,
                ['status', 'snoozed_until', 'updated_at'],
            )

    @staticmethod
    def _accessible_family_ids(user: 'User') -> set[int]:
        return {
            member.pk for member in readable_users(user, constants.FAMILY_SCOPE)
        }

    def _ensure_family_accessible(
        self,
        user: 'User',
        notification: Notification,
    ) -> None:
        accessible_family_ids = self._accessible_family_ids(user)
        if not is_family_notification_accessible(
            notification.payload,
            accessible_family_ids,
        ):
            raise Notification.DoesNotExist

    def unread_count(self, user: 'User') -> int:
        return self.notification_repository.unread_count(
            user,
            timezone.now(),
            accessible_family_ids=self._accessible_family_ids(user),
        )

    def list_for_user(
        self,
        user: 'User',
        *,
        filter_name: str = 'actual',
        limit: int | None = None,
    ) -> QuerySet[Notification]:
        return self.notification_repository.list_for_user(
            user,
            filter_name=filter_name,
            now=timezone.now(),
            limit=limit,
            accessible_family_ids=self._accessible_family_ids(user),
        )

    def get_preferences(self, user: 'User') -> NotificationPreference:
        return self.preference_repository.get_or_create(user)

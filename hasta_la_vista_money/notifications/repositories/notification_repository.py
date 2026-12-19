from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from django.db.models import Q, QuerySet

from hasta_la_vista_money.notifications.models import Notification

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User

UNRESOLVED_STATUSES = (
    Notification.Status.ACTIVE,
    Notification.Status.READ,
    Notification.Status.SNOOZED,
)


def _expired_snooze(now: datetime) -> Q:
    return Q(status=Notification.Status.SNOOZED) & (
        Q(snoozed_until__lte=now) | Q(snoozed_until__isnull=True)
    )


def _unread_filter(now: datetime) -> Q:
    return Q(status=Notification.Status.ACTIVE) | _expired_snooze(now)


class NotificationRepository:
    def get_or_create(
        self,
        user: 'User',
        dedup_key: str,
        defaults: dict[str, Any],
    ) -> tuple[Notification, bool]:
        return Notification.objects.get_or_create(
            user=user,
            dedup_key=dedup_key,
            defaults=defaults,
        )

    def get_by_key_for_update(
        self,
        user: 'User',
        dedup_key: str,
    ) -> Notification:
        return (
            Notification.objects.select_for_update(of=('self',))
            .order_by('pk')
            .get(user=user, dedup_key=dedup_key)
        )

    def get_owned_for_update(
        self,
        user: 'User',
        notification_id: int,
    ) -> Notification:
        return (
            Notification.objects.select_for_update(of=('self',))
            .order_by('pk')
            .get(pk=notification_id, user=user)
        )

    def save_fields(
        self,
        notification: Notification,
        fields: Iterable[str],
    ) -> Notification:
        notification.save(update_fields=list(fields))
        return notification

    def list_for_user(
        self,
        user: 'User',
        *,
        filter_name: str,
        now: datetime,
        limit: int | None = None,
    ) -> QuerySet[Notification]:
        if filter_name == 'actual':
            condition = Q(
                status__in=(
                    Notification.Status.ACTIVE,
                    Notification.Status.READ,
                ),
            ) | _expired_snooze(now)
        elif filter_name == 'read':
            condition = Q(status=Notification.Status.READ)
        elif filter_name == 'snoozed':
            condition = Q(
                status=Notification.Status.SNOOZED,
                snoozed_until__gt=now,
            )
        elif filter_name in {'archive', 'history'}:
            condition = Q(
                status__in=(
                    Notification.Status.DISMISSED,
                    Notification.Status.RESOLVED,
                ),
            )
        else:
            message = f'Unknown notification filter: {filter_name}'
            raise ValueError(message)
        queryset = (
            Notification.objects.filter(user=user)
            .filter(
                condition,
            )
            .order_by('-created_at', '-pk')
        )
        if limit is not None:
            return queryset[:limit]
        return queryset

    def unread_count(self, user: 'User', now: datetime) -> int:
        return (
            Notification.objects.filter(user=user)
            .filter(
                _unread_filter(now),
            )
            .count()
        )

    def mark_all_read(self, user: 'User', now: datetime) -> int:
        return (
            Notification.objects.filter(user=user)
            .filter(
                _unread_filter(now),
            )
            .update(
                status=Notification.Status.READ,
                read_at=now,
                snoozed_until=None,
                updated_at=now,
            )
        )

    def resolve_missing(
        self,
        user: 'User',
        kind: str,
        active_dedup_keys: set[str],
        now: datetime,
    ) -> int:
        queryset = Notification.objects.filter(
            user=user,
            kind=kind,
            status__in=UNRESOLVED_STATUSES,
        )
        if active_dedup_keys:
            queryset = queryset.exclude(dedup_key__in=active_dedup_keys)
        return queryset.update(
            status=Notification.Status.RESOLVED,
            resolved_at=now,
            snoozed_until=None,
            updated_at=now,
        )

    def resolve_by_key(
        self,
        user: 'User',
        dedup_key: str,
        now: datetime,
    ) -> int:
        return Notification.objects.filter(
            user=user,
            dedup_key=dedup_key,
            status__in=UNRESOLVED_STATUSES,
        ).update(
            status=Notification.Status.RESOLVED,
            resolved_at=now,
            snoozed_until=None,
            updated_at=now,
        )

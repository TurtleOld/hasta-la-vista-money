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
_SCHEDULED_DELIVERY_EXCLUDED_KINDS = (Notification.Kind.NEW_LOGIN,)


def _expired_snooze(now: datetime) -> Q:
    return Q(status=Notification.Status.SNOOZED) & (
        Q(snoozed_until__lte=now) | Q(snoozed_until__isnull=True)
    )


def _unread_filter(now: datetime) -> Q:
    return Q(status=Notification.Status.ACTIVE) | _expired_snooze(now)


def _payload_member_ids(payload: Any) -> set[int]:
    if not isinstance(payload, dict):
        return set()
    members: set[int] = set()
    raw_members = payload.get('family_member_ids')
    if isinstance(raw_members, (list, tuple, set)):
        for item in raw_members:
            if isinstance(item, int) and not isinstance(item, bool):
                members.add(item)
    owner_id = payload.get('owner_id')
    if isinstance(owner_id, int) and not isinstance(owner_id, bool):
        members.add(owner_id)
    return members


def is_family_notification_accessible(
    payload: Any,
    accessible_family_ids: set[int] | None,
) -> bool:
    if accessible_family_ids is None:
        return True
    members = _payload_member_ids(payload)
    is_family = isinstance(payload, dict) and bool(payload.get('is_family'))
    if is_family and not members:
        return False
    return not (members and not members.issubset(accessible_family_ids))


def _exclude_unreadable_family(
    queryset: QuerySet[Notification],
    accessible_family_ids: set[int] | None,
) -> QuerySet[Notification]:
    if accessible_family_ids is None:
        return queryset
    hidden: list[int] = []
    family_rows = queryset.filter(
        Q(payload__is_family=True)
        | Q(payload__has_key='family_member_ids')
        | Q(payload__has_key='owner_id'),
    ).values_list('pk', 'payload')
    for pk, payload in family_rows:
        if not is_family_notification_accessible(
            payload,
            accessible_family_ids,
        ):
            hidden.append(pk)
    if hidden:
        return queryset.exclude(pk__in=hidden)
    return queryset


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
        *,
        accessible_family_ids: set[int] | None = None,
    ) -> Notification:
        notification = (
            Notification.objects.select_for_update(of=('self',))
            .order_by('pk')
            .get(pk=notification_id, user=user)
        )
        if not is_family_notification_accessible(
            notification.payload,
            accessible_family_ids,
        ):
            raise Notification.DoesNotExist
        return notification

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
        accessible_family_ids: set[int] | None = None,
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
        queryset = _exclude_unreadable_family(
            Notification.objects.filter(user=user).filter(condition),
            accessible_family_ids,
        )
        queryset = queryset.order_by('-created_at', '-pk')
        if limit is not None:
            return queryset[:limit]
        return queryset

    def list_active_for_delivery(
        self,
        user: 'User',
        *,
        now: datetime,
        accessible_family_ids: set[int] | None = None,
    ) -> QuerySet[Notification]:
        queryset = (
            Notification.objects.filter(user=user)
            .filter(_unread_filter(now))
            .exclude(kind__in=_SCHEDULED_DELIVERY_EXCLUDED_KINDS)
        )
        return _exclude_unreadable_family(
            queryset,
            accessible_family_ids,
        ).order_by('-created_at', '-pk')

    def get_active_for_delivery(
        self,
        user: 'User',
        notification_id: int,
        *,
        now: datetime,
        accessible_family_ids: set[int] | None = None,
    ) -> Notification | None:
        notification = (
            Notification.objects.filter(
                user=user,
                pk=notification_id,
            )
            .filter(_unread_filter(now))
            .exclude(kind__in=_SCHEDULED_DELIVERY_EXCLUDED_KINDS)
            .first()
        )
        if notification is None:
            return None
        if not is_family_notification_accessible(
            notification.payload,
            accessible_family_ids,
        ):
            return None
        return notification

    def unread_count(
        self,
        user: 'User',
        now: datetime,
        *,
        accessible_family_ids: set[int] | None = None,
    ) -> int:
        queryset = _exclude_unreadable_family(
            Notification.objects.filter(user=user).filter(
                _unread_filter(now),
            ),
            accessible_family_ids,
        )
        return queryset.count()

    def reactivate_expired_snoozes(
        self,
        user: 'User',
        now: datetime,
    ) -> int:
        return (
            Notification.objects.filter(
                user=user,
                status=Notification.Status.SNOOZED,
            )
            .filter(
                Q(snoozed_until__lte=now) | Q(snoozed_until__isnull=True),
            )
            .update(
                status=Notification.Status.ACTIVE,
                snoozed_until=None,
                updated_at=now,
            )
        )

    def mark_all_read(
        self,
        user: 'User',
        now: datetime,
        *,
        accessible_family_ids: set[int] | None = None,
    ) -> int:
        queryset = _exclude_unreadable_family(
            Notification.objects.filter(user=user).filter(
                _unread_filter(now),
            ),
            accessible_family_ids,
        )
        return queryset.update(
            status=Notification.Status.READ,
            read_at=now,
            snoozed_until=None,
            updated_at=now,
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

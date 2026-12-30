from collections.abc import Sequence
from datetime import datetime, timedelta

from django.contrib.auth.models import Group
from django.db import IntegrityError, transaction
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.models import (
    FamilyTelegramAlertLog,
    FamilyTelegramChat,
    FamilyTelegramLinkToken,
    Notification,
    NotificationDeliveryLog,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User


class FamilyTelegramChatRepository:
    def get_by_group(self, group: Group) -> FamilyTelegramChat | None:
        return (
            FamilyTelegramChat.objects.select_related('group', 'connected_by')
            .filter(group=group)
            .first()
        )

    def get_by_group_id(self, group_id: int) -> FamilyTelegramChat | None:
        return (
            FamilyTelegramChat.objects.select_related('group', 'connected_by')
            .filter(group_id=group_id)
            .first()
        )

    def get_by_chat_id(self, chat_id: int) -> FamilyTelegramChat | None:
        return (
            FamilyTelegramChat.objects.select_related('group', 'connected_by')
            .filter(chat_id=chat_id)
            .first()
        )

    def get_active_by_chat_id(self, chat_id: int) -> FamilyTelegramChat | None:
        return (
            FamilyTelegramChat.objects.select_related('group', 'connected_by')
            .filter(chat_id=chat_id, is_active=True)
            .first()
        )

    def get_active_for_alerts(self) -> list[FamilyTelegramChat]:
        return list(
            FamilyTelegramChat.objects.select_related('group')
            .filter(is_active=True, send_family_alerts=True)
            .order_by('pk'),
        )

    def get_active_for_new_login_alerts(
        self,
        user_id: int,
    ) -> list[FamilyTelegramChat]:
        return list(
            FamilyTelegramChat.objects.select_related('group')
            .filter(
                is_active=True,
                send_new_login_alerts=True,
                group__family_memberships__user_id=user_id,
            )
            .distinct()
            .order_by('pk'),
        )

    def get_by_groups(
        self,
        group_ids: Sequence[int],
    ) -> dict[int, FamilyTelegramChat]:
        if not group_ids:
            return {}
        return {
            chat.group_id: chat
            for chat in FamilyTelegramChat.objects.filter(
                group_id__in=group_ids,
            )
        }

    def is_member(self, group_id: int, user: User) -> bool:
        return FamilyGroupMembership.objects.filter(
            group_id=group_id,
            user=user,
        ).exists()

    def is_owner(self, group_id: int, user: User) -> bool:
        return FamilyGroupMembership.objects.filter(
            group_id=group_id,
            user=user,
            role=FamilyGroupMembership.Role.OWNER,
        ).exists()

    def get_family_members(self, group_id: int) -> list[User]:
        return list(
            User.objects.filter(family_memberships__group_id=group_id)
            .distinct()
            .order_by('pk'),
        )

    def bind_chat(
        self,
        group: Group,
        *,
        chat_id: int,
        chat_title: str,
        connected_by: User,
    ) -> FamilyTelegramChat | None:
        clean_title = chat_title.strip()[
            : constants.TELEGRAM_FAMILY_CHAT_TITLE_MAX_LENGTH
        ]
        existing_for_chat = (
            FamilyTelegramChat.objects.select_for_update(of=('self',))
            .order_by('pk')
            .filter(chat_id=chat_id)
            .first()
        )
        if existing_for_chat is not None and (
            existing_for_chat.group_id != group.pk
        ):
            return None
        existing_for_group = (
            FamilyTelegramChat.objects.select_for_update(of=('self',))
            .order_by('pk')
            .filter(group=group)
            .first()
        )
        defaults: dict[str, object] = {
            'chat_id': chat_id,
            'chat_title': clean_title,
            'connected_by': connected_by,
            'is_active': True,
        }
        if (
            existing_for_group is not None
            and existing_for_group.chat_id != chat_id
        ):
            defaults['send_new_login_alerts'] = False
        try:
            family_chat, _ = FamilyTelegramChat.objects.update_or_create(
                group=group,
                defaults=defaults,
            )
        except IntegrityError:
            return None
        return family_chat

    def disconnect_group(self, group: Group) -> bool:
        deleted, _ = FamilyTelegramChat.objects.filter(group=group).delete()
        return deleted > 0

    def deactivate_by_chat_id(self, chat_id: int) -> bool:
        updated = FamilyTelegramChat.objects.filter(
            chat_id=chat_id,
            is_active=True,
        ).update(is_active=False)
        return updated > 0

    def migrate_chat_id(self, old_chat_id: int, new_chat_id: int) -> bool:
        if old_chat_id == new_chat_id or old_chat_id >= 0 or new_chat_id >= 0:
            return False
        try:
            with transaction.atomic():
                if FamilyTelegramChat.objects.filter(
                    chat_id=new_chat_id,
                ).exists():
                    return False
                updated = FamilyTelegramChat.objects.filter(
                    chat_id=old_chat_id,
                ).update(chat_id=new_chat_id)
                return updated > 0
        except IntegrityError:
            return False

    def set_send_family_alerts(
        self,
        group: Group,
        *,
        enabled: bool,
    ) -> FamilyTelegramChat | None:
        return self._set_flag(
            group,
            field='send_family_alerts',
            enabled=enabled,
        )

    def set_send_new_login_alerts(
        self,
        group: Group,
        *,
        enabled: bool,
    ) -> FamilyTelegramChat | None:
        return self._set_flag(
            group,
            field='send_new_login_alerts',
            enabled=enabled,
        )

    @staticmethod
    def _set_flag(
        group: Group,
        *,
        field: str,
        enabled: bool,
    ) -> FamilyTelegramChat | None:
        family_chat = (
            FamilyTelegramChat.objects.select_for_update(of=('self',))
            .order_by('pk')
            .filter(group=group)
            .first()
        )
        if family_chat is None:
            return None
        setattr(family_chat, field, enabled)
        family_chat.save(update_fields=[field, 'updated_at'])
        return family_chat


class FamilyTelegramLinkTokenRepository:
    def create(
        self,
        group: Group,
        created_by: User,
        *,
        token_hash: str,
        expires_at: datetime,
    ) -> FamilyTelegramLinkToken:
        return FamilyTelegramLinkToken.objects.create(
            group=group,
            created_by=created_by,
            token_hash=token_hash,
            expires_at=expires_at,
        )

    def invalidate_unused_for_group(
        self,
        group: Group,
        now: datetime,
    ) -> int:
        return FamilyTelegramLinkToken.objects.filter(
            group=group,
            used_at__isnull=True,
        ).update(used_at=now)

    def get_by_token_hash(
        self,
        token_hash: str,
    ) -> FamilyTelegramLinkToken | None:
        return (
            FamilyTelegramLinkToken.objects.select_related(
                'group',
                'created_by',
            )
            .filter(token_hash=token_hash)
            .first()
        )

    def consume(
        self,
        token_hash: str,
        *,
        expected_user_id: int,
        now: datetime,
    ) -> FamilyTelegramLinkToken | None:
        token = (
            FamilyTelegramLinkToken.objects.select_for_update(of=('self',))
            .select_related('group', 'created_by')
            .order_by('pk')
            .filter(
                token_hash=token_hash,
                created_by_id=expected_user_id,
                used_at__isnull=True,
                expires_at__gt=now,
            )
            .first()
        )
        if token is None:
            return None
        token.used_at = now
        token.save(update_fields=['used_at'])
        return token


class FamilyTelegramAlertLogRepository:
    def claim(
        self,
        family_chat: FamilyTelegramChat,
        *,
        dedup_key: str,
        kind: str,
    ) -> FamilyTelegramAlertLog | None:
        try:
            with transaction.atomic():
                log, created = FamilyTelegramAlertLog.objects.get_or_create(
                    family_chat=family_chat,
                    dedup_key=dedup_key,
                    defaults={
                        'kind': kind,
                        'status': NotificationDeliveryLog.Status.PENDING,
                    },
                )
                return log if created else None
        except IntegrityError:
            return None

    def mark_sent(self, log_id: int, *, sent_at: datetime) -> None:
        FamilyTelegramAlertLog.objects.filter(pk=log_id).update(
            status=NotificationDeliveryLog.Status.SENT,
            sent_at=sent_at,
            error_message='',
        )

    def mark_failed(self, log_id: int, *, error_message: str) -> None:
        FamilyTelegramAlertLog.objects.filter(pk=log_id).update(
            status=NotificationDeliveryLog.Status.FAILED,
            error_message=error_message[
                : constants.NOTIFICATION_DELIVERY_ERROR_MAX_LENGTH
            ],
        )

    def release(self, log_id: int) -> None:
        FamilyTelegramAlertLog.objects.filter(
            pk=log_id,
            status=NotificationDeliveryLog.Status.PENDING,
        ).delete()

    def fail_stale_pending(
        self,
        *,
        now: datetime | None = None,
        lease_minutes: int | None = None,
    ) -> int:
        current = now if now is not None else timezone.now()
        minutes = (
            lease_minutes
            if lease_minutes is not None
            else constants.NOTIFICATION_DELIVERY_PENDING_LEASE_MINUTES
        )
        cutoff = current - timedelta(minutes=minutes)
        return FamilyTelegramAlertLog.objects.filter(
            status=NotificationDeliveryLog.Status.PENDING,
            created_at__lt=cutoff,
        ).update(
            status=NotificationDeliveryLog.Status.FAILED,
            error_message=constants.NOTIFICATION_STALE_PENDING_ERROR,
        )

    def list_active_family_notifications(
        self,
        members: Sequence[User],
        *,
        kinds: frozenset[str],
    ) -> list[Notification]:
        if not members or not kinds:
            return []
        return list(
            Notification.objects.filter(
                user__in=members,
                kind__in=kinds,
                status=Notification.Status.ACTIVE,
                payload__is_family=True,
                payload__is_critical=True,
            ).order_by('created_at', 'pk'),
        )

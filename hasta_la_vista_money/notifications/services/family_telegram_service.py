import hashlib
import secrets
from collections.abc import Sequence
from datetime import timedelta
from html import escape
from typing import TYPE_CHECKING, Any

import structlog
from django.conf import settings
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.models import (
    FamilyTelegramChat,
    FamilyTelegramLinkToken,
    Notification,
    TelegramConnection,
)
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
    format_delivery_error,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.protocols.telegram import (
        TelegramBotClientProtocol,
    )
    from hasta_la_vista_money.notifications.repositories.family_telegram_repository import (  # noqa: E501
        FamilyTelegramAlertLogRepository,
        FamilyTelegramChatRepository,
        FamilyTelegramLinkTokenRepository,
    )
    from hasta_la_vista_money.notifications.repositories.telegram_repository import (  # noqa: E501
        TelegramConnectionRepository,
    )
    from hasta_la_vista_money.users.models import User

logger = structlog.get_logger(__name__)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode('utf-8')).hexdigest()


def _bot_username() -> str:
    return (
        str(getattr(settings, 'TELEGRAM_BOT_USERNAME', '') or '')
        .strip()
        .lstrip('@')
    )


def _format_family_alert_html(
    group_name: str,
    notification: Notification,
) -> str:
    title = escape(notification.title)
    body = escape(notification.message)
    header = escape(group_name)
    return f'<b>[{header}] {title}</b>\n{body}'


def _notification_belongs_to_group(
    notification: Notification,
    member_ids: set[int],
    group_id: int,
) -> bool:
    payload = notification.payload
    if not isinstance(payload, dict):
        return False
    if payload.get('is_family') is not True:
        return False
    if payload.get('is_critical') is not True:
        return False
    payload_group_id = payload.get('group_id')
    if payload_group_id is not None and payload_group_id != group_id:
        return False
    raw_members = payload.get('family_member_ids')
    if not isinstance(raw_members, list) or not raw_members:
        return False
    target_ids = {
        item
        for item in raw_members
        if isinstance(item, int) and not isinstance(item, bool)
    }
    return bool(target_ids) and target_ids == member_ids


class FamilyTelegramChatService:
    def __init__(
        self,
        *,
        chat_repository: 'FamilyTelegramChatRepository',
        token_repository: 'FamilyTelegramLinkTokenRepository',
        alert_log_repository: 'FamilyTelegramAlertLogRepository',
        connection_repository: 'TelegramConnectionRepository',
        bot_client: 'TelegramBotClientProtocol',
    ) -> None:
        self.chat_repository = chat_repository
        self.token_repository = token_repository
        self.alert_log_repository = alert_log_repository
        self.connection_repository = connection_repository
        self.bot_client = bot_client

    def is_configured(self) -> bool:
        return self.bot_client.is_configured()

    def get_by_chat_id(self, chat_id: int) -> FamilyTelegramChat | None:
        return self.chat_repository.get_by_chat_id(chat_id)

    def get_active_by_chat_id(
        self,
        chat_id: int,
    ) -> FamilyTelegramChat | None:
        return self.chat_repository.get_active_by_chat_id(chat_id)

    def get_chats_for_groups(
        self,
        group_ids: Sequence[int],
    ) -> dict[int, FamilyTelegramChat]:
        return self.chat_repository.get_by_groups(group_ids)

    @staticmethod
    def _lock_group(group_id: int) -> None:
        if connection.vendor == 'postgresql':
            with connection.cursor() as cursor:
                cursor.execute(
                    'SELECT pg_advisory_xact_lock(hashtext(%s), %s)',
                    ['family_telegram_link', group_id],
                )
        else:
            Group.objects.select_for_update().filter(pk=group_id).first()

    def require_owner(self, user: 'User', group: Group) -> None:
        if not self.chat_repository.is_owner(group.pk, user):
            raise PermissionDenied(
                _('Только владелец группы может управлять семейным чатом.'),
            )

    def create_link_token(
        self,
        user: 'User',
        group: Group,
    ) -> tuple[str, FamilyTelegramLinkToken, str]:
        self.require_owner(user, group)
        raw_token = secrets.token_urlsafe(constants.TELEGRAM_LINK_TOKEN_BYTES)
        token_hash = _hash_token(raw_token)
        now = timezone.now()
        expires_at = now + timedelta(
            minutes=constants.TELEGRAM_FAMILY_LINK_TOKEN_TTL_MINUTES,
        )
        with transaction.atomic():
            self._lock_group(group.pk)
            self.token_repository.invalidate_unused_for_group(group, now)
            token_obj = self.token_repository.create(
                group,
                user,
                token_hash=token_hash,
                expires_at=expires_at,
            )
        username = _bot_username()
        deep_link = (
            f'https://t.me/{username}?startgroup={raw_token}'
            if username
            else ''
        )
        return raw_token, token_obj, deep_link

    def _bind_from_token(
        self,
        token_hash: str,
        *,
        group: Group,
        user: 'User',
        chat_id: int,
        chat_title: str,
    ) -> tuple[FamilyTelegramChat | None, str]:
        with transaction.atomic():
            self._lock_group(group.pk)
            now = timezone.now()
            token = self.token_repository.consume(
                token_hash,
                expected_user_id=user.pk,
                now=now,
            )
            if token is None:
                return None, str(
                    _(
                        'Не удалось привязать семейный чат. '
                        'Токен недействителен, уже использован или устарел.',
                    ),
                )
            family_chat = self.chat_repository.bind_chat(
                token.group,
                chat_id=chat_id,
                chat_title=chat_title,
                connected_by=user,
            )
            if family_chat is None:
                transaction.set_rollback(True)
                return None, str(
                    _(
                        'Этот групповой чат уже привязан к другой семье.',
                    ),
                )
            return family_chat, str(
                _(
                    'Семейный чат успешно привязан к группе «%(group)s».',
                )
                % {'group': escape(token.group.name)},
            )

    def consume_link_token(
        self,
        raw_token: str,
        *,
        chat_id: int,
        chat_title: str,
        from_telegram_id: int,
    ) -> tuple[FamilyTelegramChat | None, str]:
        if chat_id >= 0:
            return None, str(
                _(
                    'Эта команда работает только в групповом чате Telegram.',
                ),
            )
        clean_token = raw_token.strip()
        if not clean_token:
            return None, escape(
                str(
                    _(
                        'Укажите токен привязки: /connect_family <токен>.',
                    ),
                ),
            )
        sender_conn = self.connection_repository.get_by_chat_id(
            from_telegram_id,
        )
        if sender_conn is None or not sender_conn.is_active:
            return None, str(
                _(
                    'Сначала привяжите свой личный Telegram в разделе '
                    '«Уведомления» в профиле.',
                ),
            )
        token_hash = _hash_token(clean_token)
        token_preview = self.token_repository.get_by_token_hash(token_hash)
        if token_preview is None:
            return None, str(
                _(
                    'Не удалось привязать семейный чат. '
                    'Токен недействителен или устарел.',
                ),
            )
        group = token_preview.group
        if not self.chat_repository.is_owner(group.pk, sender_conn.user):
            return None, str(
                _(
                    'Привязать семейный чат может только владелец группы.',
                ),
            )
        return self._bind_from_token(
            token_hash,
            group=group,
            user=sender_conn.user,
            chat_id=chat_id,
            chat_title=chat_title,
        )

    def disconnect(self, user: 'User', group: Group) -> bool:
        self.require_owner(user, group)
        with transaction.atomic():
            self._lock_group(group.pk)
            removed = self.chat_repository.disconnect_group(group)
            self.token_repository.invalidate_unused_for_group(
                group,
                timezone.now(),
            )
            return removed

    def disconnect_from_chat(
        self,
        chat_id: int,
        *,
        from_telegram_id: int,
    ) -> tuple[bool, str]:
        family_chat = self.chat_repository.get_active_by_chat_id(chat_id)
        if family_chat is None:
            return False, str(_('Этот чат не привязан к семейной группе.'))
        sender_conn = self.connection_repository.get_by_chat_id(
            from_telegram_id,
        )
        if sender_conn is None or not sender_conn.is_active:
            return False, str(
                _(
                    'Отвязать семейный чат может только владелец группы '
                    'с привязанным личным Telegram.',
                ),
            )
        if not self.chat_repository.is_owner(
            family_chat.group_id,
            sender_conn.user,
        ):
            return False, str(
                _('Отвязать семейный чат может только владелец группы.'),
            )
        with transaction.atomic():
            self._lock_group(family_chat.group_id)
            removed = self.chat_repository.disconnect_group(family_chat.group)
            self.token_repository.invalidate_unused_for_group(
                family_chat.group,
                timezone.now(),
            )
        if removed:
            return True, str(_('Семейный чат отвязан от группы.'))
        return False, str(_('Этот чат не привязан к семейной группе.'))

    def set_send_family_alerts(
        self,
        user: 'User',
        group: Group,
        *,
        enabled: bool,
    ) -> FamilyTelegramChat | None:
        self.require_owner(user, group)
        with transaction.atomic():
            self._lock_group(group.pk)
            return self.chat_repository.set_send_family_alerts(
                group,
                enabled=enabled,
            )

    def set_send_new_login_alerts(
        self,
        user: 'User',
        group: Group,
        *,
        enabled: bool,
    ) -> FamilyTelegramChat | None:
        self.require_owner(user, group)
        with transaction.atomic():
            self._lock_group(group.pk)
            return self.chat_repository.set_send_new_login_alerts(
                group,
                enabled=enabled,
            )

    def authorize_member(
        self,
        family_chat: FamilyTelegramChat,
        *,
        from_telegram_id: int,
    ) -> tuple[TelegramConnection | None, str]:
        sender_conn = self.connection_repository.get_by_chat_id(
            from_telegram_id,
        )
        if sender_conn is None or not sender_conn.is_active:
            return None, str(
                _(
                    'Чтобы использовать команды в семейном чате, привяжите '
                    'свой личный Telegram в разделе «Уведомления» в профиле.',
                ),
            )
        if not self.chat_repository.is_member(
            family_chat.group_id,
            sender_conn.user,
        ):
            return None, str(
                _('У вас нет доступа к этой семейной группе.'),
            )
        return sender_conn, ''

    def handle_chat_migration(
        self,
        old_chat_id: int,
        new_chat_id: int,
    ) -> bool:
        migrated = self.chat_repository.migrate_chat_id(
            old_chat_id,
            new_chat_id,
        )
        if migrated:
            logger.info(
                'family_telegram_chat_migrated',
                old_chat_id=old_chat_id,
                new_chat_id=new_chat_id,
            )
        return migrated

    def deactivate_by_chat_id(self, chat_id: int) -> bool:
        deactivated = self.chat_repository.deactivate_by_chat_id(chat_id)
        if deactivated:
            logger.info(
                'family_telegram_chat_deactivated',
                chat_id=chat_id,
            )
        return deactivated

    def _send_alert_with_migration_retry(
        self,
        family_chat: FamilyTelegramChat,
        text: str,
        *,
        parse_mode: str | None = 'HTML',
        reply_markup: dict[str, Any] | None = None,
    ) -> tuple[bool, str, bool]:
        chat_id = family_chat.chat_id
        try:
            self.bot_client.send_message(
                chat_id,
                text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
            )
        except TelegramBotAPIError as exc:
            if exc.migrate_to_chat_id is not None:
                migrated = self.handle_chat_migration(
                    chat_id,
                    exc.migrate_to_chat_id,
                )
                if migrated:
                    family_chat.chat_id = exc.migrate_to_chat_id
                    try:
                        self.bot_client.send_message(
                            exc.migrate_to_chat_id,
                            text,
                            reply_markup=reply_markup,
                            parse_mode=parse_mode,
                        )
                    except TelegramBotAPIError as retry_exc:
                        if retry_exc.is_permanent_blocked:
                            self.deactivate_by_chat_id(
                                exc.migrate_to_chat_id,
                            )
                        return (
                            False,
                            format_delivery_error(retry_exc),
                            retry_exc.retryable,
                        )
                    return True, '', False
                return False, format_delivery_error(exc), exc.retryable
            if exc.is_permanent_blocked:
                self.deactivate_by_chat_id(chat_id)
            return False, format_delivery_error(exc), exc.retryable
        return True, '', False

    @staticmethod
    def _alert_dedup_key(notification: Notification) -> str:
        suffix = f':occ:{notification.occurrence_version}'
        max_len = 255
        raw_key = f'{notification.dedup_key}{suffix}'
        if len(raw_key) <= max_len:
            return raw_key
        return f'{notification.dedup_key[: max_len - len(suffix)]}{suffix}'

    def _dispatch_chat_alert(
        self,
        family_chat: FamilyTelegramChat,
        notification: Notification,
    ) -> tuple[bool, bool]:
        log = self.alert_log_repository.claim(
            family_chat,
            dedup_key=self._alert_dedup_key(notification),
            kind=notification.kind,
        )
        if log is None:
            return False, False
        text = _format_family_alert_html(family_chat.group.name, notification)
        ok, err, retryable = self._send_alert_with_migration_retry(
            family_chat,
            text,
        )
        if ok:
            self.alert_log_repository.mark_sent(
                log.pk,
                sent_at=timezone.now(),
            )
            return True, False
        if retryable:
            self.alert_log_repository.release(log.pk)
            return False, False
        self.alert_log_repository.mark_failed(log.pk, error_message=err)
        deactivated = not self.chat_repository.get_active_by_chat_id(
            family_chat.chat_id,
        )
        return False, deactivated

    def send_new_login_alerts(
        self,
        user: 'User',
        *,
        text: str,
        dedup_key: str,
    ) -> int:
        if not self.bot_client.is_configured():
            return 0
        sent_count = 0
        family_chats = self.chat_repository.get_active_for_new_login_alerts(
            user.pk,
        )
        for family_chat in family_chats:
            log = self.alert_log_repository.claim(
                family_chat,
                dedup_key=dedup_key,
                kind=Notification.Kind.NEW_LOGIN,
            )
            if log is None:
                continue
            try:
                ok, err, retryable = self._send_alert_with_migration_retry(
                    family_chat,
                    text,
                    parse_mode=None,
                    reply_markup=None,
                )
            except Exception as exc:
                logger.exception(
                    'family_new_login_alert_send_failed',
                    chat_id=family_chat.chat_id,
                )
                self.alert_log_repository.mark_failed(
                    log.pk,
                    error_message=str(exc),
                )
                continue
            if ok:
                self.alert_log_repository.mark_sent(
                    log.pk,
                    sent_at=timezone.now(),
                )
                sent_count += 1
            else:
                logger.warning(
                    'new_login_family_telegram_delivery_failed',
                    chat_id=family_chat.chat_id,
                    retryable=retryable,
                    error=err,
                )
                if retryable:
                    self.alert_log_repository.release(log.pk)
                else:
                    self.alert_log_repository.mark_failed(
                        log.pk,
                        error_message=err,
                    )
        return sent_count

    def dispatch_family_alerts(self) -> int:
        if not self.bot_client.is_configured():
            return 0
        self.alert_log_repository.fail_stale_pending()
        sent_count = 0
        for family_chat in self.chat_repository.get_active_for_alerts():
            members = self.chat_repository.get_family_members(
                family_chat.group_id,
            )
            member_ids = {member.pk for member in members}
            if not member_ids:
                continue
            candidates = (
                self.alert_log_repository.list_active_family_notifications(
                    members,
                    kinds=constants.TELEGRAM_FAMILY_ALERT_KINDS,
                )
            )
            seen_keys: set[str] = set()
            for notification in candidates:
                if not _notification_belongs_to_group(
                    notification,
                    member_ids,
                    family_chat.group_id,
                ):
                    continue
                dedup_key = self._alert_dedup_key(notification)
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)
                sent, deactivated = self._dispatch_chat_alert(
                    family_chat,
                    notification,
                )
                if sent:
                    sent_count += 1
                elif deactivated:
                    break
        return sent_count

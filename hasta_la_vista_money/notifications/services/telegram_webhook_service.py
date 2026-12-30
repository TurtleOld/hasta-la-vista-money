import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from uuid import UUID

import structlog
from celery import current_app
from django.conf import settings
from django.db import transaction
from django.utils import translation
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.ids import positive_int
from hasta_la_vista_money.notifications.models import Notification
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
)
from hasta_la_vista_money.notifications.services.telegram_quick_entry_service import (  # noqa: E501
    QuickEntryResponse,
    format_hint_text,
)
from hasta_la_vista_money.notifications.services.telegram_receipt_service import (  # noqa: E501
    receipt_size_limit_message,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.protocols import (
        NotificationServiceProtocol,
    )
    from hasta_la_vista_money.notifications.protocols.telegram import (
        FamilyTelegramChatServiceProtocol,
        TelegramBotClientProtocol,
        TelegramCommandServiceProtocol,
        TelegramLinkServiceProtocol,
        TelegramQuickEntryServiceProtocol,
        TelegramReceiptServiceProtocol,
    )
    from hasta_la_vista_money.notifications.repositories.telegram_repository import (  # noqa: E501
        TelegramCallbackEventRepository,
        TelegramConnectionRepository,
    )
    from hasta_la_vista_money.users.models import User
    from hasta_la_vista_money.users.protocols.services import (
        UserSessionServiceProtocol,
    )

logger = structlog.get_logger(__name__)
_CALLBACK_QUERY_ID_MAX_LENGTH = 128
_DRAFT_TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{1,32}$')
_SESSION_SID_HEX_RE = re.compile(r'^[0-9a-f]{32}$')
_TX_PAIR_PARTS = 2


def _extract_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _private_self_chat_id(chat: Any, sender: Any) -> int | None:
    if not isinstance(chat, Mapping) or chat.get('type') != 'private':
        return None
    chat_id = _extract_int(chat.get('id'))
    if chat_id is None or chat_id <= 0 or not isinstance(sender, Mapping):
        return None
    from_id = _extract_int(sender.get('id'))
    if from_id is None or from_id != chat_id:
        return None
    return chat_id


def _group_chat_context(
    chat: Any,
    sender: Any,
) -> tuple[int, str, int | None] | None:
    if not isinstance(chat, Mapping):
        return None
    chat_type = chat.get('type')
    if chat_type not in constants.TELEGRAM_FAMILY_CHAT_TYPES:
        return None
    chat_id = _extract_int(chat.get('id'))
    if chat_id is None or chat_id >= 0:
        return None
    chat_title = str(chat.get('title') or '').strip()
    from_id = (
        _extract_int(sender.get('id')) if isinstance(sender, Mapping) else None
    )
    return chat_id, chat_title, from_id


def _author_display_name(sender: Any, user: 'User') -> str:
    if isinstance(sender, Mapping):
        first_name = str(sender.get('first_name') or '').strip()
        if first_name:
            return first_name
    if user.first_name:
        return user.first_name
    return user.username


_SCOPE_CALLBACK_PARTS = 2


def _parse_scope_callback(data: str) -> tuple[str, str] | None:
    if not data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_SCOPE):
        return None
    raw = data[len(constants.TELEGRAM_CALLBACK_PREFIX_SCOPE) :]
    parts = raw.split(':', maxsplit=1)
    if len(parts) != _SCOPE_CALLBACK_PARTS:
        return None
    command, scope = parts[0].strip().lower(), parts[1].strip().lower()
    if command not in constants.TELEGRAM_SCOPE_COMMANDS:
        return None
    if scope not in constants.TELEGRAM_SUPPORTED_SCOPES:
        return None
    return command, scope


def _parse_callback_action(data: str) -> tuple[str, int] | None:
    if data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_READ):
        action = 'read'
        raw_id = data[len(constants.TELEGRAM_CALLBACK_PREFIX_READ) :]
    elif data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_SNOOZE):
        action = 'snooze1d'
        raw_id = data[len(constants.TELEGRAM_CALLBACK_PREFIX_SNOOZE) :]
    else:
        return None
    notification_id = positive_int(raw_id)
    if notification_id is None:
        return None
    return action, notification_id


def _parse_tx_pair(raw: str) -> tuple[int, int] | None:
    parts = raw.split(':', maxsplit=1)
    if len(parts) != _TX_PAIR_PARTS:
        return None
    first = positive_int(parts[0])
    second = positive_int(parts[1])
    if first is None or second is None:
        return None
    return first, second


def _parse_draft_cat(raw: str) -> tuple[str, int] | None:
    parts = raw.split(':', maxsplit=1)
    if len(parts) != _TX_PAIR_PARTS:
        return None
    token, raw_cat_id = parts[0], parts[1]
    if not _DRAFT_TOKEN_RE.fullmatch(token):
        return None
    cat_id = positive_int(raw_cat_id)
    if cat_id is None:
        return None
    return token, cat_id


def _is_tx_callback(data: str) -> bool:
    return data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_TX)


def _is_receipt_callback(data: str) -> bool:
    return data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT)


def _parse_session_revoke_callback(data: str) -> UUID | None:
    if not data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_SESSION_REVOKE):
        return None
    raw_sid = data[len(constants.TELEGRAM_CALLBACK_PREFIX_SESSION_REVOKE) :]
    if not _SESSION_SID_HEX_RE.fullmatch(raw_sid):
        return None
    return UUID(hex=raw_sid)


_SESSION_REVOKE_ENGLISH_MARKERS = (
    'New account sign-in',
    'New login to your account',
    'Revoke this session',
)


def _session_revoke_language(message: Mapping[str, Any]) -> str:
    texts = [str(message.get('text') or '')]
    reply_markup = message.get('reply_markup')
    if isinstance(reply_markup, Mapping):
        rows = reply_markup.get('inline_keyboard')
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, list):
                    continue
                texts.extend(
                    str(button.get('text') or '')
                    for button in row
                    if isinstance(button, Mapping)
                )
    combined = '\n'.join(texts)
    if any(marker in combined for marker in _SESSION_REVOKE_ENGLISH_MARKERS):
        return 'en'
    return 'ru-RU'


def _parse_group_command(text: str) -> tuple[str, str] | None:
    if not text.startswith('/'):
        return None
    parts = text.split(maxsplit=1)
    raw_command = parts[0]
    arg = parts[1].strip() if len(parts) > 1 else ''
    if '@' not in raw_command:
        return raw_command.lower(), arg
    command_part, target_bot = raw_command.split('@', maxsplit=1)
    bot_username = (
        str(getattr(settings, 'TELEGRAM_BOT_USERNAME', '') or '')
        .strip()
        .lstrip('@')
        .lower()
    )
    if not bot_username or target_bot.strip().lower() != bot_username:
        return None
    return command_part.lower(), arg


def _extract_receipt_media(
    message: Mapping[str, Any],
) -> tuple[str, int | None] | None:
    photo = message.get('photo')
    if isinstance(photo, list) and photo:
        best = photo[-1]
        if isinstance(best, Mapping):
            file_id = best.get('file_id')
            if isinstance(file_id, str) and file_id.strip():
                return file_id.strip(), _extract_int(best.get('file_size'))
    document = message.get('document')
    if isinstance(document, Mapping):
        mime_type = str(document.get('mime_type') or '').lower()
        if mime_type.startswith('image/'):
            file_id = document.get('file_id')
            if isinstance(file_id, str) and file_id.strip():
                return file_id.strip(), _extract_int(document.get('file_size'))
    return None


class TelegramWebhookService:
    def __init__(
        self,
        *,
        connection_repository: 'TelegramConnectionRepository',
        callback_event_repository: 'TelegramCallbackEventRepository',
        link_service: 'TelegramLinkServiceProtocol',
        notification_service: 'NotificationServiceProtocol',
        bot_client: 'TelegramBotClientProtocol',
        command_service: 'TelegramCommandServiceProtocol | None' = None,
        quick_entry_service: 'TelegramQuickEntryServiceProtocol | None' = None,
        receipt_service: 'TelegramReceiptServiceProtocol | None' = None,
        family_chat_service: 'FamilyTelegramChatServiceProtocol | None' = None,
        user_session_service: 'UserSessionServiceProtocol | None' = None,
    ) -> None:
        self.connection_repository = connection_repository
        self.callback_event_repository = callback_event_repository
        self.link_service = link_service
        self.notification_service = notification_service
        self.bot_client = bot_client
        self.command_service = command_service
        self.quick_entry_service = quick_entry_service
        self.receipt_service = receipt_service
        self.family_chat_service = family_chat_service
        self.user_session_service = user_session_service

    def handle_update(self, payload: Mapping[str, Any]) -> None:
        callback_query = payload.get('callback_query')
        if isinstance(callback_query, Mapping):
            self._handle_callback_query(callback_query)
            return
        message = payload.get('message')
        if isinstance(message, Mapping):
            self._handle_message(message)

    def _handle_api_error(
        self,
        chat_id: int,
        exc: TelegramBotAPIError,
    ) -> None:
        if chat_id > 0:
            if exc.is_permanent_blocked:
                self.connection_repository.deactivate_by_chat_id(chat_id)
            return
        if self.family_chat_service is None:
            return
        if exc.migrate_to_chat_id is not None:
            self.family_chat_service.handle_chat_migration(
                chat_id,
                exc.migrate_to_chat_id,
            )
        elif exc.is_permanent_blocked:
            self.family_chat_service.deactivate_by_chat_id(chat_id)

    def _safe_send(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        try:
            self.bot_client.send_message(
                chat_id,
                text,
                reply_markup=reply_markup,
            )
        except TelegramBotAPIError as exc:
            if (
                chat_id < 0
                and exc.migrate_to_chat_id is not None
                and self.family_chat_service is not None
            ):
                migrated = self.family_chat_service.handle_chat_migration(
                    chat_id,
                    exc.migrate_to_chat_id,
                )
                if migrated:
                    try:
                        self.bot_client.send_message(
                            exc.migrate_to_chat_id,
                            text,
                            reply_markup=reply_markup,
                        )
                    except TelegramBotAPIError as retry_exc:
                        if retry_exc.is_permanent_blocked:
                            self.family_chat_service.deactivate_by_chat_id(
                                exc.migrate_to_chat_id,
                            )
                        logger.warning(
                            'telegram_webhook_send_failed',
                            chat_id=exc.migrate_to_chat_id,
                        )
                    return
            self._handle_api_error(chat_id, exc)
            logger.warning('telegram_webhook_send_failed', chat_id=chat_id)

    def _safe_edit_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str | None = 'HTML',
    ) -> None:
        try:
            self.bot_client.edit_message_text(
                chat_id,
                message_id,
                text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
            )
        except TelegramBotAPIError as exc:
            self._handle_api_error(chat_id, exc)
            logger.warning(
                'telegram_webhook_edit_text_failed',
                chat_id=chat_id,
            )

    def _safe_answer(self, callback_query_id: str, text: str) -> None:
        try:
            self.bot_client.answer_callback_query(
                callback_query_id,
                text=text,
            )
        except TelegramBotAPIError:
            logger.warning('telegram_webhook_answer_callback_failed')

    def _safe_clear_markup(self, chat_id: int, message_id: int) -> None:
        try:
            self.bot_client.edit_message_reply_markup(
                chat_id,
                message_id,
                reply_markup=None,
            )
        except TelegramBotAPIError:
            logger.warning(
                'telegram_webhook_edit_markup_failed',
                chat_id=chat_id,
            )

    def _try_handle_migration(self, message: Mapping[str, Any]) -> bool:
        migrate_to = _extract_int(message.get('migrate_to_chat_id'))
        if migrate_to is None:
            return False
        chat = message.get('chat')
        if isinstance(chat, Mapping) and self.family_chat_service is not None:
            old_chat_id = _extract_int(chat.get('id'))
            if old_chat_id is not None and old_chat_id < 0 and migrate_to < 0:
                self.family_chat_service.handle_chat_migration(
                    old_chat_id,
                    migrate_to,
                )
        return True

    def _dispatch_private_command(
        self,
        chat_id: int,
        text: str,
        username: str,
    ) -> None:
        parts = text.split(maxsplit=1)
        command = parts[0].split('@', maxsplit=1)[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ''
        if command == '/start':
            self._handle_start(chat_id, arg, username)
        elif command == '/stop':
            self._handle_stop(chat_id)
        elif command == constants.TELEGRAM_ADD_COMMAND:
            self._handle_quick_entry(chat_id, arg)
        elif command in constants.TELEGRAM_READONLY_COMMANDS:
            self._handle_readonly_command(chat_id, command, arg)
        elif not command.startswith('/'):
            self._handle_quick_entry(chat_id, text)

    def _handle_message(self, message: Mapping[str, Any]) -> None:
        if self._try_handle_migration(message):
            return
        chat = message.get('chat')
        sender = message.get('from')
        group_ctx = _group_chat_context(chat, sender)
        if group_ctx is not None:
            self._handle_group_message(
                chat_id=group_ctx[0],
                chat_title=group_ctx[1],
                from_id=group_ctx[2],
                sender=sender,
                message=message,
            )
            return
        chat_id = _private_self_chat_id(chat, sender)
        if chat_id is None or not isinstance(chat, Mapping):
            return
        media = _extract_receipt_media(message)
        if media is not None:
            caption = str(message.get('caption') or '').strip()
            self._handle_receipt_photo(
                chat_id=chat_id,
                file_id=media[0],
                declared_size=media[1],
                caption=caption,
            )
            return
        text = str(message.get('text') or '').strip()
        if not text:
            return
        username = str(chat.get('username') or '')
        if not username and isinstance(sender, Mapping):
            username = str(sender.get('username') or '')
        self._dispatch_private_command(chat_id, text, username)

    def _handle_group_member_command(
        self,
        *,
        chat_id: int,
        group_id: int,
        command: str,
        arg: str,
        connection: Any,
        sender: Any,
    ) -> None:
        if command == constants.TELEGRAM_ADD_COMMAND:
            if self.quick_entry_service is None:
                return
            clean = arg.strip()
            if not clean:
                self._safe_send(chat_id, format_hint_text())
                return
            result = self.quick_entry_service.handle_text_entry(
                connection.user,
                connection,
                clean,
                chat_id=chat_id,
                author_label=_author_display_name(sender, connection.user),
            )
            self._safe_send(
                chat_id,
                result.text,
                reply_markup=result.reply_markup,
            )
            return
        if self.command_service is not None:
            rendered, _markup = self.command_service.render_command(
                connection.user,
                command,
                scope='family',
                group_id=group_id,
            )
            self._safe_send(chat_id, rendered)

    def _handle_group_message(
        self,
        *,
        chat_id: int,
        chat_title: str,
        from_id: int | None,
        sender: Any,
        message: Mapping[str, Any],
    ) -> None:
        if self.family_chat_service is None or from_id is None:
            return
        parsed = _parse_group_command(str(message.get('text') or '').strip())
        if parsed is None:
            return
        command, arg = parsed
        if command == constants.TELEGRAM_CONNECT_FAMILY_COMMAND or (
            command == '/start' and arg
        ):
            _family_chat, reply = self.family_chat_service.consume_link_token(
                arg,
                chat_id=chat_id,
                chat_title=chat_title,
                from_telegram_id=from_id,
            )
            self._safe_send(chat_id, reply)
            return
        family_chat = self.family_chat_service.get_active_by_chat_id(chat_id)
        if family_chat is None:
            return
        if command == constants.TELEGRAM_DISCONNECT_FAMILY_COMMAND:
            _removed, reply = self.family_chat_service.disconnect_from_chat(
                chat_id,
                from_telegram_id=from_id,
            )
            self._safe_send(chat_id, reply)
            return
        if (
            command != constants.TELEGRAM_ADD_COMMAND
            and command not in constants.TELEGRAM_READONLY_COMMANDS
        ):
            return
        connection, auth_error = self.family_chat_service.authorize_member(
            family_chat,
            from_telegram_id=from_id,
        )
        if connection is None:
            self._safe_send(chat_id, auth_error)
        else:
            self._handle_group_member_command(
                chat_id=chat_id,
                group_id=family_chat.group_id,
                command=command,
                arg=arg,
                connection=connection,
                sender=sender,
            )

    def _handle_group_callback_query(
        self,
        *,
        callback_query_id: str,
        chat_id: int,
        from_id: int | None,
        sender: Any,
        message: Mapping[str, Any],
        data: str,
    ) -> None:
        if self.family_chat_service is None or from_id is None:
            self._safe_answer(
                callback_query_id,
                str(_('Действие недоступно.')),
            )
            return
        family_chat = self.family_chat_service.get_active_by_chat_id(chat_id)
        if family_chat is None:
            self._safe_answer(
                callback_query_id,
                str(_('Действие недоступно.')),
            )
            return
        connection, auth_error = self.family_chat_service.authorize_member(
            family_chat,
            from_telegram_id=from_id,
        )
        if connection is None:
            self._safe_answer(callback_query_id, auth_error)
            return
        if _is_receipt_callback(data):
            self._handle_receipt_callback(
                callback_query_id=callback_query_id,
                chat_id=chat_id,
                message=message,
                user=connection.user,
                data=data,
            )
        elif _is_tx_callback(data):
            self._handle_tx_callback(
                callback_query_id=callback_query_id,
                chat_id=chat_id,
                message=message,
                user=connection.user,
                data=data,
                author_label=_author_display_name(sender, connection.user),
            )
        else:
            self._safe_answer(
                callback_query_id,
                str(_('Действие недоступно.')),
            )

    def _handle_receipt_photo(
        self,
        *,
        chat_id: int,
        file_id: str,
        declared_size: int | None,
        caption: str,
    ) -> None:
        connection = self.connection_repository.get_by_chat_id(chat_id)
        if connection is None or not connection.is_active:
            self._safe_send(
                chat_id,
                str(
                    _(
                        'Чтобы использовать команды бота, подключите Telegram '
                        'в разделе «Уведомления» в профиле.',
                    ),
                ),
            )
            return
        if (
            declared_size is not None
            and declared_size > constants.MAX_RECEIPT_IMAGE_SIZE
        ):
            self._safe_send(chat_id, receipt_size_limit_message())
            return
        current_app.send_task(
            constants.TELEGRAM_PROCESS_RECEIPT_PHOTO_TASK_NAME,
            args=[chat_id, file_id, caption, declared_size],
        )

    def _handle_quick_entry(self, chat_id: int, entry_text: str) -> None:
        connection = self.connection_repository.get_by_chat_id(chat_id)
        if connection is None or not connection.is_active:
            self._safe_send(
                chat_id,
                str(
                    _(
                        'Чтобы использовать команды бота, подключите Telegram '
                        'в разделе «Уведомления» в профиле.',
                    ),
                ),
            )
            return
        if self.quick_entry_service is None:
            return
        clean = entry_text.strip()
        if not clean:
            self._safe_send(chat_id, format_hint_text())
            return
        result = self.quick_entry_service.handle_text_entry(
            connection.user,
            connection,
            clean,
        )
        self._safe_send(
            chat_id,
            result.text,
            reply_markup=result.reply_markup,
        )

    def _handle_readonly_command(
        self,
        chat_id: int,
        command: str,
        arg: str,
    ) -> None:
        connection = self.connection_repository.get_by_chat_id(chat_id)
        if connection is None or not connection.is_active:
            self._safe_send(
                chat_id,
                str(
                    _(
                        'Чтобы использовать команды бота, подключите Telegram '
                        'в разделе «Уведомления» в профиле.',
                    ),
                ),
            )
            return
        if self.command_service is None:
            return
        scope = arg.lower().strip() if arg.strip() else 'my'
        text, reply_markup = self.command_service.render_command(
            connection.user,
            command,
            scope=scope,
        )
        self._safe_send(chat_id, text, reply_markup=reply_markup)

    def _handle_start(
        self,
        chat_id: int,
        raw_token: str,
        username: str,
    ) -> None:
        if not raw_token:
            self._safe_send(
                chat_id,
                str(
                    _(
                        'Для привязки аккаунта перейдите по ссылке из раздела '
                        '«Уведомления» в профиле.',
                    ),
                ),
            )
            return
        connection = self.link_service.consume_link_token(
            raw_token,
            chat_id=chat_id,
            telegram_username=username,
        )
        if connection is None:
            self._safe_send(
                chat_id,
                str(
                    _(
                        'Не удалось привязать аккаунт. Ссылка недействительна '
                        'или устарела.',
                    ),
                ),
            )
            return
        self._safe_send(
            chat_id,
            str(
                _(
                    'Аккаунт успешно привязан. Уведомления в Telegram '
                    'включены. Для отключения отправьте /stop.',
                ),
            ),
        )

    def _handle_stop(self, chat_id: int) -> None:
        stopped = self.link_service.stop_by_chat_id(chat_id)
        if stopped:
            self._safe_send(
                chat_id,
                str(_('Уведомления в Telegram отключены.')),
            )
        else:
            self._safe_send(
                chat_id,
                str(_('Этот чат не привязан к аккаунту.')),
            )

    def _apply_callback_action(
        self,
        *,
        callback_query_id: str,
        chat_id: int,
        user: 'User',
        action: str,
        notification_id: int,
    ) -> tuple[bool, str | None]:
        try:
            with transaction.atomic():
                claimed = self.callback_event_repository.claim(
                    callback_query_id=callback_query_id,
                    chat_id=chat_id,
                    action=action,
                    notification_id=notification_id,
                )
                if not claimed:
                    return True, str(_('Действие уже выполнено.'))
                if action == 'read':
                    self.notification_service.mark_read(user, notification_id)
                else:
                    self.notification_service.snooze(
                        user,
                        notification_id,
                        days=1,
                    )
        except Notification.DoesNotExist:
            return False, None
        answer_text = (
            str(_('Отмечено как прочитанное.'))
            if action == 'read'
            else str(_('Отложено на завтра.'))
        )
        return False, answer_text

    def _handle_callback_query(self, callback_query: Mapping[str, Any]) -> None:
        raw_callback_id = callback_query.get('id')
        if not isinstance(raw_callback_id, str):
            return
        callback_query_id = raw_callback_id.strip()
        if (
            not callback_query_id
            or len(callback_query_id) > _CALLBACK_QUERY_ID_MAX_LENGTH
        ):
            return
        raw_data = callback_query.get('data')
        data = (
            raw_data.strip()
            if isinstance(raw_data, str)
            and len(raw_data.encode('utf-8'))
            <= constants.TELEGRAM_CALLBACK_DATA_MAX_BYTES
            else None
        )
        if data is None or (
            data != raw_data
            and data.startswith(
                constants.TELEGRAM_CALLBACK_PREFIX_SESSION_REVOKE,
            )
        ):
            self._safe_answer(
                callback_query_id,
                str(_('Некорректное действие.')),
            )
            return
        message = callback_query.get('message')
        if not isinstance(message, Mapping):
            self._safe_answer(
                callback_query_id,
                str(_('Не удалось выполнить действие.')),
            )
            return
        group_ctx = _group_chat_context(
            message.get('chat'),
            callback_query.get('from'),
        )
        if group_ctx is not None:
            self._handle_group_callback_query(
                callback_query_id=callback_query_id,
                chat_id=group_ctx[0],
                from_id=group_ctx[2],
                sender=callback_query.get('from'),
                message=message,
                data=data,
            )
            return
        chat_id = _private_self_chat_id(
            message.get('chat'),
            callback_query.get('from'),
        )
        connection = (
            self.connection_repository.get_by_chat_id(chat_id)
            if chat_id is not None
            else None
        )
        if chat_id is None or connection is None or not connection.is_active:
            self._safe_answer(
                callback_query_id,
                str(_('Действие недоступно.')),
            )
            return
        self._dispatch_private_callback_query(
            callback_query_id=callback_query_id,
            chat_id=chat_id,
            message=message,
            user=connection.user,
            data=data,
        )

    def _dispatch_private_callback_query(
        self,
        *,
        callback_query_id: str,
        chat_id: int,
        message: Mapping[str, Any],
        user: 'User',
        data: str,
    ) -> None:
        if _is_receipt_callback(data):
            self._handle_receipt_callback(
                callback_query_id=callback_query_id,
                chat_id=chat_id,
                message=message,
                user=user,
                data=data,
            )
        elif _is_tx_callback(data):
            self._handle_tx_callback(
                callback_query_id=callback_query_id,
                chat_id=chat_id,
                message=message,
                user=user,
                data=data,
            )
        elif data.startswith(
            constants.TELEGRAM_CALLBACK_PREFIX_SESSION_REVOKE,
        ):
            self._handle_session_revoke_callback(
                callback_query_id=callback_query_id,
                chat_id=chat_id,
                message=message,
                user=user,
                data=data,
            )
        elif (scope_parsed := _parse_scope_callback(data)) is not None:
            self._handle_scope_callback(
                callback_query_id=callback_query_id,
                chat_id=chat_id,
                message=message,
                user=user,
                command=scope_parsed[0],
                scope=scope_parsed[1],
            )
        elif (parsed := _parse_callback_action(data)) is not None:
            self._process_notification_callback(
                callback_query_id=callback_query_id,
                chat_id=chat_id,
                message=message,
                user=user,
                action=parsed[0],
                notification_id=parsed[1],
            )
        else:
            self._safe_answer(
                callback_query_id,
                str(_('Некорректное действие.')),
            )

    def _process_notification_callback(
        self,
        *,
        callback_query_id: str,
        chat_id: int,
        message: Mapping[str, Any],
        user: 'User',
        action: str,
        notification_id: int,
    ) -> None:
        _already_processed, answer_text = self._apply_callback_action(
            callback_query_id=callback_query_id,
            chat_id=chat_id,
            user=user,
            action=action,
            notification_id=notification_id,
        )
        if answer_text is None:
            self._safe_answer(
                callback_query_id,
                str(_('Уведомление не найдено.')),
            )
            return
        self._safe_answer(callback_query_id, answer_text)
        message_id = _extract_int(message.get('message_id'))
        if message_id is not None:
            self._safe_clear_markup(chat_id, message_id)

    def _handle_session_revoke_callback(
        self,
        *,
        callback_query_id: str,
        chat_id: int,
        message: Mapping[str, Any],
        user: 'User',
        data: str,
    ) -> None:
        sid = _parse_session_revoke_callback(data)
        if sid is None or self.user_session_service is None:
            self._safe_answer(
                callback_query_id,
                str(_('Некорректное действие.')),
            )
            return
        language = _session_revoke_language(message)
        with translation.override(language):
            revoked = self.user_session_service.revoke_session_by_sid(
                user,
                sid,
                current_session_key='',
            )
            owned = revoked or self.user_session_service.has_session_by_sid(
                user,
                sid,
            )
            answer_text = (
                str(_('Сессия завершена.'))
                if revoked
                else str(_('Сессия уже завершена.'))
            )
            self._safe_answer(callback_query_id, answer_text)
            message_id = _extract_int(message.get('message_id'))
            if message_id is None:
                return
            if not owned:
                self._safe_clear_markup(chat_id, message_id)
                return
            original_text = str(message.get('text') or '').strip()
            status_line = f'✅ {_("Сессия завершена")!s}'
            if not original_text or status_line in original_text:
                self._safe_clear_markup(chat_id, message_id)
                return
            self._safe_edit_text(
                chat_id,
                message_id,
                f'{original_text}\n\n{status_line}',
                reply_markup={'inline_keyboard': []},
                parse_mode=None,
            )

    def _handle_scope_callback(
        self,
        *,
        callback_query_id: str,
        chat_id: int,
        message: Mapping[str, Any],
        user: 'User',
        command: str,
        scope: str,
    ) -> None:
        if self.command_service is None:
            self._safe_answer(
                callback_query_id,
                str(_('Действие недоступно.')),
            )
            return
        if scope == 'family' and not self.command_service.has_family_group(
            user,
        ):
            self._safe_answer(
                callback_query_id,
                str(_('Семейная группа недоступна.')),
            )
            return
        text, reply_markup = self.command_service.render_command(
            user,
            command,
            scope=scope,
        )
        message_id = _extract_int(message.get('message_id'))
        if message_id is not None:
            self._safe_edit_text(
                chat_id,
                message_id,
                text,
                reply_markup=reply_markup,
            )
        self._safe_answer(callback_query_id, '')

    def _claim_callback(
        self,
        callback_query_id: str,
        chat_id: int,
        action: str,
    ) -> bool:
        return self.callback_event_repository.claim(
            callback_query_id=callback_query_id,
            chat_id=chat_id,
            action=action,
            notification_id=None,
        )

    def _dispatch_draft_callback(
        self,
        service: 'TelegramQuickEntryServiceProtocol',
        *,
        callback_query_id: str,
        chat_id: int,
        user: 'User',
        data: str,
    ) -> QuickEntryResponse | None:
        already = QuickEntryResponse(
            text='',
            callback_answer=str(_('Действие уже выполнено.')),
        )
        result: QuickEntryResponse | None = None
        if data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_TX_DCAT):
            pair = _parse_draft_cat(
                data[len(constants.TELEGRAM_CALLBACK_PREFIX_TX_DCAT) :],
            )
            if pair is not None:
                result = (
                    service.handle_draft_category(
                        user,
                        chat_id,
                        pair[0],
                        pair[1],
                    )
                    if self._claim_callback(
                        callback_query_id,
                        chat_id,
                        'tx_dcat',
                    )
                    else already
                )
        elif data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_TX_DCANCEL):
            token = data[len(constants.TELEGRAM_CALLBACK_PREFIX_TX_DCANCEL) :]
            if _DRAFT_TOKEN_RE.fullmatch(token):
                result = (
                    service.handle_draft_cancel(user, chat_id, token)
                    if self._claim_callback(
                        callback_query_id,
                        chat_id,
                        'tx_dcancel',
                    )
                    else already
                )
        return result

    def _dispatch_tx_callback(
        self,
        *,
        callback_query_id: str,
        chat_id: int,
        user: 'User',
        data: str,
        author_label: str | None = None,
    ) -> QuickEntryResponse | None:
        service = self.quick_entry_service
        if service is None:
            return None
        if data.startswith(
            (
                constants.TELEGRAM_CALLBACK_PREFIX_TX_DCAT,
                constants.TELEGRAM_CALLBACK_PREFIX_TX_DCANCEL,
            ),
        ):
            return self._dispatch_draft_callback(
                service,
                callback_query_id=callback_query_id,
                chat_id=chat_id,
                user=user,
                data=data,
            )
        result: QuickEntryResponse | None = None
        if data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_TX_BACK):
            tx_id = positive_int(
                data[len(constants.TELEGRAM_CALLBACK_PREFIX_TX_BACK) :],
            )
            return (
                service.handle_show_summary(
                    user,
                    tx_id,
                    author_label=author_label,
                )
                if tx_id is not None
                else None
            )
        single_handlers = (
            (
                constants.TELEGRAM_CALLBACK_PREFIX_TX_CAT,
                service.handle_show_categories,
            ),
            (
                constants.TELEGRAM_CALLBACK_PREFIX_TX_ACC,
                service.handle_show_accounts,
            ),
        )
        for prefix, handler in single_handlers:
            if data.startswith(prefix):
                tx_id = positive_int(data[len(prefix) :])
                return handler(user, tx_id) if tx_id is not None else None
        pair_handlers = (
            (
                constants.TELEGRAM_CALLBACK_PREFIX_TX_SETCAT,
                service.handle_set_category,
            ),
            (
                constants.TELEGRAM_CALLBACK_PREFIX_TX_SETACC,
                service.handle_set_account,
            ),
        )
        for prefix, pair_handler in pair_handlers:
            if data.startswith(prefix):
                pair = _parse_tx_pair(data[len(prefix) :])
                return (
                    pair_handler(
                        user,
                        pair[0],
                        pair[1],
                        author_label=author_label,
                    )
                    if pair is not None
                    else None
                )
        if data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_TX_DEL):
            tx_id = positive_int(
                data[len(constants.TELEGRAM_CALLBACK_PREFIX_TX_DEL) :],
            )
            if tx_id is not None:
                result = (
                    service.handle_delete_transaction(user, tx_id)
                    if self._claim_callback(
                        callback_query_id,
                        chat_id,
                        'tx_del',
                    )
                    else QuickEntryResponse(
                        text='',
                        callback_answer=str(_('Действие уже выполнено.')),
                    )
                )
        return result

    def _dispatch_receipt_callback(
        self,
        *,
        user: 'User',
        data: str,
    ) -> QuickEntryResponse | None:
        service = self.receipt_service
        if service is None:
            return None
        if data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_ACC):
            receipt_id = positive_int(
                data[len(constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_ACC) :],
            )
            return (
                service.handle_show_accounts(user, receipt_id)
                if receipt_id is not None
                else None
            )
        if data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_BACK):
            receipt_id = positive_int(
                data[len(constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_BACK) :],
            )
            return (
                service.handle_show_summary(user, receipt_id)
                if receipt_id is not None
                else None
            )
        if data.startswith(constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_SETACC):
            pair = _parse_tx_pair(
                data[len(constants.TELEGRAM_CALLBACK_PREFIX_RECEIPT_SETACC) :],
            )
            return (
                service.handle_set_account(user, pair[0], pair[1])
                if pair is not None
                else None
            )
        return None

    def _deliver_callback_response(
        self,
        *,
        callback_query_id: str,
        chat_id: int,
        message: Mapping[str, Any],
        result: QuickEntryResponse | None,
    ) -> None:
        if result is None:
            self._safe_answer(
                callback_query_id,
                str(_('Некорректное действие.')),
            )
            return
        message_id = _extract_int(message.get('message_id'))
        if result.edit_message and message_id is not None and result.text:
            self._safe_edit_text(
                chat_id,
                message_id,
                result.text,
                reply_markup=result.reply_markup,
            )
        self._safe_answer(callback_query_id, result.callback_answer)

    def _handle_receipt_callback(
        self,
        *,
        callback_query_id: str,
        chat_id: int,
        message: Mapping[str, Any],
        user: 'User',
        data: str,
    ) -> None:
        result = self._dispatch_receipt_callback(user=user, data=data)
        self._deliver_callback_response(
            callback_query_id=callback_query_id,
            chat_id=chat_id,
            message=message,
            result=result,
        )

    def _handle_tx_callback(
        self,
        *,
        callback_query_id: str,
        chat_id: int,
        message: Mapping[str, Any],
        user: 'User',
        data: str,
        author_label: str | None = None,
    ) -> None:
        result = self._dispatch_tx_callback(
            callback_query_id=callback_query_id,
            chat_id=chat_id,
            user=user,
            data=data,
            author_label=author_label,
        )
        self._deliver_callback_response(
            callback_query_id=callback_query_id,
            chat_id=chat_id,
            message=message,
            result=result,
        )

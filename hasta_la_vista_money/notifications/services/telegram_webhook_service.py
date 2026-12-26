from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import structlog
from django.db import transaction
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.ids import positive_int
from hasta_la_vista_money.notifications.models import Notification
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.protocols import (
        NotificationServiceProtocol,
    )
    from hasta_la_vista_money.notifications.protocols.telegram import (
        TelegramBotClientProtocol,
        TelegramCommandServiceProtocol,
        TelegramLinkServiceProtocol,
    )
    from hasta_la_vista_money.notifications.repositories.telegram_repository import (  # noqa: E501
        TelegramCallbackEventRepository,
        TelegramConnectionRepository,
    )
    from hasta_la_vista_money.users.models import User

logger = structlog.get_logger(__name__)
_CALLBACK_QUERY_ID_MAX_LENGTH = 128


def _extract_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _private_self_chat_id(chat: Any, sender: Any) -> int | None:
    if not isinstance(chat, Mapping) or chat.get('type') != 'private':
        return None
    chat_id = _extract_int(chat.get('id'))
    if chat_id is None or not isinstance(sender, Mapping):
        return None
    from_id = _extract_int(sender.get('id'))
    if from_id is None or from_id != chat_id:
        return None
    return chat_id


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
    ) -> None:
        self.connection_repository = connection_repository
        self.callback_event_repository = callback_event_repository
        self.link_service = link_service
        self.notification_service = notification_service
        self.bot_client = bot_client
        self.command_service = command_service

    def handle_update(self, payload: Mapping[str, Any]) -> None:
        callback_query = payload.get('callback_query')
        if isinstance(callback_query, Mapping):
            self._handle_callback_query(callback_query)
            return
        message = payload.get('message')
        if isinstance(message, Mapping):
            self._handle_message(message)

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
        except TelegramBotAPIError:
            logger.warning('telegram_webhook_send_failed', chat_id=chat_id)

    def _safe_edit_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        try:
            self.bot_client.edit_message_text(
                chat_id,
                message_id,
                text,
                reply_markup=reply_markup,
            )
        except TelegramBotAPIError:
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

    def _handle_message(self, message: Mapping[str, Any]) -> None:
        chat = message.get('chat')
        sender = message.get('from')
        chat_id = _private_self_chat_id(chat, sender)
        if chat_id is None or not isinstance(chat, Mapping):
            return
        text = str(message.get('text') or '').strip()
        if not text:
            return
        username = str(chat.get('username') or '')
        if not username and isinstance(sender, Mapping):
            username = str(sender.get('username') or '')

        parts = text.split(maxsplit=1)
        command = parts[0].split('@', maxsplit=1)[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ''

        if command == '/start':
            self._handle_start(chat_id, arg, username)
        elif command == '/stop':
            self._handle_stop(chat_id)
        elif command in constants.TELEGRAM_READONLY_COMMANDS:
            self._handle_readonly_command(chat_id, command, arg)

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
        data = str(callback_query.get('data') or '').strip()
        message = callback_query.get('message')
        if not isinstance(message, Mapping):
            self._safe_answer(
                callback_query_id,
                str(_('Не удалось выполнить действие.')),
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
        scope_parsed = _parse_scope_callback(data)
        parsed = _parse_callback_action(data)
        if scope_parsed is not None:
            self._handle_scope_callback(
                callback_query_id=callback_query_id,
                chat_id=chat_id,
                message=message,
                user=connection.user,
                command=scope_parsed[0],
                scope=scope_parsed[1],
            )
            return
        if parsed is None:
            self._safe_answer(
                callback_query_id,
                str(_('Некорректное действие.')),
            )
            return
        self._process_notification_callback(
            callback_query_id=callback_query_id,
            chat_id=chat_id,
            message=message,
            user=connection.user,
            action=parsed[0],
            notification_id=parsed[1],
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

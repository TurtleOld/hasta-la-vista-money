"""Personal Telegram delivery channel for new-device login alerts."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.protocols.telegram import (
        TelegramBotClientProtocol,
    )
    from hasta_la_vista_money.notifications.repositories.telegram_repository import (  # noqa: E501
        TelegramConnectionRepository,
    )
    from hasta_la_vista_money.users.models import User

logger = structlog.get_logger(__name__)


class TelegramNewLoginChannel:
    """Delivers immediate new-device login alerts to personal chats."""

    def __init__(
        self,
        *,
        connection_repository: TelegramConnectionRepository,
        bot_client: TelegramBotClientProtocol,
    ) -> None:
        self._connection_repository = connection_repository
        self._bot_client = bot_client

    def is_configured(self) -> bool:
        return bool(self._bot_client.is_configured())

    def send_message(
        self,
        *,
        user: User,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> bool:
        if not self.is_configured():
            return False
        connection = self._connection_repository.get_active_personal_by_user(
            user,
        )
        if (
            connection is None
            or connection.chat_id is None
            or connection.chat_id <= 0
        ):
            return False
        chat_id = connection.chat_id
        try:
            self._bot_client.send_message(
                chat_id,
                text,
                reply_markup=reply_markup,
                parse_mode=None,
            )
        except TelegramBotAPIError as exc:
            if exc.is_permanent_blocked:
                self._connection_repository.deactivate_by_chat_id(chat_id)
            logger.warning(
                'new_login_telegram_delivery_failed',
                status_code=exc.status_code,
                retryable=exc.retryable,
                blocked=exc.is_permanent_blocked,
            )
            return False
        except Exception:
            logger.exception('new_login_telegram_delivery_failed')
            return False
        return True

"""Personal Telegram delivery channel for password reset links."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from django.conf import settings

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
)
from hasta_la_vista_money.users.services.password_reset import valid_base_url

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.protocols.telegram import (
        TelegramBotClientProtocol,
    )
    from hasta_la_vista_money.notifications.repositories.telegram_repository import (  # noqa: E501
        TelegramConnectionRepository,
    )
    from hasta_la_vista_money.users.models import User

logger = logging.getLogger(__name__)


def _reset_timeout_hours() -> int:
    raw = getattr(
        settings,
        'PASSWORD_RESET_TIMEOUT',
        constants.PASSWORD_RESET_DEFAULT_TIMEOUT_SECONDS,
    )
    seconds = (
        int(raw)
        if isinstance(raw, int) and raw > 0
        else (constants.PASSWORD_RESET_DEFAULT_TIMEOUT_SECONDS)
    )
    return max(seconds // constants.SECONDS_PER_HOUR, 1)


class TelegramPasswordResetChannel:
    """Delivers one-time password reset links to personal Telegram chats."""

    def __init__(
        self,
        *,
        connection_repository: TelegramConnectionRepository,
        bot_client: TelegramBotClientProtocol,
    ) -> None:
        self._connection_repository = connection_repository
        self._bot_client = bot_client

    def is_configured(self) -> bool:
        return bool(self._bot_client.is_configured() and valid_base_url())

    def send_reset_link(self, *, user: User, reset_url: str) -> bool:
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
        text = str(constants.PASSWORD_RESET_TELEGRAM_BODY) % {
            'reset_url': reset_url,
            'timeout_hours': _reset_timeout_hours(),
        }
        try:
            self._bot_client.send_message(
                chat_id,
                text,
                parse_mode=None,
            )
        except TelegramBotAPIError as exc:
            if exc.is_permanent_blocked:
                self._connection_repository.deactivate_by_chat_id(chat_id)
            logger.warning(
                'password_reset_telegram_delivery_failed '
                'status_code=%s retryable=%s blocked=%s',
                exc.status_code,
                exc.retryable,
                exc.is_permanent_blocked,
            )
            return False
        return True

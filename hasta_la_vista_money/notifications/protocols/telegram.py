from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.models import (
        TelegramConnection,
        TelegramLinkToken,
    )
    from hasta_la_vista_money.notifications.types import DeliveryResult
    from hasta_la_vista_money.users.models import User


class TelegramBotClientProtocol(Protocol):
    def is_configured(self) -> bool: ...

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str | None = 'HTML',
    ) -> dict[str, Any]: ...

    def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str = '',
        show_alert: bool = False,
    ) -> None: ...

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str | None = 'HTML',
    ) -> None: ...

    def edit_message_reply_markup(
        self,
        chat_id: int,
        message_id: int,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> None: ...

    def set_my_commands(
        self,
        commands: Sequence[Mapping[str, str]],
    ) -> bool: ...

    def set_webhook(self, url: str, *, secret_token: str) -> bool: ...

    def get_webhook_info(self) -> dict[str, Any]: ...

    def delete_webhook(self) -> bool: ...


class TelegramLinkServiceProtocol(Protocol):
    def is_configured(self) -> bool: ...

    def get_connection(self, user: 'User') -> 'TelegramConnection | None': ...

    def create_link_token(
        self,
        user: 'User',
    ) -> tuple[str, 'TelegramLinkToken', str]: ...

    def consume_link_token(
        self,
        raw_token: str,
        *,
        chat_id: int,
        telegram_username: str = '',
    ) -> 'TelegramConnection | None': ...

    def disconnect(self, user: 'User') -> bool: ...

    def stop_by_chat_id(self, chat_id: int) -> bool: ...

    def deactivate_by_chat_id(self, chat_id: int) -> bool: ...

    def send_test_notification(self, user: 'User') -> 'DeliveryResult': ...


class TelegramCommandServiceProtocol(Protocol):
    def has_family_group(self, user: 'User') -> bool: ...

    def render_command(
        self,
        user: 'User',
        command: str,
        *,
        scope: str = 'my',
    ) -> tuple[str, dict[str, Any] | None]: ...


class TelegramWebhookServiceProtocol(Protocol):
    def handle_update(self, payload: Mapping[str, Any]) -> None: ...


class TelegramWebhookAdminServiceProtocol(Protocol):
    def get_status(
        self,
        *,
        include_live: bool = False,
    ) -> dict[str, Any]: ...

    def register_webhook(self, explicit_url: str | None = None) -> str: ...

    def delete_webhook(self) -> bool: ...

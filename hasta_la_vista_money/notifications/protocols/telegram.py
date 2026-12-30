from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from django.contrib.auth.models import Group

    from hasta_la_vista_money.notifications.models import (
        FamilyTelegramChat,
        FamilyTelegramLinkToken,
        TelegramConnection,
        TelegramLinkToken,
    )
    from hasta_la_vista_money.notifications.services.telegram_quick_entry_service import (  # noqa: E501
        QuickEntryResponse,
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

    def get_file(self, file_id: str) -> dict[str, Any]: ...

    def download_file(
        self,
        file_path: str,
        *,
        max_bytes: int | None = None,
    ) -> bytes: ...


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
        group_id: int | None = None,
    ) -> tuple[str, dict[str, Any] | None]: ...


class TelegramQuickEntryServiceProtocol(Protocol):
    def handle_text_entry(
        self,
        user: 'User',
        connection: 'TelegramConnection',
        text: str,
        *,
        chat_id: int | None = None,
        author_label: str | None = None,
    ) -> 'QuickEntryResponse': ...

    def handle_draft_category(
        self,
        user: 'User',
        chat_id: int,
        draft_token: str,
        category_id: int,
    ) -> 'QuickEntryResponse': ...

    def handle_draft_cancel(
        self,
        user: 'User',
        chat_id: int,
        draft_token: str,
    ) -> 'QuickEntryResponse': ...

    def handle_show_summary(
        self,
        user: 'User',
        transaction_id: int,
        *,
        author_label: str | None = None,
    ) -> 'QuickEntryResponse': ...

    def handle_show_categories(
        self,
        user: 'User',
        transaction_id: int,
    ) -> 'QuickEntryResponse': ...

    def handle_set_category(
        self,
        user: 'User',
        transaction_id: int,
        category_id: int,
        *,
        author_label: str | None = None,
    ) -> 'QuickEntryResponse': ...

    def handle_show_accounts(
        self,
        user: 'User',
        transaction_id: int,
    ) -> 'QuickEntryResponse': ...

    def handle_set_account(
        self,
        user: 'User',
        transaction_id: int,
        account_id: int,
        *,
        author_label: str | None = None,
    ) -> 'QuickEntryResponse': ...

    def handle_delete_transaction(
        self,
        user: 'User',
        transaction_id: int,
    ) -> 'QuickEntryResponse': ...


class TelegramReceiptServiceProtocol(Protocol):
    def process_incoming_photo(
        self,
        *,
        chat_id: int,
        file_id: str,
        caption: str = '',
        declared_size: int | None = None,
    ) -> None: ...

    def notify_processing_result(self, processing_log_id: int) -> None: ...

    def handle_show_summary(
        self,
        user: 'User',
        receipt_id: int,
    ) -> 'QuickEntryResponse': ...

    def handle_show_accounts(
        self,
        user: 'User',
        receipt_id: int,
    ) -> 'QuickEntryResponse': ...

    def handle_set_account(
        self,
        user: 'User',
        receipt_id: int,
        account_id: int,
    ) -> 'QuickEntryResponse': ...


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


class FamilyTelegramChatServiceProtocol(Protocol):
    def is_configured(self) -> bool: ...

    def get_by_chat_id(self, chat_id: int) -> 'FamilyTelegramChat | None': ...

    def get_active_by_chat_id(
        self,
        chat_id: int,
    ) -> 'FamilyTelegramChat | None': ...

    def get_chats_for_groups(
        self,
        group_ids: Sequence[int],
    ) -> dict[int, 'FamilyTelegramChat']: ...

    def require_owner(self, user: 'User', group: 'Group') -> None: ...

    def create_link_token(
        self,
        user: 'User',
        group: 'Group',
    ) -> tuple[str, 'FamilyTelegramLinkToken', str]: ...

    def consume_link_token(
        self,
        raw_token: str,
        *,
        chat_id: int,
        chat_title: str,
        from_telegram_id: int,
    ) -> tuple['FamilyTelegramChat | None', str]: ...

    def disconnect(self, user: 'User', group: 'Group') -> bool: ...

    def disconnect_from_chat(
        self,
        chat_id: int,
        *,
        from_telegram_id: int,
    ) -> tuple[bool, str]: ...

    def set_send_family_alerts(
        self,
        user: 'User',
        group: 'Group',
        *,
        enabled: bool,
    ) -> 'FamilyTelegramChat | None': ...

    def set_send_new_login_alerts(
        self,
        user: 'User',
        group: 'Group',
        *,
        enabled: bool,
    ) -> 'FamilyTelegramChat | None': ...

    def authorize_member(
        self,
        family_chat: 'FamilyTelegramChat',
        *,
        from_telegram_id: int,
    ) -> tuple['TelegramConnection | None', str]: ...

    def handle_chat_migration(
        self,
        old_chat_id: int,
        new_chat_id: int,
    ) -> bool: ...

    def deactivate_by_chat_id(self, chat_id: int) -> bool: ...

    def send_new_login_alerts(
        self,
        user: 'User',
        *,
        text: str,
        dedup_key: str,
    ) -> int: ...

    def dispatch_family_alerts(self) -> int: ...

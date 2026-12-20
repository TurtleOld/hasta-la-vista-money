import hashlib
import secrets
from datetime import timedelta
from typing import TYPE_CHECKING

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.models import (
    NotificationDeliveryLog,
    TelegramConnection,
    TelegramLinkToken,
)
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
    format_delivery_error,
)
from hasta_la_vista_money.notifications.types import DeliveryResult
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.protocols.telegram import (
        TelegramBotClientProtocol,
    )
    from hasta_la_vista_money.notifications.repositories import (
        NotificationPreferenceRepository,
    )
    from hasta_la_vista_money.notifications.repositories.telegram_repository import (  # noqa: E501
        TelegramConnectionRepository,
        TelegramLinkTokenRepository,
    )


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode('utf-8')).hexdigest()


def _bot_username() -> str:
    return (
        str(getattr(settings, 'TELEGRAM_BOT_USERNAME', '') or '')
        .strip()
        .lstrip('@')
    )


class TelegramLinkService:
    def __init__(
        self,
        *,
        connection_repository: 'TelegramConnectionRepository',
        token_repository: 'TelegramLinkTokenRepository',
        preference_repository: 'NotificationPreferenceRepository',
        bot_client: 'TelegramBotClientProtocol',
    ) -> None:
        self.connection_repository = connection_repository
        self.token_repository = token_repository
        self.preference_repository = preference_repository
        self.bot_client = bot_client

    def is_configured(self) -> bool:
        return self.bot_client.is_configured()

    def get_connection(self, user: 'User') -> TelegramConnection | None:
        return self.connection_repository.get_by_user(user)

    @staticmethod
    def _lock_user(user_id: int) -> None:
        if connection.vendor == 'postgresql':
            with connection.cursor() as cursor:
                cursor.execute(
                    'SELECT pg_advisory_xact_lock(hashtext(%s), %s)',
                    ['telegram_link', user_id],
                )
        else:
            User.objects.select_for_update().filter(pk=user_id).first()

    def create_link_token(
        self,
        user: 'User',
    ) -> tuple[str, TelegramLinkToken, str]:
        raw_token = secrets.token_urlsafe(constants.TELEGRAM_LINK_TOKEN_BYTES)
        token_hash = _hash_token(raw_token)
        now = timezone.now()
        expires_at = now + timedelta(
            minutes=constants.TELEGRAM_LINK_TOKEN_TTL_MINUTES,
        )
        with transaction.atomic():
            self._lock_user(user.pk)
            self.token_repository.invalidate_unused_for_user(user, now)
            token_obj = self.token_repository.create(
                user,
                token_hash=token_hash,
                expires_at=expires_at,
            )
        username = _bot_username()
        deep_link = (
            f'https://t.me/{username}?start={raw_token}' if username else ''
        )
        return raw_token, token_obj, deep_link

    def consume_link_token(
        self,
        raw_token: str,
        *,
        chat_id: int,
        telegram_username: str = '',
    ) -> TelegramConnection | None:
        clean_token = raw_token.strip()
        if not clean_token:
            return None
        token_hash = _hash_token(clean_token)
        user_id = self.token_repository.get_user_id_by_token_hash(token_hash)
        if user_id is None:
            return None
        with transaction.atomic():
            self._lock_user(user_id)
            now = timezone.now()
            token = self.token_repository.consume(token_hash, now)
            if token is None:
                return None
            connection_obj = self.connection_repository.bind_chat(
                token.user,
                chat_id=chat_id,
                telegram_username=telegram_username,
                now=now,
            )
            if connection_obj is None:
                transaction.set_rollback(True)
                return None
            preference = self.preference_repository.get_or_create(token.user)
            if not preference.telegram_enabled:
                preference.telegram_enabled = True
                preference.save(
                    update_fields=['telegram_enabled', 'updated_at'],
                )
            return connection_obj

    def disconnect(self, user: 'User') -> bool:
        with transaction.atomic():
            self._lock_user(user.pk)
            removed = self.connection_repository.disconnect_user(user)
            self.token_repository.invalidate_unused_for_user(
                user,
                timezone.now(),
            )
            preference = self.preference_repository.get_existing(user)
            if preference is not None and preference.telegram_enabled:
                preference.telegram_enabled = False
                preference.save(
                    update_fields=['telegram_enabled', 'updated_at'],
                )
            return removed

    def stop_by_chat_id(self, chat_id: int) -> bool:
        user_id = self.connection_repository.get_user_id_by_chat_id(chat_id)
        if user_id is None:
            return False
        with transaction.atomic():
            self._lock_user(user_id)
            user = self.connection_repository.stop_by_chat_id(chat_id)
            if user is None or user.pk != user_id:
                if user is None:
                    return False
                transaction.set_rollback(True)
                return False
            self.token_repository.invalidate_unused_for_user(
                user,
                timezone.now(),
            )
            preference = self.preference_repository.get_existing(user)
            if preference is not None and preference.telegram_enabled:
                preference.telegram_enabled = False
                preference.save(
                    update_fields=['telegram_enabled', 'updated_at'],
                )
            return True

    def deactivate_by_chat_id(self, chat_id: int) -> bool:
        return self.connection_repository.deactivate_by_chat_id(chat_id)

    def send_test_notification(self, user: 'User') -> DeliveryResult:
        if not self.bot_client.is_configured():
            return DeliveryResult(
                status=NotificationDeliveryLog.Status.SKIPPED,
                error_message='telegram_not_configured',
            )
        connection = self.connection_repository.get_active_by_user(user)
        if connection is None or connection.chat_id is None:
            return DeliveryResult(
                status=NotificationDeliveryLog.Status.SKIPPED,
                error_message='telegram_not_connected',
            )
        chat_id = connection.chat_id
        text = str(
            _(
                'Тестовое уведомление от <b>Hasta La Vista, Money!</b>\n'
                'Доставка в Telegram работает корректно.',
            ),
        )
        try:
            self.bot_client.send_message(chat_id, text)
        except TelegramBotAPIError as exc:
            if exc.is_permanent_blocked:
                self.connection_repository.deactivate_by_chat_id(chat_id)
            return DeliveryResult(
                status=NotificationDeliveryLog.Status.FAILED,
                error_message=format_delivery_error(exc),
                retry_after=exc.retry_after if exc.retryable else None,
            )
        return DeliveryResult(status=NotificationDeliveryLog.Status.SENT)

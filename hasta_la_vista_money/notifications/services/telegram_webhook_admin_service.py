from typing import Any, Final
from urllib.parse import urljoin, urlsplit, urlunsplit

from django.conf import settings
from django.urls import reverse

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.protocols import (
    TelegramBotClientProtocol,
)
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
)

_ASCII_SPACE: Final = 32
_ASCII_DEL: Final = 127


class TelegramWebhookConfigError(ValueError):
    """Raised when Telegram webhook configuration or URL is invalid."""


def _setting_value(name: str) -> str:
    return str(getattr(settings, name, '') or '').strip()


def _has_control_or_whitespace(value: str) -> bool:
    return any(ord(ch) <= _ASCII_SPACE or ord(ch) == _ASCII_DEL for ch in value)


def validate_https_url(url: str) -> str:
    if not url or _has_control_or_whitespace(url):
        msg = 'Telegram webhook URL must use HTTPS.'
        raise TelegramWebhookConfigError(msg)
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        msg = 'Telegram webhook URL is invalid.'
        raise TelegramWebhookConfigError(msg) from exc

    if parsed.scheme.lower() != 'https' or not parsed.hostname:
        msg = 'Telegram webhook URL must use HTTPS.'
        raise TelegramWebhookConfigError(msg)
    if parsed.username is not None or parsed.password is not None:
        msg = 'Telegram webhook URL must not contain credentials.'
        raise TelegramWebhookConfigError(msg)
    _ = port
    return url


def sanitize_url_for_display(url: str) -> str:
    """Return only scheme, host and optional port without secrets."""
    if not url or _has_control_or_whitespace(url):
        return ''
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return ''
    if not parsed.scheme or not parsed.hostname:
        return ''
    host = parsed.hostname
    if ':' in host and not host.startswith('['):
        host = f'[{host}]'
    netloc = f'{host}:{port}' if port is not None else host
    return urlunsplit((parsed.scheme.lower(), netloc, '', '', ''))


def build_default_webhook_url() -> str:
    override_url = _setting_value('TELEGRAM_WEBHOOK_URL')
    if override_url:
        return validate_https_url(override_url)
    base_url = _setting_value('BASE_URL')
    if not base_url:
        msg = 'BASE_URL is not configured.'
        raise TelegramWebhookConfigError(msg)
    validate_https_url(base_url)
    normalized_base = base_url if base_url.endswith('/') else f'{base_url}/'
    try:
        joined = urljoin(
            normalized_base,
            reverse('notifications:telegram_webhook').lstrip('/'),
        )
    except ValueError as exc:
        msg = 'BASE_URL is invalid.'
        raise TelegramWebhookConfigError(msg) from exc
    return validate_https_url(joined)


class TelegramWebhookAdminService:
    def __init__(self, bot_client: TelegramBotClientProtocol) -> None:
        self.bot_client = bot_client

    def get_status(self, *, include_live: bool = False) -> dict[str, Any]:
        token_configured = bool(_setting_value('TELEGRAM_BOT_TOKEN'))
        secret_configured = bool(_setting_value('TELEGRAM_WEBHOOK_SECRET'))
        base_url_configured = bool(_setting_value('BASE_URL'))
        webhook_url_override_configured = bool(
            _setting_value('TELEGRAM_WEBHOOK_URL'),
        )

        default_webhook_url = ''
        if webhook_url_override_configured or base_url_configured:
            try:
                default_webhook_url = sanitize_url_for_display(
                    build_default_webhook_url(),
                )
            except TelegramWebhookConfigError:
                default_webhook_url = ''

        live_status: dict[str, Any] | None = None
        live_error = ''
        if include_live:
            if not token_configured:
                live_error = 'TELEGRAM_BOT_TOKEN is not configured.'
            else:
                try:
                    info = self.bot_client.get_webhook_info()
                    raw_url = str(info.get('url') or '')
                    live_status = {
                        'url': sanitize_url_for_display(raw_url),
                        'pending_update_count': int(
                            info.get('pending_update_count') or 0,
                        ),
                        'has_last_error': bool(info.get('last_error_message')),
                    }
                except TelegramBotAPIError as exc:
                    live_error = (
                        f'HTTP {exc.status_code}'
                        if exc.status_code is not None
                        else 'api_error'
                    )

        return {
            'token_configured': token_configured,
            'secret_configured': secret_configured,
            'base_url_configured': base_url_configured,
            'default_webhook_url': default_webhook_url,
            'live_status': live_status,
            'live_error': live_error,
        }

    def register_webhook(self, explicit_url: str | None = None) -> str:
        if not _setting_value('TELEGRAM_BOT_TOKEN'):
            msg = 'TELEGRAM_BOT_TOKEN is not configured.'
            raise TelegramWebhookConfigError(msg)

        secret = _setting_value('TELEGRAM_WEBHOOK_SECRET')
        if not secret:
            msg = 'TELEGRAM_WEBHOOK_SECRET is not configured.'
            raise TelegramWebhookConfigError(msg)

        cleaned_url = (explicit_url or '').strip()
        webhook_url = (
            validate_https_url(cleaned_url)
            if cleaned_url
            else build_default_webhook_url()
        )
        self.bot_client.set_webhook(webhook_url, secret_token=secret)
        self.bot_client.set_my_commands(constants.TELEGRAM_BOT_COMMANDS)
        return sanitize_url_for_display(webhook_url)

    def delete_webhook(self) -> bool:
        if not _setting_value('TELEGRAM_BOT_TOKEN'):
            msg = 'TELEGRAM_BOT_TOKEN is not configured.'
            raise TelegramWebhookConfigError(msg)
        return self.bot_client.delete_webhook()

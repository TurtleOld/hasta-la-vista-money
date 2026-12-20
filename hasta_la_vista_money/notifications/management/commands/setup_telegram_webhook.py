from typing import Any
from urllib.parse import urljoin, urlsplit

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse

from config.containers import ApplicationContainer
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
)


def _validate_https_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme.lower() != 'https' or not parsed.hostname:
        msg = 'Telegram webhook URL must use HTTPS.'
        raise CommandError(msg)
    return url


class Command(BaseCommand):
    help = 'Register Telegram Bot API webhook URL with secret token.'

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            '--url',
            dest='webhook_url',
            default='',
            help='Explicit HTTPS webhook URL (defaults to BASE_URL + path).',
        )

    def handle(self, *args: Any, **options: Any) -> None:
        del args
        token = str(getattr(settings, 'TELEGRAM_BOT_TOKEN', '') or '').strip()
        if not token:
            msg = 'TELEGRAM_BOT_TOKEN is not configured.'
            raise CommandError(msg)

        secret = str(
            getattr(settings, 'TELEGRAM_WEBHOOK_SECRET', '') or '',
        ).strip()
        if not secret:
            msg = 'TELEGRAM_WEBHOOK_SECRET is not configured.'
            raise CommandError(msg)

        explicit_url = str(options.get('webhook_url') or '').strip()
        if explicit_url:
            webhook_url = _validate_https_url(explicit_url)
        else:
            base_url = str(getattr(settings, 'BASE_URL', '') or '').strip()
            if not base_url:
                msg = 'BASE_URL is not configured.'
                raise CommandError(msg)
            normalized_base = (
                base_url if base_url.endswith('/') else f'{base_url}/'
            )
            webhook_url = _validate_https_url(
                urljoin(
                    normalized_base,
                    reverse('notifications:telegram_webhook').lstrip('/'),
                ),
            )

        client = ApplicationContainer().notifications.telegram_bot_client()
        try:
            client.set_webhook(webhook_url, secret_token=secret)
        except TelegramBotAPIError as exc:
            msg = f'Failed to register Telegram webhook: {exc.description}'
            raise CommandError(msg) from exc

        self.stdout.write(
            self.style.SUCCESS(f'Telegram webhook registered: {webhook_url}'),
        )

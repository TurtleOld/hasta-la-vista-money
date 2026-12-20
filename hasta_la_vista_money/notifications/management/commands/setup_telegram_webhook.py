from typing import Any

from django.core.management.base import BaseCommand, CommandError

from config.containers import ApplicationContainer
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
)
from hasta_la_vista_money.notifications.services.telegram_webhook_admin_service import (  # noqa: E501
    TelegramWebhookConfigError,
)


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
        explicit_url = str(options.get('webhook_url') or '').strip() or None
        container = ApplicationContainer()
        service = container.notifications.telegram_webhook_admin_service()
        try:
            webhook_url = service.register_webhook(explicit_url=explicit_url)
        except TelegramWebhookConfigError as exc:
            raise CommandError(str(exc)) from exc
        except TelegramBotAPIError as exc:
            detail = (
                f'HTTP {exc.status_code}'
                if exc.status_code is not None
                else type(exc).__name__
            )
            msg = f'Failed to register Telegram webhook ({detail}).'
            raise CommandError(msg) from None

        self.stdout.write(
            self.style.SUCCESS(f'Telegram webhook registered: {webhook_url}'),
        )

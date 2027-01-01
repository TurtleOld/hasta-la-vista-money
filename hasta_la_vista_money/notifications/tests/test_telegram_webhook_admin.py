from io import StringIO
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
    TelegramBotClient,
)
from hasta_la_vista_money.notifications.services.telegram_webhook_admin_service import (  # noqa: E501
    TelegramWebhookAdminService,
    TelegramWebhookConfigError,
    build_default_webhook_url,
    sanitize_url_for_display,
    validate_https_url,
)
from hasta_la_vista_money.users.models import User

_BOT_TOKEN = '123456:SECRET_TEST_TOKEN'
_WEBHOOK_SECRET = 'super-secret-webhook-value'
_BASE_URL = 'https://example.com'


class TelegramBotClientWebhookMethodsTest(TestCase):
    @override_settings(TELEGRAM_BOT_TOKEN=_BOT_TOKEN)
    def test_get_webhook_info_and_delete_webhook_call_expected_methods(
        self,
    ) -> None:
        client = TelegramBotClient()
        expected = {
            'url': 'https://example.com/notifications/telegram/webhook/',
            'pending_update_count': 2,
            'last_error_message': '',
        }
        with patch.object(
            client,
            '_call',
            return_value=expected,
        ) as mock_call:
            self.assertEqual(client.get_webhook_info(), expected)
            mock_call.assert_called_once_with('getWebhookInfo', {})

        with patch.object(client, '_call', return_value={}) as mock_call:
            self.assertTrue(client.delete_webhook())
            mock_call.assert_called_once_with('deleteWebhook', {})


class TelegramWebhookAdminServiceTest(TestCase):
    def _service(self, client: Any = None) -> TelegramWebhookAdminService:
        return TelegramWebhookAdminService(bot_client=client or MagicMock())

    def test_validate_https_url_rejects_non_https_and_malformed(self) -> None:
        invalid_urls = (
            'http://example.com/webhook/',
            'https:///missing-host',
            'https://example.com:notaport/webhook/',
            'https://[::1/webhook/',
            'https://user:pass@example.com/webhook/',
            'https://example.com/webhook/\n',
            'https://example.com/web hook/',
        )
        for url in invalid_urls:
            with (
                self.subTest(url=url),
                self.assertRaises(TelegramWebhookConfigError),
            ):
                validate_https_url(url)

    def test_sanitize_url_for_display_strips_sensitive_parts(self) -> None:
        self.assertEqual(
            sanitize_url_for_display(
                'https://user:pass@example.com:8443/hook/?token=abc#frag',
            ),
            'https://example.com:8443',
        )
        self.assertEqual(
            sanitize_url_for_display('https://example.com:bad/hook/'),
            '',
        )

    @override_settings(
        TELEGRAM_BOT_TOKEN=_BOT_TOKEN,
        TELEGRAM_WEBHOOK_SECRET=_WEBHOOK_SECRET,
        BASE_URL='https://[::1',
    )
    def test_broken_base_url_raises_config_error(self) -> None:
        service = self._service()
        status_data = service.get_status(include_live=False)
        self.assertEqual(status_data['default_webhook_url'], '')
        with self.assertRaises(TelegramWebhookConfigError):
            service.register_webhook()

    @override_settings(
        TELEGRAM_BOT_TOKEN=_BOT_TOKEN,
        TELEGRAM_WEBHOOK_SECRET=_WEBHOOK_SECRET,
        BASE_URL=_BASE_URL,
    )
    def test_get_status_without_and_with_live_check(self) -> None:
        bot_client = MagicMock()
        bot_client.get_webhook_info.return_value = {
            'url': 'https://example.com/notifications/telegram/webhook/',
            'pending_update_count': 3,
            'last_error_message': 'Wrong response',
        }
        service = self._service(bot_client)

        static_status = service.get_status(include_live=False)
        self.assertTrue(static_status['token_configured'])
        self.assertTrue(static_status['secret_configured'])
        self.assertTrue(static_status['base_url_configured'])
        self.assertEqual(
            static_status['default_webhook_url'],
            'https://example.com',
        )
        self.assertIsNone(static_status['live_status'])
        bot_client.get_webhook_info.assert_not_called()

        live_status = service.get_status(include_live=True)
        self.assertEqual(
            live_status['live_status'],
            {
                'url': 'https://example.com',
                'pending_update_count': 3,
                'has_last_error': True,
            },
        )
        self.assertEqual(live_status['live_error'], '')

    @override_settings(
        TELEGRAM_BOT_TOKEN=_BOT_TOKEN,
        TELEGRAM_WEBHOOK_SECRET=_WEBHOOK_SECRET,
        BASE_URL=_BASE_URL,
    )
    def test_get_status_handles_api_error(self) -> None:
        bot_client = MagicMock()
        bot_client.get_webhook_info.side_effect = TelegramBotAPIError(
            'Bad Gateway',
            status_code=502,
        )
        status_data = self._service(bot_client).get_status(include_live=True)
        self.assertIsNone(status_data['live_status'])
        self.assertEqual(status_data['live_error'], 'HTTP 502')

    @override_settings(
        TELEGRAM_BOT_TOKEN='',
        TELEGRAM_WEBHOOK_SECRET='',
        BASE_URL='',
    )
    def test_register_and_delete_require_configuration(self) -> None:
        service = self._service()
        with self.assertRaises(TelegramWebhookConfigError):
            service.register_webhook()
        with self.assertRaises(TelegramWebhookConfigError):
            service.delete_webhook()

    @override_settings(
        TELEGRAM_BOT_TOKEN=_BOT_TOKEN,
        TELEGRAM_WEBHOOK_SECRET=_WEBHOOK_SECRET,
        BASE_URL=_BASE_URL,
    )
    def test_register_webhook_default_and_explicit_url(self) -> None:
        bot_client = MagicMock()
        service = self._service(bot_client)

        default_url = service.register_webhook()
        self.assertEqual(
            default_url,
            'https://example.com',
        )
        bot_client.set_webhook.assert_called_with(
            'https://example.com/notifications/telegram/webhook/',
            secret_token=_WEBHOOK_SECRET,
        )

        explicit = 'https://custom.example.org/tg/hook/'
        self.assertEqual(
            service.register_webhook(explicit_url=explicit),
            'https://custom.example.org',
        )
        bot_client.set_webhook.assert_called_with(
            explicit,
            secret_token=_WEBHOOK_SECRET,
        )

        insecure_url = 'http://insecure.example.org/'
        with self.assertRaises(TelegramWebhookConfigError):
            service.register_webhook(explicit_url=insecure_url)

    @override_settings(
        TELEGRAM_BOT_TOKEN=_BOT_TOKEN,
        TELEGRAM_WEBHOOK_SECRET=_WEBHOOK_SECRET,
        BASE_URL='',
        TELEGRAM_WEBHOOK_URL=(
            'https://tg.example.com:8443/notifications/telegram/webhook/'
        ),
    )
    def test_webhook_url_override_with_custom_port(self) -> None:
        expected = 'https://tg.example.com:8443/notifications/telegram/webhook/'
        self.assertEqual(build_default_webhook_url(), expected)

        bot_client = MagicMock()
        service = self._service(bot_client)
        status_data = service.get_status(include_live=False)
        self.assertEqual(
            status_data['default_webhook_url'],
            'https://tg.example.com:8443',
        )

        result = service.register_webhook()
        self.assertEqual(result, 'https://tg.example.com:8443')
        bot_client.set_webhook.assert_called_once_with(
            expected,
            secret_token=_WEBHOOK_SECRET,
        )

    def test_invalid_webhook_url_override_raises_config_error(self) -> None:
        invalid_urls = (
            'http://tg.example.com:8443/notifications/telegram/webhook/',
            'https://user:pass@tg.example.com:8443/hook/',
            'https://tg.example.com:8443/web hook/',
        )
        for url in invalid_urls:
            with (
                self.subTest(url=url),
                override_settings(
                    TELEGRAM_BOT_TOKEN=_BOT_TOKEN,
                    TELEGRAM_WEBHOOK_SECRET=_WEBHOOK_SECRET,
                    BASE_URL='',
                    TELEGRAM_WEBHOOK_URL=url,
                ),
            ):
                service = self._service()
                self.assertEqual(
                    service.get_status(include_live=False)[
                        'default_webhook_url'
                    ],
                    '',
                )
                with self.assertRaises(TelegramWebhookConfigError):
                    build_default_webhook_url()

    @override_settings(
        TELEGRAM_BOT_TOKEN=_BOT_TOKEN,
        TELEGRAM_WEBHOOK_SECRET=_WEBHOOK_SECRET,
        BASE_URL=_BASE_URL,
        TELEGRAM_WEBHOOK_URL='',
    )
    def test_empty_webhook_url_override_falls_back_to_base_url(self) -> None:
        self.assertEqual(
            build_default_webhook_url(),
            'https://example.com/notifications/telegram/webhook/',
        )


class SetupTelegramWebhookCommandTest(TestCase):
    @override_settings(
        TELEGRAM_BOT_TOKEN=_BOT_TOKEN,
        TELEGRAM_WEBHOOK_SECRET=_WEBHOOK_SECRET,
        BASE_URL=_BASE_URL,
    )
    def test_command_delegates_to_service(self) -> None:
        mock_service = MagicMock()
        mock_service.register_webhook.return_value = (
            'https://example.com/notifications/telegram/webhook/'
        )
        stdout = StringIO()
        with patch(
            'hasta_la_vista_money.notifications.management.commands.'
            'setup_telegram_webhook.ApplicationContainer',
        ) as mock_container:
            mock_container.return_value.notifications.telegram_webhook_admin_service.return_value = mock_service  # noqa: E501
            call_command('setup_telegram_webhook', stdout=stdout)

        mock_service.register_webhook.assert_called_once_with(
            explicit_url=None,
        )
        self.assertIn('Telegram webhook registered', stdout.getvalue())

    def test_command_converts_config_error_to_command_error(self) -> None:
        mock_service = MagicMock()
        mock_service.register_webhook.side_effect = TelegramWebhookConfigError(
            'TELEGRAM_BOT_TOKEN is not configured.',
        )
        with (
            patch(
                'hasta_la_vista_money.notifications.management.commands.'
                'setup_telegram_webhook.ApplicationContainer',
            ) as mock_container,
            self.assertRaises(CommandError),
        ):
            mock_container.return_value.notifications.telegram_webhook_admin_service.return_value = mock_service  # noqa: E501
            call_command('setup_telegram_webhook')

    def test_command_suppresses_api_error_traceback_context(self) -> None:
        mock_service = MagicMock()
        mock_service.register_webhook.side_effect = TelegramBotAPIError(
            'raw secret description',
            status_code=500,
        )
        with (
            patch(
                'hasta_la_vista_money.notifications.management.commands.'
                'setup_telegram_webhook.ApplicationContainer',
            ) as mock_container,
            self.assertRaises(CommandError) as ctx,
        ):
            mock_container.return_value.notifications.telegram_webhook_admin_service.return_value = mock_service  # noqa: E501
            call_command('setup_telegram_webhook')
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)
        self.assertNotIn('raw secret description', str(ctx.exception))


@override_settings(
    TELEGRAM_BOT_TOKEN=_BOT_TOKEN,
    TELEGRAM_WEBHOOK_SECRET=_WEBHOOK_SECRET,
    BASE_URL=_BASE_URL,
)
class TelegramWebhookAdminViewsTest(TestCase):
    user: ClassVar[User]
    staff_user: ClassVar[User]
    superuser: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username='regular-user')
        cls.staff_user = User.objects.create_user(
            username='staff-user',
            is_staff=True,
        )
        cls.superuser = User.objects.create_superuser(
            username='super-user',
            email='super@example.com',
            password='password123',
        )

    def setUp(self) -> None:
        self.status_url = reverse('notifications:telegram_webhook_status')
        self.register_url = reverse('notifications:telegram_webhook_register')
        self.delete_url = reverse('notifications:telegram_webhook_delete')

    def test_access_control_strictly_superuser(self) -> None:
        for url in (self.status_url, self.register_url, self.delete_url):
            with self.subTest(url=url, actor='anonymous'):
                response = self.client.post(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse('login'), response['Location'])

        for actor, user in (
            ('regular', self.user),
            ('staff', self.staff_user),
        ):
            self.client.force_login(user)
            for url in (self.status_url, self.register_url, self.delete_url):
                with self.subTest(url=url, actor=actor):
                    self.assertEqual(self.client.post(url).status_code, 403)

    def test_profile_block_visibility_and_no_secret_leak(self) -> None:
        for user, expected in (
            (self.user, False),
            (self.staff_user, False),
            (self.superuser, True),
        ):
            self.client.force_login(user)
            response = self.client.get(
                f'{reverse("users:profile", args=[user.pk])}?tab=notifications',
            )
            self.assertEqual(response.status_code, 200)
            html = response.content.decode()
            self.assertEqual(self.register_url in html, expected)
            self.assertNotIn(_BOT_TOKEN, html)
            self.assertNotIn(_WEBHOOK_SECRET, html)

    def test_superuser_get_returns_405_and_missing_csrf_returns_403(
        self,
    ) -> None:
        self.client.force_login(self.superuser)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.superuser)
        for url in (self.status_url, self.register_url, self.delete_url):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 405)
                self.assertEqual(csrf_client.post(url).status_code, 403)

    def test_superuser_post_actions(self) -> None:
        self.client.force_login(self.superuser)
        with patch.object(
            TelegramBotClient,
            'get_webhook_info',
            return_value={
                'url': 'https://example.com/notifications/telegram/webhook/?s=1',
                'pending_update_count': 7,
                'last_error_message': 'timeout',
            },
        ):
            response = self.client.post(self.status_url)
        self.assertEqual(response.status_code, 302)
        status_page = self.client.get(response['Location'])
        self.assertEqual(status_page.status_code, 200)
        self.assertContains(status_page, 'https://example.com')
        self.assertNotContains(status_page, '?s=1')
        self.assertNotContains(status_page, 'timeout')
        self.assertContains(status_page, '7')
        reload_page = self.client.get(
            f'{reverse("users:profile", args=[self.superuser.pk])}'
            '?tab=notifications',
        )
        self.assertEqual(reload_page.status_code, 200)
        self.assertNotContains(reload_page, 'Ожидающих обновлений: 7')

        with patch.object(
            TelegramBotClient,
            'set_webhook',
            return_value=True,
        ) as mock_set:
            response = self.client.post(
                self.register_url,
                {'webhook_url': 'https://evil.example.com/hook/'},
            )
        self.assertEqual(response.status_code, 302)
        mock_set.assert_called_once_with(
            'https://example.com/notifications/telegram/webhook/',
            secret_token=_WEBHOOK_SECRET,
        )

        with patch.object(
            TelegramBotClient,
            'delete_webhook',
            return_value=True,
        ) as mock_delete:
            response = self.client.post(self.delete_url)
        self.assertEqual(response.status_code, 302)
        mock_delete.assert_called_once_with()

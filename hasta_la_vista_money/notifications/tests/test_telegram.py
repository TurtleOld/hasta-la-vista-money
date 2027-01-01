import hashlib
import json
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from io import StringIO
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

import httpx
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationDeliveryLog,
    NotificationPreference,
    TelegramConnection,
    TelegramLinkToken,
)
from hasta_la_vista_money.notifications.services.channels.telegram_channel import (  # noqa: E501
    TelegramNotificationChannel,
)
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
    TelegramBotClient,
    TelegramTokenRedactionFilter,
    _proxy_url,
)
from hasta_la_vista_money.notifications.services.telegram_link_service import (
    TelegramLinkService,
)
from hasta_la_vista_money.notifications.services.telegram_webhook_service import (  # noqa: E501
    TelegramWebhookService,
)
from hasta_la_vista_money.notifications.types import (
    DailyDigestPayload,
    DigestGroup,
    DigestItem,
    UpcomingObligation,
    WeeklyBudgetStatus,
    WeeklyCurrencyTotal,
    WeeklySummaryPayload,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User


def _mock_response(
    status_code: int,
    payload: dict[str, Any],
) -> httpx.Response:
    request = httpx.Request('POST', 'https://api.telegram.org/bot/method')
    return httpx.Response(
        status_code=status_code,
        json=payload,
        request=request,
    )


@override_settings(
    TELEGRAM_BOT_TOKEN='123456:TEST-TOKEN',
    TELEGRAM_API_BASE_URL='https://api.telegram.org',
    TELEGRAM_TIMEOUT_SECONDS=5.0,
)
class TelegramBotClientTest(TestCase):
    def test_is_configured_checks_token(self) -> None:
        client = TelegramBotClient()
        self.assertTrue(client.is_configured())
        with override_settings(TELEGRAM_BOT_TOKEN='   '):
            self.assertFalse(client.is_configured())

    def test_send_message_success(self) -> None:
        captured: dict[str, Any] = {}

        def fake_post(url: str, json: dict[str, Any]) -> httpx.Response:
            captured['url'] = url
            captured['json'] = json
            return _mock_response(
                200,
                {'ok': True, 'result': {'message_id': 7}},
            )

        mock_http = MagicMock()
        mock_http.__enter__.return_value = mock_http
        mock_http.post.side_effect = fake_post

        with patch(
            'hasta_la_vista_money.notifications.services.telegram_client.httpx.Client',
            return_value=mock_http,
        ):
            result = TelegramBotClient().send_message(
                42,
                '<b>Hello</b>',
                reply_markup={'inline_keyboard': []},
            )

        self.assertEqual(result, {'message_id': 7})
        self.assertTrue(captured['url'].endswith('/sendMessage'))
        self.assertEqual(captured['json']['chat_id'], 42)
        self.assertEqual(captured['json']['parse_mode'], 'HTML')

    def test_403_classified_as_permanent_blocked(self) -> None:
        mock_http = MagicMock()
        mock_http.__enter__.return_value = mock_http
        mock_http.post.return_value = _mock_response(
            403,
            {
                'ok': False,
                'description': 'Forbidden: bot was blocked by the user',
            },
        )
        with (
            patch(
                'hasta_la_vista_money.notifications.services.telegram_client.httpx.Client',
                return_value=mock_http,
            ),
            self.assertRaises(TelegramBotAPIError) as ctx,
        ):
            TelegramBotClient().send_message(42, 'hi')

        self.assertTrue(ctx.exception.is_permanent_blocked)
        self.assertFalse(ctx.exception.retryable)

    def test_400_chat_not_found_classified_as_permanent_blocked(self) -> None:
        mock_http = MagicMock()
        mock_http.__enter__.return_value = mock_http
        mock_http.post.return_value = _mock_response(
            400,
            {'ok': False, 'description': 'Bad Request: chat not found'},
        )
        with (
            patch(
                'hasta_la_vista_money.notifications.services.telegram_client.httpx.Client',
                return_value=mock_http,
            ),
            self.assertRaises(TelegramBotAPIError) as ctx,
        ):
            TelegramBotClient().send_message(42, 'hi')

        self.assertTrue(ctx.exception.is_permanent_blocked)
        self.assertFalse(ctx.exception.retryable)

    def test_429_is_retryable_with_retry_after(self) -> None:
        mock_http = MagicMock()
        mock_http.__enter__.return_value = mock_http
        mock_http.post.return_value = _mock_response(
            429,
            {
                'ok': False,
                'description': 'Too Many Requests',
                'parameters': {'retry_after': 17},
            },
        )
        with (
            patch(
                'hasta_la_vista_money.notifications.services.telegram_client.httpx.Client',
                return_value=mock_http,
            ),
            self.assertRaises(TelegramBotAPIError) as ctx,
        ):
            TelegramBotClient().send_message(42, 'hi')

        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(ctx.exception.retry_after, 17)
        self.assertFalse(ctx.exception.is_permanent_blocked)

    def test_500_is_retryable(self) -> None:
        mock_http = MagicMock()
        mock_http.__enter__.return_value = mock_http
        mock_http.post.return_value = _mock_response(
            502,
            {'ok': False, 'description': 'Bad Gateway'},
        )
        with (
            patch(
                'hasta_la_vista_money.notifications.services.telegram_client.httpx.Client',
                return_value=mock_http,
            ),
            self.assertRaises(TelegramBotAPIError) as ctx,
        ):
            TelegramBotClient().send_message(42, 'hi')

        self.assertTrue(ctx.exception.retryable)

    def test_connect_error_is_retryable_not_uncertain(self) -> None:
        mock_http = MagicMock()
        mock_http.__enter__.return_value = mock_http
        mock_http.post.side_effect = httpx.ConnectError('refused')
        with (
            patch(
                'hasta_la_vista_money.notifications.services.telegram_client.httpx.Client',
                return_value=mock_http,
            ),
            self.assertRaises(TelegramBotAPIError) as ctx,
        ):
            TelegramBotClient().send_message(42, 'hi')

        self.assertTrue(ctx.exception.retryable)
        self.assertFalse(ctx.exception.is_uncertain)

    def test_read_timeout_is_uncertain_not_retryable(self) -> None:
        mock_http = MagicMock()
        mock_http.__enter__.return_value = mock_http
        mock_http.post.side_effect = httpx.ReadTimeout('timed out')
        with (
            patch(
                'hasta_la_vista_money.notifications.services.telegram_client.httpx.Client',
                return_value=mock_http,
            ),
            self.assertRaises(TelegramBotAPIError) as ctx,
        ):
            TelegramBotClient().send_message(42, 'hi')

        self.assertFalse(ctx.exception.retryable)
        self.assertTrue(ctx.exception.is_uncertain)

    def test_token_redaction_filter_masks_bot_token(self) -> None:
        record = logging.LogRecord(
            name='httpx',
            level=logging.INFO,
            pathname='',
            lineno=0,
            msg='HTTP Request: POST %s "HTTP/1.1 200 OK"',
            args=('https://api.telegram.org/bot123456:SECRET-TOK/sendMessage',),
            exc_info=None,
        )
        flt = TelegramTokenRedactionFilter()
        self.assertTrue(flt.filter(record))
        rendered = record.getMessage()
        self.assertNotIn('SECRET-TOK', rendered)
        self.assertIn('/bot<redacted>/sendMessage', rendered)

    def test_call_uses_no_proxy_when_setting_empty(self) -> None:
        mock_http = MagicMock()
        mock_http.__enter__.return_value = mock_http
        mock_http.post.return_value = _mock_response(
            200,
            {'ok': True, 'result': {'message_id': 1}},
        )
        with (
            override_settings(TELEGRAM_PROXY_URL=''),
            patch(
                'hasta_la_vista_money.notifications.services.telegram_client.httpx.Client',
                return_value=mock_http,
            ) as client_cls,
        ):
            TelegramBotClient().send_message(42, 'hi')

        self.assertIsNone(client_cls.call_args.kwargs['proxy'])

    def test_download_file_uses_no_proxy_when_setting_empty(self) -> None:
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.headers = {}
        mock_response.iter_bytes.return_value = [b'img']
        mock_response.__enter__.return_value = mock_response
        mock_http = MagicMock()
        mock_http.__enter__.return_value = mock_http
        mock_http.stream.return_value = mock_response
        with (
            override_settings(TELEGRAM_PROXY_URL=''),
            patch(
                'hasta_la_vista_money.notifications.services.telegram_client.httpx.Client',
                return_value=mock_http,
            ) as client_cls,
        ):
            data = TelegramBotClient().download_file('photos/file.jpg')

        self.assertEqual(data, b'img')
        self.assertIsNone(client_cls.call_args.kwargs['proxy'])

    def test_call_and_download_file_pass_supported_proxy_schemes(self) -> None:
        proxies = (
            'http://127.0.0.1:8080',
            'https://proxy.example.com:8443',
            'socks5://127.0.0.1:1080',
            'socks5h://127.0.0.1:1080',
        )
        for proxy_url in proxies:
            with (
                self.subTest(proxy=proxy_url),
                override_settings(TELEGRAM_PROXY_URL=proxy_url),
            ):
                mock_http = MagicMock()
                mock_http.__enter__.return_value = mock_http
                mock_http.post.return_value = _mock_response(
                    200,
                    {'ok': True, 'result': {'message_id': 1}},
                )
                mock_stream = MagicMock()
                mock_stream.status_code = 200
                mock_stream.headers = {}
                mock_stream.iter_bytes.return_value = [b'ok']
                mock_stream.__enter__.return_value = mock_stream
                mock_http.stream.return_value = mock_stream
                with patch(
                    'hasta_la_vista_money.notifications.services.telegram_client.httpx.Client',
                    return_value=mock_http,
                ) as client_cls:
                    TelegramBotClient().send_message(42, 'hi')
                    self.assertEqual(
                        client_cls.call_args.kwargs['proxy'],
                        proxy_url,
                    )
                    TelegramBotClient().download_file('photos/file.jpg')
                    self.assertEqual(
                        client_cls.call_args.kwargs['proxy'],
                        proxy_url,
                    )

    def test_socks5h_real_httpx_client_initializes(self) -> None:
        with httpx.Client(proxy='socks5h://127.0.0.1:1080') as client:
            self.assertIsInstance(client, httpx.Client)

    def test_invalid_proxy_scheme_raises_without_leaking_credentials(
        self,
    ) -> None:
        bad_proxies = (
            'ftp://secret-user:super-secret-pass@proxy.example.com:21',
            'secret-user:secret-pass@proxy.example.com:8080',
            'http://secret-user:secret-pass@[bad',
        )
        for bad_proxy in bad_proxies:
            with (
                self.subTest(proxy=bad_proxy),
                override_settings(TELEGRAM_PROXY_URL=bad_proxy),
                self.assertRaises(TelegramBotAPIError) as ctx,
            ):
                TelegramBotClient().send_message(42, 'hi')

            error_text = str(ctx.exception)
            self.assertNotIn('secret-user', error_text)
            self.assertNotIn('secret-pass', error_text)
            self.assertNotIn('super-secret-pass', error_text)


@override_settings(
    TELEGRAM_BOT_TOKEN='123456:TEST-TOKEN',
    TELEGRAM_BOT_USERNAME='hlvm_test_bot',
    TELEGRAM_WEBHOOK_SECRET='super-secret-token',
    BASE_URL='https://money.example.com/',
)
class TelegramLinkAndWebhookTest(TestCase):
    user: ClassVar[User]
    other_user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()
        cls.other_user = UserFactory.create()

    def setUp(self) -> None:
        self.container = ApplicationContainer()
        self.mock_client = MagicMock()
        self.mock_client.is_configured.return_value = True
        self.link_service = TelegramLinkService(
            connection_repository=self.container.notifications.telegram_connection_repository(),
            token_repository=self.container.notifications.telegram_link_token_repository(),
            preference_repository=self.container.notifications.preference_repository(),
            bot_client=self.mock_client,
        )
        self.webhook_service = TelegramWebhookService(
            connection_repository=self.container.notifications.telegram_connection_repository(),
            callback_event_repository=self.container.notifications.telegram_callback_event_repository(),
            link_service=self.link_service,
            notification_service=self.container.notifications.notification_service(),
            bot_client=self.mock_client,
        )

    def test_create_link_token_stores_hash_only(self) -> None:
        raw_token, token_obj, deep_link = self.link_service.create_link_token(
            self.user,
        )
        expected_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        self.assertEqual(token_obj.token_hash, expected_hash)
        self.assertNotEqual(token_obj.token_hash, raw_token)
        self.assertEqual(
            deep_link,
            f'https://t.me/hlvm_test_bot?start={raw_token}',
        )

    def test_consume_valid_token_binds_and_enables_preference(self) -> None:
        raw_token, _obj, _link = self.link_service.create_link_token(self.user)
        connection = self.link_service.consume_link_token(
            raw_token,
            chat_id=10001,
            telegram_username='alice',
        )
        self.assertIsNotNone(connection)
        if connection is None:
            self.fail('Expected TelegramConnection to be created')
        self.assertEqual(connection.user_id, self.user.pk)
        self.assertEqual(connection.chat_id, 10001)
        self.assertEqual(connection.telegram_username, 'alice')
        self.assertTrue(connection.is_active)
        pref = NotificationPreference.objects.get(user=self.user)
        self.assertTrue(pref.telegram_enabled)

    def test_consume_token_rejects_replay(self) -> None:
        raw_token, _obj, _link = self.link_service.create_link_token(self.user)
        first = self.link_service.consume_link_token(raw_token, chat_id=10001)
        second = self.link_service.consume_link_token(raw_token, chat_id=10002)
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        conn = TelegramConnection.objects.get(user=self.user)
        self.assertEqual(conn.chat_id, 10001)

    def test_consume_token_rejects_expired(self) -> None:
        raw_token, token_obj, _link = self.link_service.create_link_token(
            self.user,
        )
        token_obj.expires_at = timezone.now() - timedelta(seconds=1)
        token_obj.save(update_fields=['expires_at'])
        result = self.link_service.consume_link_token(raw_token, chat_id=10001)
        self.assertIsNone(result)
        self.assertFalse(
            TelegramConnection.objects.filter(user=self.user).exists(),
        )

    def test_cannot_bind_same_chat_id_to_two_users(self) -> None:
        TelegramConnection.objects.create(
            user=self.other_user,
            chat_id=55555,
            telegram_username='other',
            is_active=True,
            connected_at=timezone.now(),
        )
        raw_token, _obj, _link = self.link_service.create_link_token(self.user)
        result = self.link_service.consume_link_token(
            raw_token,
            chat_id=55555,
            telegram_username='attacker',
        )
        self.assertIsNone(result)
        self.assertFalse(
            TelegramConnection.objects.filter(user=self.user).exists(),
        )
        other_conn = TelegramConnection.objects.get(user=self.other_user)
        self.assertEqual(other_conn.chat_id, 55555)
        self.assertTrue(other_conn.is_active)

    def test_webhook_returns_404_when_bot_token_empty(self) -> None:
        url = reverse('notifications:telegram_webhook')
        with override_settings(TELEGRAM_BOT_TOKEN=''):
            response = self.client.post(
                url,
                data=json.dumps({}),
                content_type='application/json',
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN='super-secret-token',
            )
        self.assertEqual(response.status_code, 404)

    def test_webhook_rejects_missing_or_invalid_secret(self) -> None:
        url = reverse('notifications:telegram_webhook')
        resp_missing = self.client.post(
            url,
            data=json.dumps({}),
            content_type='application/json',
        )
        self.assertEqual(resp_missing.status_code, 403)

        resp_wrong = self.client.post(
            url,
            data=json.dumps({}),
            content_type='application/json',
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN='wrong-secret',
        )
        self.assertEqual(resp_wrong.status_code, 403)

        with override_settings(TELEGRAM_WEBHOOK_SECRET=''):
            resp_unset = self.client.post(
                url,
                data=json.dumps({}),
                content_type='application/json',
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN='',
            )
        self.assertEqual(resp_unset.status_code, 403)

    def test_webhook_non_ascii_secret_returns_403_not_500(self) -> None:
        url = reverse('notifications:telegram_webhook')
        response = self.client.post(
            url,
            data=json.dumps({}),
            content_type='application/json',
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN='секрет-не-ascii',
        )
        self.assertEqual(response.status_code, 403)

    def test_consume_token_rolls_back_on_bind_error(self) -> None:
        raw_token, token_obj, _link = self.link_service.create_link_token(
            self.user,
        )
        with (
            patch.object(
                self.container.notifications.telegram_connection_repository(),
                'bind_chat',
                side_effect=RuntimeError('db failure'),
            ),
            self.assertRaises(RuntimeError),
        ):
            self.link_service.consume_link_token(
                raw_token,
                chat_id=444111,
                telegram_username='alice',
            )
        token_obj.refresh_from_db()
        self.assertIsNone(token_obj.used_at)
        self.assertFalse(
            TelegramConnection.objects.filter(user=self.user).exists(),
        )

    def test_consume_token_rolls_back_when_chat_bound_to_other_user(
        self,
    ) -> None:
        TelegramConnection.objects.create(
            user=self.other_user,
            chat_id=444222,
            is_active=True,
            connected_at=timezone.now(),
        )
        raw_token, token_obj, _link = self.link_service.create_link_token(
            self.user,
        )
        result = self.link_service.consume_link_token(
            raw_token,
            chat_id=444222,
        )
        self.assertIsNone(result)
        token_obj.refresh_from_db()
        self.assertIsNone(token_obj.used_at)

    def test_webhook_rejects_group_chat_and_mismatched_sender(self) -> None:
        raw_token, token_obj, _link = self.link_service.create_link_token(
            self.user,
        )
        self.webhook_service.handle_update(
            {
                'message': {
                    'chat': {'id': -100123456, 'type': 'supergroup'},
                    'from': {'id': 777001, 'username': 'bob'},
                    'text': f'/start {raw_token}',
                },
            },
        )
        self.webhook_service.handle_update(
            {
                'message': {
                    'chat': {'id': 777001, 'type': 'private'},
                    'from': {'id': 999999, 'username': 'spoof'},
                    'text': f'/start {raw_token}',
                },
            },
        )
        token_obj.refresh_from_db()
        self.assertIsNone(token_obj.used_at)
        self.assertFalse(
            TelegramConnection.objects.filter(user=self.user).exists(),
        )
        self.mock_client.send_message.assert_not_called()

        TelegramConnection.objects.create(
            user=self.user,
            chat_id=777001,
            is_active=True,
            connected_at=timezone.now(),
        )
        notif = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='tg:group:1',
            title='Private',
            message='Secret',
            masked_message='Private.',
        )
        self.webhook_service.handle_update(
            {
                'callback_query': {
                    'id': 'cb-group',
                    'from': {'id': 777001},
                    'data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_READ}{notif.pk}'
                    ),
                    'message': {
                        'message_id': 50,
                        'chat': {'id': -100123456, 'type': 'supergroup'},
                    },
                },
            },
        )
        notif.refresh_from_db()
        self.assertEqual(notif.status, Notification.Status.ACTIVE)
        self.mock_client.edit_message_reply_markup.assert_not_called()

    def test_webhook_start_and_stop_commands(self) -> None:
        raw_token, _obj, _link = self.link_service.create_link_token(self.user)
        url = reverse('notifications:telegram_webhook')
        with patch.object(
            TelegramBotClient,
            'send_message',
            return_value={'message_id': 1},
        ):
            start_resp = self.client.post(
                url,
                data=json.dumps(
                    {
                        'message': {
                            'chat': {
                                'id': 777001,
                                'type': 'private',
                                'username': 'bob',
                            },
                            'from': {'id': 777001, 'username': 'bob'},
                            'text': f'/start {raw_token}',
                        },
                    },
                ),
                content_type='application/json',
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN='super-secret-token',
            )
        self.assertEqual(start_resp.status_code, 200)
        conn = TelegramConnection.objects.get(user=self.user)
        self.assertEqual(conn.chat_id, 777001)
        self.assertTrue(conn.is_active)
        self.assertTrue(
            NotificationPreference.objects.get(user=self.user).telegram_enabled,
        )

        self.mock_client.reset_mock()
        self.webhook_service.handle_update(
            {
                'message': {
                    'chat': {
                        'id': 777001,
                        'type': 'private',
                        'username': 'bob',
                    },
                    'from': {'id': 777001, 'username': 'bob'},
                    'text': '/stop',
                },
            },
        )
        conn.refresh_from_db()
        self.assertFalse(conn.is_active)
        self.assertFalse(
            NotificationPreference.objects.get(user=self.user).telegram_enabled,
        )
        self.mock_client.send_message.assert_called_once()

    def test_callback_query_owner_mark_read_and_snooze(self) -> None:
        TelegramConnection.objects.create(
            user=self.user,
            chat_id=888001,
            is_active=True,
            connected_at=timezone.now(),
        )
        notif_read = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='tg:read:1',
            title='Test',
            message='Low balance 100 RUB',
            masked_message='Low balance.',
        )
        notif_snooze = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='tg:snooze:1',
            title='Test 2',
            message='Low balance 200 RUB',
            masked_message='Low balance.',
        )
        self.webhook_service.handle_update(
            {
                'callback_query': {
                    'id': 'cb-1',
                    'from': {'id': 888001},
                    'data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_READ}'
                        f'{notif_read.pk}'
                    ),
                    'message': {
                        'message_id': 11,
                        'chat': {'id': 888001, 'type': 'private'},
                    },
                },
            },
        )
        notif_read.refresh_from_db()
        self.assertEqual(notif_read.status, Notification.Status.READ)
        self.mock_client.answer_callback_query.assert_called_with(
            'cb-1',
            text=self.mock_client.answer_callback_query.call_args.kwargs[
                'text'
            ],
        )
        self.mock_client.edit_message_reply_markup.assert_called_once_with(
            888001,
            11,
            reply_markup=None,
        )

        self.mock_client.reset_mock()
        self.webhook_service.handle_update(
            {
                'callback_query': {
                    'id': 'cb-2',
                    'from': {'id': 888001},
                    'data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_SNOOZE}'
                        f'{notif_snooze.pk}'
                    ),
                    'message': {
                        'message_id': 12,
                        'chat': {'id': 888001, 'type': 'private'},
                    },
                },
            },
        )
        notif_snooze.refresh_from_db()
        self.assertEqual(notif_snooze.status, Notification.Status.SNOOZED)
        self.assertIsNotNone(notif_snooze.snoozed_until)
        first_snoozed_until = notif_snooze.snoozed_until

        notif_snooze.status = Notification.Status.READ
        notif_snooze.save(update_fields=['status'])
        self.webhook_service.handle_update(
            {
                'callback_query': {
                    'id': 'cb-2',
                    'from': {'id': 888001},
                    'data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_SNOOZE}'
                        f'{notif_snooze.pk}'
                    ),
                    'message': {
                        'message_id': 12,
                        'chat': {'id': 888001, 'type': 'private'},
                    },
                },
            },
        )
        notif_snooze.refresh_from_db()
        self.assertEqual(notif_snooze.status, Notification.Status.READ)
        self.assertEqual(notif_snooze.snoozed_until, first_snoozed_until)

    def test_callback_query_foreign_chat_and_invalid_id_blocked(self) -> None:
        TelegramConnection.objects.create(
            user=self.other_user,
            chat_id=999001,
            is_active=True,
            connected_at=timezone.now(),
        )
        notif = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.LOAN_PAYMENT,
            severity=Notification.Severity.DANGER,
            dedup_key='tg:foreign:1',
            title='Private',
            message='Secret 5000 RUB',
            masked_message='Payment due.',
        )
        self.webhook_service.handle_update(
            {
                'callback_query': {
                    'id': 'cb-foreign',
                    'from': {'id': 999001},
                    'data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_READ}{notif.pk}'
                    ),
                    'message': {
                        'message_id': 20,
                        'chat': {'id': 999001, 'type': 'private'},
                    },
                },
            },
        )
        notif.refresh_from_db()
        self.assertEqual(notif.status, Notification.Status.ACTIVE)
        self.mock_client.answer_callback_query.assert_called_once()
        self.mock_client.edit_message_reply_markup.assert_not_called()

        self.mock_client.reset_mock()
        self.webhook_service.handle_update(
            {
                'callback_query': {
                    'id': 'x' * 129,
                    'from': {'id': 999001},
                    'data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_READ}{notif.pk}'
                    ),
                    'message': {
                        'message_id': 22,
                        'chat': {'id': 999001, 'type': 'private'},
                    },
                },
            },
        )
        self.webhook_service.handle_update(
            {
                'callback_query': {
                    'id': 12345,
                    'from': {'id': 999001},
                    'data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_READ}{notif.pk}'
                    ),
                    'message': {
                        'message_id': 23,
                        'chat': {'id': 999001, 'type': 'private'},
                    },
                },
            },
        )
        self.mock_client.answer_callback_query.assert_not_called()
        self.mock_client.edit_message_reply_markup.assert_not_called()

        self.mock_client.reset_mock()
        self.webhook_service.handle_update(
            {
                'callback_query': {
                    'id': 'cb-bad',
                    'from': {'id': 999001},
                    'data': f'{constants.TELEGRAM_CALLBACK_PREFIX_READ}²',
                    'message': {
                        'message_id': 21,
                        'chat': {'id': 999001, 'type': 'private'},
                    },
                },
            },
        )
        self.mock_client.answer_callback_query.assert_called_once()
        self.mock_client.edit_message_reply_markup.assert_not_called()

    def test_send_test_notification_deactivates_on_403(self) -> None:
        TelegramConnection.objects.create(
            user=self.user,
            chat_id=123123,
            is_active=True,
            connected_at=timezone.now(),
        )
        self.mock_client.send_message.side_effect = TelegramBotAPIError(
            'blocked',
            status_code=403,
            is_permanent_blocked=True,
        )
        result = self.link_service.send_test_notification(self.user)
        self.assertEqual(result.status, NotificationDeliveryLog.Status.FAILED)
        conn = TelegramConnection.objects.get(user=self.user)
        self.assertFalse(conn.is_active)


@override_settings(
    TELEGRAM_BOT_TOKEN='123456:TEST-TOKEN',
    BASE_URL='https://money.example.com/',
)
class TelegramNotificationChannelTest(TestCase):
    def setUp(self) -> None:
        self.user = UserFactory.create()
        self.pref = NotificationPreference.objects.create(
            user=self.user,
            telegram_enabled=True,
            hide_amounts_external=False,
        )
        self.conn = TelegramConnection.objects.create(
            user=self.user,
            chat_id=500001,
            telegram_username='user1',
            is_active=True,
            connected_at=timezone.now(),
        )
        self.container = ApplicationContainer()
        self.mock_client = MagicMock()
        self.channel = TelegramNotificationChannel(
            connection_repository=self.container.notifications.telegram_connection_repository(),
            bot_client=self.mock_client,
        )
        self.notification = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.BUDGET_LIMIT,
            severity=Notification.Severity.DANGER,
            dedup_key='tg:chan:1',
            title='<Budget> Alert',
            message='Spent 1500.00 RUB of 1000.00 RUB',
            masked_message='Budget limit exceeded.',
            action_url='/budget/',
            payload={'is_critical': True},
        )

    def test_send_instant_escapes_html_and_adds_https_button(self) -> None:
        result = self.channel.send_instant(
            self.user,
            self.pref,
            self.notification,
            text=self.notification.message,
            action_url='/budget/',
            hide_amounts=False,
        )
        self.assertEqual(result.status, NotificationDeliveryLog.Status.SENT)
        args = self.mock_client.send_message.call_args
        sent_text = args.args[1]
        markup = args.kwargs['reply_markup']
        self.assertIn('&lt;Budget&gt; Alert', sent_text)
        self.assertNotIn('<Budget>', sent_text)
        rows = markup['inline_keyboard']
        self.assertEqual(
            rows[0][0]['callback_data'],
            f'{constants.TELEGRAM_CALLBACK_PREFIX_READ}{self.notification.pk}',
        )
        self.assertEqual(
            rows[0][1]['callback_data'],
            f'{constants.TELEGRAM_CALLBACK_PREFIX_SNOOZE}{self.notification.pk}',
        )
        self.assertEqual(rows[1][0]['url'], 'https://money.example.com/budget/')

    @override_settings(BASE_URL='http://localhost:8000/')
    def test_send_instant_omits_url_button_for_non_https_base_url(self) -> None:
        self.channel.send_instant(
            self.user,
            self.pref,
            self.notification,
            text='Budget limit exceeded.',
            action_url='/budget/',
            hide_amounts=True,
        )
        markup = self.mock_client.send_message.call_args.kwargs['reply_markup']
        self.assertEqual(len(markup['inline_keyboard']), 1)

    def test_send_instant_hides_amounts(self) -> None:
        self.channel.send_instant(
            self.user,
            self.pref,
            self.notification,
            text=self.notification.masked_message,
            action_url='/budget/',
            hide_amounts=True,
        )
        sent_text = self.mock_client.send_message.call_args.args[1]
        self.assertIn('Budget limit exceeded.', sent_text)
        self.assertNotIn('1500.00', sent_text)

    def test_send_instant_403_deactivates_connection(self) -> None:
        self.mock_client.send_message.side_effect = TelegramBotAPIError(
            'Forbidden: bot was blocked',
            status_code=403,
            is_permanent_blocked=True,
        )
        result = self.channel.send_instant(
            self.user,
            self.pref,
            self.notification,
            text='Alert',
            action_url='/notifications/',
            hide_amounts=True,
        )
        self.assertEqual(result.status, NotificationDeliveryLog.Status.FAILED)
        self.assertFalse(result.error_message.startswith('retryable:'))
        self.conn.refresh_from_db()
        self.assertFalse(self.conn.is_active)

    def test_send_instant_429_returns_retryable_with_retry_after(self) -> None:
        self.mock_client.send_message.side_effect = TelegramBotAPIError(
            'Too Many Requests',
            status_code=429,
            retry_after=12,
            retryable=True,
        )
        result = self.channel.send_instant(
            self.user,
            self.pref,
            self.notification,
            text='Alert',
            action_url='/notifications/',
            hide_amounts=True,
        )
        self.assertEqual(result.status, NotificationDeliveryLog.Status.FAILED)
        self.assertTrue(result.error_message.startswith('retryable:'))
        self.assertIn('12', result.error_message)
        self.assertEqual(result.retry_after, 12)
        self.conn.refresh_from_db()
        self.assertTrue(self.conn.is_active)

    def test_retry_after_blocks_early_reclaim_in_delivery_log(self) -> None:
        repo = self.container.notifications.delivery_log_repository()
        now = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
        log = repo.claim_instant(
            self.user,
            self.notification,
            NotificationDeliveryLog.Channel.TELEGRAM,
            now=now,
        )
        if log is None:
            self.fail('Expected initial claim to succeed')
        repo.mark_finished(
            log.pk,
            status=NotificationDeliveryLog.Status.FAILED,
            error_message='retryable: retry_after=30 Too Many Requests',
            next_retry_at=now + timedelta(seconds=30),
        )
        too_early = repo.claim_instant(
            self.user,
            self.notification,
            NotificationDeliveryLog.Channel.TELEGRAM,
            now=now + timedelta(seconds=29),
        )
        self.assertIsNone(too_early)
        due = repo.claim_instant(
            self.user,
            self.notification,
            NotificationDeliveryLog.Channel.TELEGRAM,
            now=now + timedelta(seconds=30),
        )
        self.assertIsNotNone(due)

    def test_daily_digest_retries_only_due_channel_and_previous_period(
        self,
    ) -> None:
        repo = self.container.notifications.delivery_log_repository()
        self.user.email = 'retry@example.com'
        self.user.save(update_fields=['email'])
        self.pref.daily_digest_enabled = True
        self.pref.daily_digest_hour = 23
        self.pref.email_enabled = True
        self.pref.quiet_hours_enabled = False
        self.pref.save(
            update_fields=[
                'daily_digest_enabled',
                'daily_digest_hour',
                'email_enabled',
                'quiet_hours_enabled',
            ],
        )
        now = datetime(2026, 12, 19, 0, 5, tzinfo=UTC)
        retry_log = NotificationDeliveryLog.objects.create(
            user=self.user,
            notification=None,
            channel=NotificationDeliveryLog.Channel.TELEGRAM,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.DAILY_DIGEST,
            period_key='2026-12-18',
            status=NotificationDeliveryLog.Status.FAILED,
            error_message='retryable: retry_after=120 Too Many Requests',
            next_retry_at=now - timedelta(seconds=1),
        )
        self.assertEqual(
            repo.due_period_retries(
                self.user,
                NotificationDeliveryLog.DeliveryKind.DAILY_DIGEST,
                now=now,
            ),
            [
                (
                    NotificationDeliveryLog.Channel.TELEGRAM,
                    '2026-12-18',
                    retry_log.created_at,
                ),
            ],
        )
        dispatcher = (
            self.container.notifications.notification_dispatch_service()
        )
        with (
            override_settings(
                EMAIL_HOST='smtp.example.com',
                BASE_URL='https://money.example.com/',
            ),
            patch(
                'hasta_la_vista_money.notifications.services.channels.email_channel.EmailNotificationChannel.send_daily_digest',
            ) as mock_email_digest,
            patch.object(
                TelegramBotClient,
                'send_message',
                return_value={'message_id': 99},
            ) as mock_tg_send,
        ):
            stats = dispatcher.dispatch_for_user(self.user, now=now)
        self.assertEqual(stats['digest_sent'], 1)
        sent_text = mock_tg_send.call_args.args[1]
        self.assertIn('18.12.2026', sent_text)
        self.assertNotIn('19.12.2026', sent_text)
        mock_email_digest.assert_not_called()
        self.assertFalse(
            NotificationDeliveryLog.objects.filter(
                user=self.user,
                channel=NotificationDeliveryLog.Channel.EMAIL,
                delivery_kind=NotificationDeliveryLog.DeliveryKind.DAILY_DIGEST,
            ).exists(),
        )

    def test_weekly_summary_retry_uses_first_attempt_cutoff(self) -> None:
        account = Account.objects.create(
            user=self.user,
            name_account='Card',
            balance=Decimal('10000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        category = Category.objects.create(
            user=self.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        friday_attempt = datetime(2026, 12, 18, 19, 0, tzinfo=UTC)
        saturday_retry = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=category,
            amount=Decimal('100.00'),
            date=datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=category,
            amount=Decimal('777.00'),
            date=datetime(2026, 12, 19, 9, 0, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )
        self.pref.daily_digest_enabled = False
        self.pref.weekly_summary_enabled = True
        self.pref.weekly_summary_weekday = 4
        self.pref.weekly_summary_hour = 19
        self.pref.quiet_hours_enabled = False
        self.pref.hide_amounts_external = False
        self.pref.save(
            update_fields=[
                'daily_digest_enabled',
                'weekly_summary_enabled',
                'weekly_summary_weekday',
                'weekly_summary_hour',
                'quiet_hours_enabled',
                'hide_amounts_external',
            ],
        )
        log = NotificationDeliveryLog.objects.create(
            user=self.user,
            notification=None,
            channel=NotificationDeliveryLog.Channel.TELEGRAM,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.WEEKLY_SUMMARY,
            period_key='2026-W51',
            status=NotificationDeliveryLog.Status.FAILED,
            error_message='retryable: retry_after=120 Too Many Requests',
            next_retry_at=saturday_retry - timedelta(seconds=1),
        )
        NotificationDeliveryLog.objects.filter(pk=log.pk).update(
            created_at=friday_attempt,
        )
        dispatcher = (
            self.container.notifications.notification_dispatch_service()
        )
        with patch.object(
            TelegramBotClient,
            'send_message',
            return_value={'message_id': 101},
        ) as mock_tg_send:
            stats = dispatcher.dispatch_for_user(
                self.user,
                now=saturday_retry,
            )
        self.assertEqual(stats['weekly_sent'], 1)
        sent_text = mock_tg_send.call_args.args[1]
        self.assertIn('100.00 RUB', sent_text)
        self.assertNotIn('777.00', sent_text)

        same_hour_retry = datetime(2026, 12, 18, 19, 15, tzinfo=UTC)
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=category,
            amount=Decimal('333.00'),
            date=datetime(2026, 12, 18, 19, 10, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )
        NotificationDeliveryLog.objects.filter(pk=log.pk).update(
            status=NotificationDeliveryLog.Status.FAILED,
            error_message='retryable: retry_after=120 Too Many Requests',
            next_retry_at=same_hour_retry - timedelta(seconds=1),
            created_at=friday_attempt,
        )
        with patch.object(
            TelegramBotClient,
            'send_message',
            return_value={'message_id': 102},
        ) as mock_same_hour_send:
            stats_same_hour = dispatcher.dispatch_for_user(
                self.user,
                now=same_hour_retry,
            )
        self.assertEqual(stats_same_hour['weekly_sent'], 1)
        same_hour_text = mock_same_hour_send.call_args.args[1]
        self.assertIn('100.00 RUB', same_hour_text)
        self.assertNotIn('333.00', same_hour_text)

    def test_long_daily_digest_truncates_with_balanced_html_tags(self) -> None:
        items = tuple(
            DigestItem(
                notification_id=idx,
                kind=self.notification.kind,
                severity=self.notification.severity,
                title=f'Item {idx}',
                text='A' * 120,
                action_url='/budget/',
                action_label='Open',
            )
            for idx in range(60)
        )
        digest = DailyDigestPayload(
            period_key='2026-12-19',
            digest_date=date(2026, 12, 19),
            hide_amounts=True,
            total_count=len(items),
            groups=(
                DigestGroup(
                    severity=Notification.Severity.WARNING,
                    label='Предупреждение',
                    items=items,
                ),
            ),
        )
        result = self.channel.send_daily_digest(self.user, self.pref, digest)
        self.assertEqual(result.status, NotificationDeliveryLog.Status.SENT)
        sent_text = self.mock_client.send_message.call_args.args[1]
        self.assertLessEqual(
            len(sent_text),
            constants.TELEGRAM_MAX_MESSAGE_LENGTH,
        )
        self.assertEqual(sent_text.count('<b>'), sent_text.count('</b>'))
        self.assertTrue(sent_text.endswith('…'))

    def test_send_daily_digest_and_weekly_summary_respect_hide_amounts(
        self,
    ) -> None:
        digest = DailyDigestPayload(
            period_key='2026-12-19',
            digest_date=date(2026, 12, 19),
            hide_amounts=True,
            total_count=1,
            groups=(
                DigestGroup(
                    severity=Notification.Severity.WARNING,
                    label='Предупреждение',
                    items=(
                        DigestItem(
                            notification_id=self.notification.pk,
                            kind=self.notification.kind,
                            severity=self.notification.severity,
                            title='Budget <X>',
                            text='Budget limit exceeded.',
                            action_url='/budget/',
                            action_label='Open',
                        ),
                    ),
                ),
            ),
        )
        digest_res = self.channel.send_daily_digest(
            self.user,
            self.pref,
            digest,
        )
        self.assertEqual(digest_res.status, NotificationDeliveryLog.Status.SENT)
        digest_text = self.mock_client.send_message.call_args.args[1]
        self.assertIn('Budget &lt;X&gt;', digest_text)
        self.assertNotIn('1500', digest_text)

        self.mock_client.reset_mock()
        summary = WeeklySummaryPayload(
            period_key='2026-W51',
            week_start=date(2026, 12, 13),
            week_end=date(2026, 12, 19),
            hide_amounts=True,
            currency_totals=(
                WeeklyCurrencyTotal(
                    currency='RUB',
                    expense_total=Decimal('9999.00'),
                    income_total=Decimal('50000.00'),
                ),
            ),
            budget_status=WeeklyBudgetStatus(
                near_limit_count=1,
                exceeded_count=0,
                total_checked=3,
            ),
            upcoming_obligations=(
                UpcomingObligation(
                    kind=Notification.Kind.LOAN_PAYMENT,
                    label='Loan 1',
                    due_date=date(2026, 12, 22),
                    amount=Decimal('12345.00'),
                    currency='RUB',
                    action_url='/loan/',
                ),
            ),
        )
        sum_res = self.channel.send_weekly_summary(
            self.user,
            self.pref,
            summary,
        )
        self.assertEqual(sum_res.status, NotificationDeliveryLog.Status.SENT)
        sum_text = self.mock_client.send_message.call_args.args[1]
        self.assertNotIn('9999', sum_text)
        self.assertNotIn('50000', sum_text)
        self.assertNotIn('12345', sum_text)


class TelegramProfileAndCommandTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.profile_url = reverse('users:profile', kwargs={'pk': self.user.pk})

    @override_settings(TELEGRAM_BOT_TOKEN='')
    def test_profile_shows_not_configured_hint(self) -> None:
        response = self.client.get(self.profile_url, {'tab': 'notifications'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Telegram-бот не настроен на сервере')

    @override_settings(TELEGRAM_BOT_TOKEN='123456:TEST')
    def test_profile_shows_disconnect_for_inactive_connection(self) -> None:
        TelegramConnection.objects.create(
            user=self.user,
            chat_id=444666,
            telegram_username='paused_user',
            is_active=False,
            connected_at=datetime(2026, 12, 19, 10, 0, tzinfo=UTC),
        )
        response = self.client.get(self.profile_url, {'tab': 'notifications'})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Отвязать Telegram')
        self.assertContains(response, 'Подключить Telegram')

    @override_settings(
        TELEGRAM_BOT_TOKEN='123456:TEST',
        TELEGRAM_BOT_USERNAME='hlvm_test_bot',
    )
    def test_profile_generate_link_and_disconnect_and_test(self) -> None:
        resp_link = self.client.post(
            reverse('notifications:telegram_link'),
        )
        self.assertEqual(resp_link.status_code, 302)
        resp_link_page = self.client.get(resp_link['Location'])
        self.assertEqual(resp_link_page.status_code, 200)
        self.assertContains(
            resp_link_page,
            'https://t.me/hlvm_test_bot?start=',
        )
        resp_link_reload = self.client.get(
            self.profile_url,
            {'tab': 'notifications'},
        )
        self.assertEqual(resp_link_reload.status_code, 200)
        self.assertNotContains(
            resp_link_reload,
            'https://t.me/hlvm_test_bot?start=',
        )
        self.assertTrue(
            TelegramLinkToken.objects.filter(user=self.user).exists(),
        )

        TelegramConnection.objects.create(
            user=self.user,
            chat_id=444555,
            telegram_username='my_tg',
            is_active=True,
            connected_at=datetime(2026, 12, 19, 10, 0, tzinfo=UTC),
        )
        resp_connected = self.client.get(
            self.profile_url,
            {'tab': 'notifications'},
        )
        self.assertContains(resp_connected, '@my_tg')
        self.assertContains(resp_connected, 'Отправить тестовое уведомление')
        self.assertContains(resp_connected, 'Отвязать Telegram')

        with patch.object(
            TelegramBotClient,
            'send_message',
            return_value={'message_id': 2},
        ) as mock_send:
            resp_test = self.client.post(reverse('notifications:telegram_test'))
        self.assertEqual(resp_test.status_code, 302)
        mock_send.assert_called_once()

        resp_disc = self.client.post(
            reverse('notifications:telegram_disconnect'),
        )
        self.assertEqual(resp_disc.status_code, 302)
        self.assertFalse(
            TelegramConnection.objects.filter(user=self.user).exists(),
        )

    @override_settings(
        TELEGRAM_BOT_TOKEN='123456:TEST',
        TELEGRAM_WEBHOOK_SECRET='secret-123',
        BASE_URL='https://money.example.com/',
    )
    def test_setup_telegram_webhook_command(self) -> None:
        out = StringIO()
        with (
            patch.object(
                TelegramBotClient,
                'set_webhook',
                return_value=True,
            ) as mock_set_webhook,
            patch.object(
                TelegramBotClient,
                'set_my_commands',
                return_value=True,
            ) as mock_set_my_commands,
        ):
            call_command('setup_telegram_webhook', stdout=out)
        expected_url = (
            'https://money.example.com/notifications/telegram/webhook/'
        )
        mock_set_webhook.assert_called_once_with(
            expected_url,
            secret_token='secret-123',
        )
        mock_set_my_commands.assert_called_once_with(
            constants.TELEGRAM_BOT_COMMANDS,
        )

    @override_settings(
        TELEGRAM_BOT_TOKEN='',
        TELEGRAM_WEBHOOK_SECRET='',
        BASE_URL='http://localhost:8000/',
    )
    def test_setup_telegram_webhook_rejects_missing_config(self) -> None:
        with self.assertRaises(CommandError):
            call_command('setup_telegram_webhook')

    @override_settings(
        TELEGRAM_PROXY_URL='http://secret-user:secret-pass@proxy:99999',
    )
    def test_proxy_url_rejects_invalid_port_without_leaking_url(self) -> None:
        with self.assertRaises(TelegramBotAPIError) as ctx:
            _proxy_url()
        self.assertEqual(str(ctx.exception), 'Invalid Telegram proxy URL')
        self.assertNotIn('secret-pass', str(ctx.exception))

    @override_settings(TELEGRAM_PROXY_URL='http://:8080')
    def test_proxy_url_rejects_missing_hostname(self) -> None:
        with self.assertRaises(TelegramBotAPIError) as ctx:
            _proxy_url()
        self.assertEqual(str(ctx.exception), 'Invalid Telegram proxy URL')

    def test_webhook_safe_send_deactivates_personal_connection_on_403(
        self,
    ) -> None:
        conn = TelegramConnection.objects.create(
            user=self.user,
            chat_id=987654321,
            telegram_username='blockeduser',
            is_active=True,
            connected_at=timezone.now(),
        )
        bot = MagicMock()
        bot.send_message.side_effect = TelegramBotAPIError(
            'Forbidden',
            status_code=403,
            is_permanent_blocked=True,
        )
        container = ApplicationContainer()
        service = container.notifications.telegram_webhook_service(
            bot_client=bot,
        )
        service._safe_send(conn.chat_id, 'hi')
        conn.refresh_from_db()
        self.assertFalse(conn.is_active)

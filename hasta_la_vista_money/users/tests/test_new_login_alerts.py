"""End-to-end tests for new-device login notifications."""

from __future__ import annotations

import importlib
import threading
import time
from datetime import timedelta
from typing import Any, ClassVar, Final
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db import connection, transaction
from django.test import (
    Client,
    TestCase,
    TransactionTestCase,
    override_settings,
)
from django.urls import reverse
from django.utils import timezone, translation
from rest_framework.test import APIClient
from structlog.testing import capture_logs

from config.containers import ApplicationContainer
from hasta_la_vista_money.notifications import tasks as notification_tasks
from hasta_la_vista_money.notifications.models import (
    FamilyTelegramChat,
    Notification,
    NotificationPreference,
    TelegramConnection,
)
from hasta_la_vista_money.notifications.services.channels.telegram_new_login_channel import (  # noqa: E501
    TelegramNewLoginChannel,
)
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
    TelegramBotClient,
)
from hasta_la_vista_money.users.models import (
    FamilyGroupMembership,
    User,
    UserSession,
)

PASSWORD: Final = 'strong-login-alert-pass-123'
CHROME_MAC_UA: Final = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)
FIREFOX_LINUX_UA: Final = (
    'Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0'
)
PERSONAL_CHAT_ID: Final = 123456789
FAMILY_CHAT_ID: Final = -1001234567890
FIRST_LOGIN_MIGRATION_MODULE: Final = (
    'hasta_la_vista_money.users.migrations.0044_user_first_login_at'
)


def _execute_new_login_task(**options: Any) -> None:
    task_kwargs: dict[str, Any] = options.get('kwargs') or {}
    notification_tasks.send_new_login_telegram_alert_task.run(
        **task_kwargs,
    )


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.error: Exception | None = None

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str | None = 'HTML',
    ) -> dict[str, Any]:
        if self.error is not None:
            raise self.error
        self.sent.append(
            {
                'chat_id': chat_id,
                'text': text,
                'reply_markup': reply_markup,
                'parse_mode': parse_mode,
                'in_atomic': connection.in_atomic_block,
                'savepoint_depth': len(connection.savepoint_ids),
            },
        )
        return {'message_id': len(self.sent)}


@override_settings(
    TELEGRAM_BOT_TOKEN='test-bot-token',
    TELEGRAM_BOT_USERNAME='hlvm_test_bot',
    BASE_URL='https://money.example.com/',
    TRUSTED_PROXY_COUNT=0,
)
class NewLoginAlertsBaseTestCase(TestCase):
    user: ClassVar[User]
    connection: ClassVar[TelegramConnection]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='owner',
            password=PASSWORD,
            first_name='Александр',
            email='owner@example.com',
        )
        cls.connection = TelegramConnection.objects.create(
            user=cls.user,
            chat_id=PERSONAL_CHAT_ID,
            telegram_username='owner',
            is_active=True,
            connected_at=timezone.now(),
        )

    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.bot = _FakeBot()
        self.patcher = patch.object(
            TelegramBotClient,
            'send_message',
            self.bot.send_message,
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.task_apply_async_patcher = patch.object(
            notification_tasks.send_new_login_telegram_alert_task,
            'apply_async',
            side_effect=_execute_new_login_task,
        )
        self.task_apply_async_patcher.start()
        self.addCleanup(self.task_apply_async_patcher.stop)

    def _seed_session(
        self,
        *,
        user: User | None = None,
        browser: str = 'Chrome',
        os_name: str = 'macOS',
        device_label: str = 'Chrome · macOS',
        ip_address: str = '198.51.100.5',
        ip_subnet: str = '198.51.100.0/24',
        created_at: Any = None,
        last_seen_at: Any = None,
    ) -> UserSession:
        now = timezone.now()
        created = created_at or now
        seen = last_seen_at or created
        return UserSession.objects.create(
            user=user or self.user,
            channel=UserSession.Channel.WEB,
            session_key='',
            browser=browser,
            os=os_name,
            device_label=device_label,
            ip_address=ip_address,
            ip_subnet=ip_subnet,
            created_at=created,
            last_seen_at=seen,
        )

    def _login(
        self,
        *,
        user: User | None = None,
        client: Client | None = None,
        user_agent: str = CHROME_MAC_UA,
        remote_addr: str = '198.51.100.7',
    ) -> Any:
        login_client = client or Client()
        with self.captureOnCommitCallbacks(execute=True):
            return login_client.post(
                reverse('login'),
                {
                    'username': (user or self.user).username,
                    'password': PASSWORD,
                },
                HTTP_USER_AGENT=user_agent,
                REMOTE_ADDR=remote_addr,
            )

    def _add_family_group(
        self,
        *,
        send_new_login_alerts: bool = True,
        send_family_alerts: bool = False,
        is_active: bool = True,
    ) -> tuple[Group, FamilyTelegramChat]:
        group = Group.objects.create(name='Семья')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        family_chat = FamilyTelegramChat.objects.create(
            group=group,
            chat_id=FAMILY_CHAT_ID,
            chat_title='Семейный чат',
            connected_by=self.user,
            send_family_alerts=send_family_alerts,
            send_new_login_alerts=send_new_login_alerts,
            is_active=is_active,
        )
        return group, family_chat


class NewLoginDetectionTest(NewLoginAlertsBaseTestCase):
    def test_first_login_without_history_sends_no_alert(self) -> None:
        self.assertIsNone(self.user.first_login_at)

        response = self._login()

        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.first_login_at)
        self.assertFalse(
            Notification.objects.filter(user=self.user).exists(),
        )
        self.assertEqual(self.bot.sent, [])

    def test_repeat_login_same_device_and_subnet_sends_no_alert(self) -> None:
        self.assertEqual(self._login().status_code, 302)
        repeat = self._login(remote_addr='198.51.100.99')

        self.assertEqual(repeat.status_code, 302)
        self.assertFalse(
            Notification.objects.filter(user=self.user).exists(),
        )
        self.assertEqual(self.bot.sent, [])

    def test_new_ip_subnet_creates_notification_and_telegram(self) -> None:
        self.assertEqual(self._login().status_code, 302)

        response = self._login(remote_addr='203.0.113.20')

        self.assertEqual(response.status_code, 302)
        notification = Notification.objects.get(user=self.user)
        self.assertEqual(
            notification.kind,
            Notification.Kind.NEW_LOGIN,
        )
        self.assertEqual(
            notification.severity,
            Notification.Severity.WARNING,
        )
        self.assertEqual(
            notification.action_url,
            reverse('users:sessions'),
        )
        self.assertIn('Chrome · macOS', notification.message)
        self.assertIn('203.0.113.20', notification.message)

        self.assertEqual(len(self.bot.sent), 1)
        sent = self.bot.sent[0]
        self.assertEqual(sent['chat_id'], PERSONAL_CHAT_ID)
        self.assertIn('Chrome · macOS', sent['text'])
        self.assertIn('Веб', sent['text'])
        self.assertIn('203.0.113.20', sent['text'])
        self.assertIn(
            'https://money.example.com/users/profile/sessions/',
            sent['text'],
        )
        self.assertIsNotNone(sent['reply_markup'])
        button = sent['reply_markup']['inline_keyboard'][0][0]
        self.assertEqual(button['text'], 'Завершить эту сессию')
        self.assertTrue(button['callback_data'].startswith('session_revoke:'))
        self.assertLessEqual(len(button['callback_data'].encode('utf-8')), 64)
        self.assertIsNone(sent['parse_mode'])
        self.assertEqual(
            sent['savepoint_depth'],
            len(connection.savepoint_ids),
        )

    def test_new_browser_same_subnet_creates_alert(self) -> None:
        self.assertEqual(self._login().status_code, 302)

        response = self._login(
            user_agent=FIREFOX_LINUX_UA,
            remote_addr='198.51.100.200',
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).exists(),
        )
        self.assertEqual(len(self.bot.sent), 1)

    def test_ipv6_same_48_prefix_is_not_new_but_other_prefix_is(self) -> None:
        self.assertEqual(
            self._login(remote_addr='2001:db8:abcd:12::1').status_code,
            302,
        )
        self.assertEqual(
            self._login(remote_addr='2001:db8:abcd:12::99').status_code,
            302,
        )
        self.assertFalse(
            Notification.objects.filter(user=self.user).exists(),
        )

        response = self._login(remote_addr='2001:db8:abce::1')

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).exists(),
        )
        self.assertEqual(len(self.bot.sent), 1)

    def test_matching_session_older_than_30_days_is_new(self) -> None:
        old = timezone.now() - timedelta(days=31)
        self._seed_session(created_at=old, last_seen_at=old)

        response = self._login()

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).exists(),
        )

    def test_migration_backfills_first_login_at_from_last_login(self) -> None:
        last_login = timezone.now() - timedelta(days=20)
        user_without_login = User.objects.create_user(
            username='never-logged-in',
            password=PASSWORD,
        )
        User.objects.filter(pk=self.user.pk).update(
            last_login=last_login,
            first_login_at=None,
        )
        User.objects.filter(pk=user_without_login.pk).update(
            last_login=None,
            first_login_at=None,
        )

        migration = importlib.import_module(FIRST_LOGIN_MIGRATION_MODULE)
        migration.backfill_first_login_at(apps, None)

        self.user.refresh_from_db()
        user_without_login.refresh_from_db()
        self.assertEqual(self.user.first_login_at, last_login)
        self.assertIsNone(user_without_login.first_login_at)

    def test_backfilled_account_without_sessions_alerts_on_login(
        self,
    ) -> None:
        last_login = timezone.now() - timedelta(days=40)
        User.objects.filter(pk=self.user.pk).update(
            last_login=last_login,
            first_login_at=None,
        )
        migration = importlib.import_module(FIRST_LOGIN_MIGRATION_MODULE)
        migration.backfill_first_login_at(apps, None)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_login_at, last_login)
        self.assertFalse(
            UserSession.objects.filter(user=self.user).exists(),
        )

        response = self._login(remote_addr='203.0.113.20')

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).exists(),
        )
        self.assertEqual(len(self.bot.sent), 1)

    def test_cleaned_history_still_alerts_old_account(self) -> None:
        old = timezone.now() - timedelta(days=40)
        self.user.first_login_at = old
        self.user.save(update_fields=['first_login_at'])
        revoked = timezone.now() - timedelta(days=35)
        seeded = self._seed_session(
            created_at=old,
            last_seen_at=old,
        )
        seeded.revoked_at = revoked
        seeded.revoked_reason = UserSession.RevokedReason.LOGOUT
        seeded.save(update_fields=['revoked_at', 'revoked_reason'])
        UserSession.objects.filter(user=self.user).delete()
        self.assertFalse(
            UserSession.objects.filter(user=self.user).exists(),
        )

        response = self._login(remote_addr='203.0.113.20')

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).exists(),
        )
        self.assertEqual(len(self.bot.sent), 1)

    def test_generic_login_session_api_channel_alerts(self) -> None:
        self._seed_session()
        service = ApplicationContainer().users.user_session_service()
        with self.captureOnCommitCallbacks(execute=True):
            session = service.register_login_session(
                user=self.user,
                channel=UserSession.Channel.API,
                user_agent='api-client',
                browser='Firefox',
                os='Linux',
                device_label='Firefox · Linux',
                ip_address='203.0.113.20',
                ip_subnet='203.0.113.0/24',
            )

        self.assertEqual(session.channel, UserSession.Channel.API)
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).exists(),
        )
        self.assertEqual(len(self.bot.sent), 1)

    def test_api_token_login_from_new_device_creates_alert(self) -> None:
        self._seed_session()
        api_client = APIClient()
        with self.captureOnCommitCallbacks(execute=True):
            response = api_client.post(
                reverse('authentication:token'),
                {
                    'username': self.user.username,
                    'password': PASSWORD,
                },
                format='json',
                HTTP_USER_AGENT=FIREFOX_LINUX_UA,
                REMOTE_ADDR='203.0.113.20',
            )

        self.assertEqual(response.status_code, 200)
        notification = Notification.objects.get(
            user=self.user,
            kind=Notification.Kind.NEW_LOGIN,
        )
        self.assertIn('Firefox · Linux', notification.message)
        self.assertIn('203.0.113.20', notification.message)
        self.assertEqual(len(self.bot.sent), 1)
        self.assertEqual(self.bot.sent[0]['chat_id'], PERSONAL_CHAT_ID)
        self.assertIn('API', self.bot.sent[0]['text'])

    def test_lazy_registration_does_not_create_new_login_alert(self) -> None:
        client = Client()
        client.force_login(self.user)
        UserSession.objects.filter(user=self.user).delete()
        self._seed_session(
            browser='Chrome',
            os_name='macOS',
            ip_subnet='198.51.100.0/24',
        )
        Notification.objects.all().delete()
        self.bot.sent.clear()

        response = client.get(
            reverse('users:sessions'),
            HTTP_USER_AGENT=FIREFOX_LINUX_UA,
            REMOTE_ADDR='203.0.113.9',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            UserSession.objects.filter(
                user=self.user,
                browser='Firefox',
            ).exists(),
        )
        self.assertFalse(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).exists(),
        )
        self.assertEqual(self.bot.sent, [])


class NewLoginDeliveryTest(NewLoginAlertsBaseTestCase):
    def _trigger_different_device_login(
        self,
        *,
        remote_addr: str = '203.0.113.20',
    ) -> Any:
        self._seed_session(
            browser='Chrome',
            os_name='macOS',
            device_label='Chrome · macOS',
            ip_address='198.51.100.5',
            ip_subnet='198.51.100.0/24',
        )
        return self._login(
            user_agent=FIREFOX_LINUX_UA,
            remote_addr=remote_addr,
        )

    def test_quiet_hours_and_disabled_digest_do_not_block_delivery(
        self,
    ) -> None:
        current_hour = timezone.localtime().hour
        NotificationPreference.objects.create(
            user=self.user,
            quiet_hours_enabled=True,
            quiet_hours_start=(current_hour + 23) % 24,
            quiet_hours_end=(current_hour + 2) % 24,
            daily_digest_enabled=False,
            telegram_enabled=False,
        )

        response = self._trigger_different_device_login()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.bot.sent), 1)
        self.assertEqual(self.bot.sent[0]['chat_id'], PERSONAL_CHAT_ID)

    def test_permanent_telegram_error_deactivates_connection(self) -> None:
        self.bot.error = TelegramBotAPIError(
            'Forbidden: bot was blocked by the user',
            status_code=403,
            is_permanent_blocked=True,
        )

        with capture_logs() as cap_logs:
            response = self._trigger_different_device_login()

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            UserSession.objects.filter(
                user=self.user,
                browser='Firefox',
            ).exists(),
        )
        self.connection.refresh_from_db()
        self.assertFalse(self.connection.is_active)
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).exists(),
        )
        self.assertTrue(
            any(
                entry.get('event') == 'new_login_telegram_delivery_failed'
                for entry in cap_logs
            ),
        )

    def test_transient_telegram_error_keeps_connection_and_login(self) -> None:
        self.bot.error = TelegramBotAPIError(
            'Internal Server Error',
            status_code=500,
            retryable=True,
        )

        response = self._trigger_different_device_login()

        self.assertEqual(response.status_code, 302)
        self.connection.refresh_from_db()
        self.assertTrue(self.connection.is_active)
        self.assertTrue(
            UserSession.objects.filter(
                user=self.user,
                browser='Firefox',
            ).exists(),
        )

    def test_unexpected_telegram_error_does_not_break_login(self) -> None:
        self.bot.error = RuntimeError('network reset')

        with capture_logs():
            response = self._trigger_different_device_login()

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            UserSession.objects.filter(
                user=self.user,
                browser='Firefox',
            ).exists(),
        )

    def test_family_chat_receives_alert_with_member_name_when_enabled(
        self,
    ) -> None:
        self._add_family_group(
            send_new_login_alerts=True,
            send_family_alerts=False,
        )

        response = self._trigger_different_device_login()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.bot.sent), 2)
        by_chat = {item['chat_id']: item for item in self.bot.sent}
        self.assertIn(PERSONAL_CHAT_ID, by_chat)
        self.assertIn(FAMILY_CHAT_ID, by_chat)
        family_message = by_chat[FAMILY_CHAT_ID]
        self.assertIn(self.user.username, family_message['text'])
        self.assertIn('Александр', family_message['text'])
        self.assertIn('Firefox · Linux', family_message['text'])
        self.assertIn('Веб', family_message['text'])
        self.assertIn('203.0.113.20', family_message['text'])
        self.assertIn(
            'https://money.example.com/users/profile/sessions/',
            family_message['text'],
        )
        self.assertIsNone(family_message['reply_markup'])
        self.assertIsNone(family_message['parse_mode'])
        personal_message = by_chat[PERSONAL_CHAT_ID]
        self.assertNotIn('Александр', personal_message['text'])

    def test_family_chat_flag_disabled_skips_family_even_with_alerts(
        self,
    ) -> None:
        self._add_family_group(
            send_new_login_alerts=False,
            send_family_alerts=True,
        )

        response = self._trigger_different_device_login()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.bot.sent), 1)
        self.assertEqual(self.bot.sent[0]['chat_id'], PERSONAL_CHAT_ID)

    def test_inactive_family_chat_does_not_receive_alert(self) -> None:
        self._add_family_group(
            send_new_login_alerts=True,
            is_active=False,
        )

        response = self._trigger_different_device_login()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.bot.sent), 1)
        self.assertEqual(self.bot.sent[0]['chat_id'], PERSONAL_CHAT_ID)

    @override_settings(BASE_URL='javascript:alert(1)')
    def test_invalid_base_url_omits_sessions_link(self) -> None:
        response = self._trigger_different_device_login()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.bot.sent), 1)
        text = self.bot.sent[0]['text']
        self.assertIn('Firefox · Linux', text)
        self.assertIn('203.0.113.20', text)
        self.assertNotIn('/users/profile/sessions/', text)
        self.assertNotIn('javascript:', text)

    def test_no_personal_telegram_when_connection_missing(self) -> None:
        self.connection.delete()

        response = self._trigger_different_device_login()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.bot.sent, [])
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).exists(),
        )

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    def test_task_published_without_broker_connection_when_eager(self) -> None:
        self._seed_session()
        with (
            patch.object(
                notification_tasks.send_new_login_telegram_alert_task,
                'apply_async',
            ) as apply_async,
            patch('config.celery.app.connection_for_write') as connection,
        ):
            response = self._login(
                user_agent=FIREFOX_LINUX_UA,
                remote_addr='203.0.113.20',
            )

        self.assertEqual(response.status_code, 302)
        connection.assert_not_called()
        apply_async.assert_called_once()
        options = apply_async.call_args.kwargs
        self.assertFalse(options['retry'])
        self.assertNotIn('connection', options)

    @override_settings(
        CELERY_TASK_ALWAYS_EAGER=False,
        CELERY_BROKER_URL='redis://127.0.0.1:1/0',
        CELERY_RESULT_BACKEND='redis://127.0.0.1:1/0',
    )
    def test_login_survives_unreachable_broker_within_timeout(self) -> None:
        self._seed_session()
        self.task_apply_async_patcher.stop()
        try:
            start = time.monotonic()
            with capture_logs() as cap_logs:
                response = self._login(
                    user_agent=FIREFOX_LINUX_UA,
                    remote_addr='203.0.113.20',
                )
            elapsed = time.monotonic() - start
        finally:
            self.task_apply_async_patcher.start()

        self.assertEqual(response.status_code, 302)
        self.assertLess(elapsed, 1.5)
        self.assertEqual(self.bot.sent, [])
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).exists(),
        )
        self.assertTrue(
            any(
                entry.get('event') == 'new_login_telegram_task_schedule_failed'
                for entry in cap_logs
            ),
        )

    def test_new_login_task_ignores_result(self) -> None:
        self.assertTrue(
            notification_tasks.send_new_login_telegram_alert_task.ignore_result,
        )

    def test_login_defers_telegram_to_celery_task(self) -> None:
        self._seed_session()
        with patch.object(
            notification_tasks.send_new_login_telegram_alert_task,
            'apply_async',
        ) as apply_async:
            response = self._login(
                user_agent=FIREFOX_LINUX_UA,
                remote_addr='203.0.113.20',
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.bot.sent, [])
        apply_async.assert_called_once()
        options = apply_async.call_args.kwargs
        self.assertFalse(options['retry'])
        kwargs = options['kwargs']
        self.assertEqual(kwargs['user_id'], self.user.pk)
        session = UserSession.objects.get(
            user=self.user,
            browser='Firefox',
        )
        self.assertEqual(kwargs['session_sid'], str(session.sid))
        self.assertIn('language', kwargs)

    def test_task_uses_request_language_for_telegram_alert(self) -> None:
        self._seed_session()
        client = Client(HTTP_ACCEPT_LANGUAGE='en')
        with patch.object(
            notification_tasks.send_new_login_telegram_alert_task,
            'apply_async',
        ) as apply_async:
            response = self._login(
                client=client,
                user_agent=FIREFOX_LINUX_UA,
                remote_addr='203.0.113.20',
            )

        self.assertEqual(response.status_code, 302)
        options = apply_async.call_args.kwargs
        self.assertFalse(options['retry'])
        task_kwargs = options['kwargs']
        self.assertEqual(task_kwargs['language'], 'en')
        self.assertEqual(self.bot.sent, [])

        with translation.override('ru'):
            notification_tasks.send_new_login_telegram_alert_task.run(
                **task_kwargs,
            )

        self.assertEqual(len(self.bot.sent), 1)
        text = self.bot.sent[0]['text']
        self.assertIn('New account sign-in', text)
        self.assertIn('Device: Firefox · Linux', text)
        self.assertNotIn('Новый вход в аккаунт', text)

    def test_task_delivers_personal_and_family_alerts(self) -> None:
        self._add_family_group(send_new_login_alerts=True)
        self._seed_session()
        with patch.object(
            notification_tasks.send_new_login_telegram_alert_task,
            'apply_async',
        ) as apply_async:
            response = self._login(
                user_agent=FIREFOX_LINUX_UA,
                remote_addr='203.0.113.20',
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.bot.sent, [])
        apply_async.assert_called_once()
        task_kwargs = apply_async.call_args.kwargs['kwargs']
        notification_tasks.send_new_login_telegram_alert_task.run(
            **task_kwargs,
        )
        self.assertEqual(
            {item['chat_id'] for item in self.bot.sent},
            {PERSONAL_CHAT_ID, FAMILY_CHAT_ID},
        )

    def test_task_personal_failure_does_not_block_family_delivery(
        self,
    ) -> None:
        self._add_family_group(send_new_login_alerts=True)
        self._seed_session()
        with patch.object(
            notification_tasks.send_new_login_telegram_alert_task,
            'apply_async',
        ) as apply_async:
            self._login(
                user_agent=FIREFOX_LINUX_UA,
                remote_addr='203.0.113.20',
            )

        task_kwargs = apply_async.call_args.kwargs['kwargs']
        with (
            patch.object(
                TelegramNewLoginChannel,
                'send_message',
                side_effect=RuntimeError('personal failure'),
            ),
            capture_logs() as cap_logs,
        ):
            notification_tasks.send_new_login_telegram_alert_task.run(
                **task_kwargs,
            )

        self.assertEqual(
            [item['chat_id'] for item in self.bot.sent],
            [FAMILY_CHAT_ID],
        )
        self.assertTrue(
            any(
                entry.get('event') == 'new_login_telegram_failed'
                for entry in cap_logs
            ),
        )

    def test_task_schedule_failure_logged_and_does_not_break_login(
        self,
    ) -> None:
        self._seed_session()
        with (
            patch.object(
                notification_tasks.send_new_login_telegram_alert_task,
                'apply_async',
                side_effect=RuntimeError('broker unavailable'),
            ),
            capture_logs() as cap_logs,
        ):
            response = self._login(
                user_agent=FIREFOX_LINUX_UA,
                remote_addr='203.0.113.20',
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.bot.sent, [])
        self.assertTrue(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).exists(),
        )
        self.assertTrue(
            any(
                entry.get('event') == 'new_login_telegram_task_schedule_failed'
                for entry in cap_logs
            ),
        )


class FamilyNewLoginToggleTest(NewLoginAlertsBaseTestCase):
    def test_toggle_sets_send_new_login_alerts(self) -> None:
        group, family_chat = self._add_family_group(
            send_new_login_alerts=False,
        )
        self.client.force_login(self.user)
        url = reverse(
            'notifications:telegram_family_alerts',
            args=[group.pk],
        )

        enable_response = self.client.post(
            url,
            {'send_new_login_alerts': '1'},
        )
        self.assertRedirects(
            enable_response,
            (
                f'{reverse("users:profile", args=[self.user.pk])}'
                '?tab=notifications'
            ),
            fetch_redirect_response=False,
        )
        family_chat.refresh_from_db()
        self.assertTrue(family_chat.send_new_login_alerts)

        disable_response = self.client.post(
            url,
            {'send_new_login_alerts': '0'},
        )
        self.assertRedirects(
            disable_response,
            (
                f'{reverse("users:profile", args=[self.user.pk])}'
                '?tab=notifications'
            ),
            fetch_redirect_response=False,
        )
        family_chat.refresh_from_db()
        self.assertFalse(family_chat.send_new_login_alerts)

    def test_profile_shows_new_login_toggle(self) -> None:
        self._add_family_group(send_new_login_alerts=False)
        self.client.force_login(self.user)

        response = self.client.get(
            (
                f'{reverse("users:profile", args=[self.user.pk])}'
                '?tab=notifications'
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Уведомлять о входах с новых устройств',
        )
        self.assertContains(response, 'send_new_login_alerts')

    def test_non_owner_cannot_toggle_send_new_login_alerts(self) -> None:
        group, family_chat = self._add_family_group(
            send_new_login_alerts=False,
        )
        outsider = User.objects.create_user(
            username='outsider',
            password=PASSWORD,
        )
        FamilyGroupMembership.objects.create(
            group=group,
            user=outsider,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        self.client.force_login(outsider)

        response = self.client.post(
            reverse(
                'notifications:telegram_family_alerts',
                args=[group.pk],
            ),
            {'send_new_login_alerts': '1'},
        )

        self.assertEqual(response.status_code, 403)
        family_chat.refresh_from_db()
        self.assertFalse(family_chat.send_new_login_alerts)


@override_settings(
    TELEGRAM_BOT_TOKEN='test-bot-token',
    TELEGRAM_BOT_USERNAME='hlvm_test_bot',
    BASE_URL='https://money.example.com/',
    TRUSTED_PROXY_COUNT=0,
)
class NewLoginTransactionBaseTest(TransactionTestCase):
    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user(
            username='transaction-owner',
            password=PASSWORD,
            first_name='Александр',
        )
        self.user.first_login_at = timezone.now() - timedelta(days=40)
        self.user.save(update_fields=['first_login_at'])
        self.connection = TelegramConnection.objects.create(
            user=self.user,
            chat_id=PERSONAL_CHAT_ID,
            is_active=True,
            connected_at=timezone.now(),
        )
        self.bot = _FakeBot()
        self.patcher = patch.object(
            TelegramBotClient,
            'send_message',
            self.bot.send_message,
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.task_apply_async_patcher = patch.object(
            notification_tasks.send_new_login_telegram_alert_task,
            'apply_async',
            side_effect=_execute_new_login_task,
        )
        self.task_apply_async_patcher.start()
        self.addCleanup(self.task_apply_async_patcher.stop)

    def _seed_known_session(self) -> UserSession:
        now = timezone.now()
        return UserSession.objects.create(
            user=self.user,
            channel=UserSession.Channel.WEB,
            session_key='',
            browser='Chrome',
            os='macOS',
            device_label='Chrome · macOS',
            ip_address='198.51.100.5',
            ip_subnet='198.51.100.0/24',
            created_at=now,
            last_seen_at=now,
        )

    def _raw_login(
        self,
        *,
        client: Client | None = None,
        user_agent: str = FIREFOX_LINUX_UA,
        remote_addr: str = '203.0.113.20',
    ) -> Any:
        login_client = client or Client()
        return login_client.post(
            reverse('login'),
            {
                'username': self.user.username,
                'password': PASSWORD,
            },
            HTTP_USER_AGENT=user_agent,
            REMOTE_ADDR=remote_addr,
        )


class NewLoginTransactionBoundaryTest(NewLoginTransactionBaseTest):
    def test_telegram_sent_only_after_outer_commit(self) -> None:
        self._seed_known_session()

        with transaction.atomic():
            response = self._raw_login()

            self.assertEqual(response.status_code, 302)
            self.assertTrue(
                Notification.objects.filter(
                    user=self.user,
                    kind=Notification.Kind.NEW_LOGIN,
                ).exists(),
            )
            self.assertEqual(self.bot.sent, [])
            self.assertTrue(connection.in_atomic_block)

        self.assertEqual(len(self.bot.sent), 1)
        self.assertFalse(self.bot.sent[0]['in_atomic'])

    def test_task_enqueued_after_outer_commit_outside_atomic(
        self,
    ) -> None:
        self._seed_known_session()
        enqueued: list[tuple[dict[str, Any], bool]] = []

        def fake_apply_async(**options: Any) -> None:
            enqueued.append(
                (options['kwargs'], connection.in_atomic_block),
            )

        with patch.object(
            notification_tasks.send_new_login_telegram_alert_task,
            'apply_async',
            side_effect=fake_apply_async,
        ):
            with transaction.atomic():
                response = self._raw_login()
                self.assertEqual(response.status_code, 302)
                self.assertEqual(enqueued, [])
                self.assertTrue(connection.in_atomic_block)

            self.assertEqual(len(enqueued), 1)
            kwargs, in_atomic = enqueued[0]
            self.assertEqual(kwargs['user_id'], self.user.pk)
            self.assertIsInstance(kwargs['session_sid'], str)
            self.assertFalse(in_atomic)

        self.assertEqual(self.bot.sent, [])

    def test_rollback_skips_telegram_and_notification(self) -> None:
        self._seed_known_session()

        with (
            patch.object(
                notification_tasks.send_new_login_telegram_alert_task,
                'apply_async',
            ) as apply_async,
            self.assertRaisesRegex(RuntimeError, 'rollback'),
            transaction.atomic(),
        ):
            response = self._raw_login()
            self.assertEqual(response.status_code, 302)
            raise RuntimeError('rollback')

        apply_async.assert_not_called()
        self.assertEqual(self.bot.sent, [])
        self.assertFalse(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).exists(),
        )
        self.assertFalse(
            UserSession.objects.filter(
                user=self.user,
                browser='Firefox',
            ).exists(),
        )


class NewLoginConcurrencyTest(NewLoginTransactionBaseTest):
    def test_parallel_logins_same_new_device_create_one_alert(self) -> None:
        self._seed_known_session()
        barrier = threading.Barrier(2)
        status_codes: list[int] = []
        errors: list[BaseException] = []

        def login() -> None:
            try:
                client = Client()
                barrier.wait(timeout=5)
                response = self._raw_login(client=client)
                status_codes.append(response.status_code)
            except Exception as exc:
                errors.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=login) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(status_codes, [302, 302])
        self.assertEqual(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.NEW_LOGIN,
            ).count(),
            1,
        )
        self.assertEqual(len(self.bot.sent), 1)

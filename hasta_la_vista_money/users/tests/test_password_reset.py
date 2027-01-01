import json
import re
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, ClassVar
from unittest.mock import patch
from urllib.parse import urlsplit

import structlog
from axes.handlers.proxy import AxesProxyHandler
from axes.models import AccessAttempt
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework_simplejwt.tokens import RefreshToken

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.models import TelegramConnection
from hasta_la_vista_money.notifications.repositories.telegram_repository import (  # noqa: E501
    TelegramConnectionRepository,
)
from hasta_la_vista_money.notifications.services.channels.telegram_password_reset_channel import (  # noqa: E501
    TelegramPasswordResetChannel,
)
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
)
from hasta_la_vista_money.users.models import UserSession
from hasta_la_vista_money.users.repositories.password_reset_repository import (
    PasswordResetRepository,
)
from hasta_la_vista_money.users.services.password_reset import (
    EmailPasswordResetChannel,
    PasswordResetRateLimiter,
    PasswordResetScheduler,
    PasswordResetService,
    is_password_reset_available,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User as UserType
else:
    UserType = get_user_model()

User = get_user_model()
LOCMEM_EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
OLD_PASSWORD = 'OldSecret123!'  # nosec B105
NEW_PASSWORD = 'FreshGarden987!'  # nosec B105
RESET_LINK_PATTERN = re.compile(
    r'https://money\.example\.com/users/password-reset/confirm/'
    r'[^/\s]+/[^/\s]+/',
)


def _run_task_sync(
    _scheduler: PasswordResetScheduler,
    task: Callable[[], None],
) -> None:
    task()


class _RecordingScheduler:
    def __init__(self) -> None:
        self.tasks: list[Callable[[], None]] = []

    def submit(self, task: Callable[[], None]) -> None:
        self.tasks.append(task)


class _RecordingChannel:
    def __init__(self) -> None:
        self.delivered: list[tuple[UserType, str]] = []

    def is_configured(self) -> bool:
        return True

    def send_reset_link(self, *, user: UserType, reset_url: str) -> bool:
        self.delivered.append((user, reset_url))
        return True


class _FakeBotClient:
    def __init__(
        self,
        *,
        configured: bool = True,
        error: TelegramBotAPIError | None = None,
    ) -> None:
        self.configured = configured
        self.error = error
        self.sent: list[tuple[int, str, str | None]] = []
        self.savepoint_depths_during_send: list[int] = []

    def is_configured(self) -> bool:
        return self.configured

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, object] | None = None,
        parse_mode: str | None = 'HTML',
    ) -> dict[str, object]:
        del reply_markup
        self.savepoint_depths_during_send.append(len(connection.savepoint_ids))
        if self.error is not None:
            raise self.error
        self.sent.append((chat_id, text, parse_mode))
        return {'ok': True, 'result': {'message_id': 1}}

    def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str = '',
        show_alert: bool = False,
    ) -> None:
        del callback_query_id, text, show_alert

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, object] | None = None,
        parse_mode: str | None = 'HTML',
    ) -> None:
        del chat_id, message_id, text, reply_markup, parse_mode

    def edit_message_reply_markup(
        self,
        chat_id: int,
        message_id: int,
        *,
        reply_markup: dict[str, object] | None = None,
    ) -> None:
        del chat_id, message_id, reply_markup

    def set_my_commands(self, commands: object) -> bool:
        del commands
        return True

    def set_webhook(self, url: str, *, secret_token: str) -> bool:
        del url, secret_token
        return True

    def get_webhook_info(self) -> dict[str, object]:
        return {}

    def delete_webhook(self) -> bool:
        return True

    def get_file(self, file_id: str) -> dict[str, object]:
        del file_id
        return {}

    def download_file(
        self,
        file_path: str,
        *,
        max_bytes: int | None = None,
    ) -> bytes:
        del file_path, max_bytes
        return b''


class PasswordResetAvailabilityTest(TestCase):
    @override_settings(EMAIL_HOST='', TELEGRAM_BOT_TOKEN='')
    def test_reset_link_hidden_and_routes_return_404(self) -> None:
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotContains(response, reverse('users:password_reset'))
        self.assertNotContains(response, 'Забыли пароль?')
        reset_urls = (
            reverse('users:password_reset'),
            reverse('users:password_reset_done'),
            reverse(
                'users:password_reset_confirm',
                kwargs={'uidb64': 'MQ', 'token': 'token'},
            ),
            reverse('users:password_reset_complete'),
        )
        for url in reset_urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    @override_settings(
        EMAIL_HOST='smtp.example.com',
        TELEGRAM_BOT_TOKEN='',
        BASE_URL='https://money.example.com/',
    )
    def test_reset_link_shown_with_email_channel(self) -> None:
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, reverse('users:password_reset'))
        self.assertContains(response, 'Забыли пароль?')

    @override_settings(
        EMAIL_HOST='smtp.example.com',
        TELEGRAM_BOT_TOKEN='',
        BASE_URL='',
    )
    def test_email_channel_disabled_without_base_url(self) -> None:
        self.assertFalse(EmailPasswordResetChannel().is_configured())
        self.assertFalse(is_password_reset_available())
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotContains(response, reverse('users:password_reset'))
        self.assertEqual(
            self.client.get(reverse('users:password_reset')).status_code,
            404,
        )

    @override_settings(
        EMAIL_HOST='smtp.example.com',
        TELEGRAM_BOT_TOKEN='',
    )
    def test_email_channel_rejects_invalid_base_urls(self) -> None:
        invalid_urls = (
            '',
            '   ',
            'money.example.com',
            '/relative/path',
            'ftp://money.example.com/',
            'https://',
            'http://:invalid',
            'http://[invalid/',
        )
        for base_url in invalid_urls:
            with (
                self.subTest(base_url=base_url),
                self.settings(
                    BASE_URL=base_url,
                ),
            ):
                self.assertFalse(EmailPasswordResetChannel().is_configured())
                self.assertFalse(is_password_reset_available())

    @override_settings(
        EMAIL_HOST='smtp.example.com',
        TELEGRAM_BOT_TOKEN='',
        BASE_URL='http://[invalid/',
    )
    def test_invalid_ipv6_base_url_disables_reset_and_login_loads(
        self,
    ) -> None:
        self.assertFalse(EmailPasswordResetChannel().is_configured())
        self.assertFalse(is_password_reset_available())
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertNotContains(response, reverse('users:password_reset'))

    @override_settings(
        EMAIL_HOST='smtp.example.com',
        TELEGRAM_BOT_TOKEN='',
    )
    def test_email_channel_accepts_valid_base_urls(self) -> None:
        valid_urls = (
            'http://money.example.com/',
            'https://money.example.com/',
            'https://money.example.com/app/',
        )
        for base_url in valid_urls:
            with (
                self.subTest(base_url=base_url),
                self.settings(
                    BASE_URL=base_url,
                ),
            ):
                self.assertTrue(EmailPasswordResetChannel().is_configured())
                self.assertTrue(is_password_reset_available())

    @override_settings(
        EMAIL_HOST='',
        TELEGRAM_BOT_TOKEN='telegram-token',
        BASE_URL='https://money.example.com/',
    )
    def test_reset_link_shown_with_telegram_channel(self) -> None:
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, reverse('users:password_reset'))

    @override_settings(
        EMAIL_HOST='',
        TELEGRAM_BOT_TOKEN='telegram-token',
    )
    def test_telegram_channel_disabled_without_valid_base_url(self) -> None:
        channel = TelegramPasswordResetChannel(
            connection_repository=TelegramConnectionRepository(),
            bot_client=_FakeBotClient(configured=True),
        )
        invalid_urls = (
            '',
            '   ',
            'money.example.com',
            '/relative/path',
            'ftp://money.example.com/',
            'http://[invalid/',
        )
        for base_url in invalid_urls:
            with (
                self.subTest(base_url=base_url),
                self.settings(BASE_URL=base_url),
            ):
                self.assertFalse(channel.is_configured())
                self.assertFalse(is_password_reset_available())
                response = self.client.get(reverse('login'))
                self.assertEqual(response.status_code, constants.SUCCESS_CODE)
                self.assertNotContains(
                    response,
                    reverse('users:password_reset'),
                )
                self.assertEqual(
                    self.client.get(
                        reverse('users:password_reset'),
                    ).status_code,
                    404,
                )


@patch.object(PasswordResetScheduler, 'submit', _run_task_sync)
@override_settings(
    EMAIL_BACKEND=LOCMEM_EMAIL_BACKEND,
    EMAIL_HOST='smtp.example.com',
    BASE_URL='https://money.example.com/',
)
class PasswordResetFlowTest(TestCase):
    user: ClassVar[UserType]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='reset-user',
            email='reset@example.com',
            password=OLD_PASSWORD,
        )

    def setUp(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)

    def _confirm_url(
        self,
        user: UserType,
        token: str | None = None,
    ) -> str:
        uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
        return reverse(
            'users:password_reset_confirm',
            kwargs={
                'uidb64': uidb64,
                'token': token or default_token_generator.make_token(user),
            },
        )

    @staticmethod
    def _normalize_page(content: bytes) -> str:
        text = re.sub(r'nonce="[^"]*"', '', content.decode())
        text = re.sub(r'"inlineStyleNonce"\s*:\s*"[^"]*"', '', text)
        return re.sub(r'\?v=[0-9a-f]+', '', text)

    def test_full_password_reset_flow(self) -> None:
        response = self.client.post(
            reverse('users:password_reset'),
            {'email': self.user.email},
        )
        self.assertRedirects(
            response,
            reverse('users:password_reset_done'),
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        body = str(mail.outbox[0].body)
        links = RESET_LINK_PATTERN.findall(body)
        self.assertEqual(len(links), 1)

        confirm_path = urlsplit(links[0]).path
        response = self.client.get(confirm_path)
        self.assertEqual(response.status_code, 302)
        set_password_path = response['Location']
        self.assertIn('/set-password/', set_password_path)

        response = self.client.get(set_password_path)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="new_password1"')

        response = self.client.post(
            set_password_path,
            {
                'new_password1': NEW_PASSWORD,
                'new_password2': NEW_PASSWORD,
            },
        )
        self.assertRedirects(
            response,
            reverse('users:password_reset_complete'),
        )
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertFalse(self.user.check_password(OLD_PASSWORD))

        login_response = self.client.post(
            reverse('login'),
            {
                'username': self.user.username,
                'password': NEW_PASSWORD,
            },
        )
        self.assertEqual(login_response.status_code, 302)
        self.assertIn('_auth_user_id', self.client.session)

    def test_unknown_email_response_matches_existing_email(self) -> None:
        url = reverse('users:password_reset')
        unknown_response = self.client.post(
            url,
            {'email': 'unknown@example.com'},
        )
        self.assertEqual(len(mail.outbox), 0)
        existing_response = self.client.post(
            url,
            {'email': self.user.email},
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(
            unknown_response.status_code,
            existing_response.status_code,
        )
        self.assertEqual(
            unknown_response['Location'],
            existing_response['Location'],
        )
        unknown_done = self.client.get(unknown_response['Location'])
        existing_done = self.client.get(existing_response['Location'])
        self.assertEqual(unknown_done.status_code, 200)
        self.assertContains(
            unknown_done,
            str(constants.PASSWORD_RESET_NEUTRAL_MESSAGE),
        )
        self.assertEqual(
            self._normalize_page(unknown_done.content),
            self._normalize_page(existing_done.content),
        )

    def test_email_matching_is_case_insensitive(self) -> None:
        response = self.client.post(
            reverse('users:password_reset'),
            {'email': 'RESET@EXAMPLE.COM'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(ALLOWED_HOSTS=['*'])
    def test_link_uses_base_url_and_ignores_host_header(self) -> None:
        response = self.client.post(
            reverse('users:password_reset'),
            {'email': self.user.email},
            HTTP_HOST='evil.example.com',
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        body = str(mail.outbox[0].body)
        self.assertIn(
            'https://money.example.com/users/password-reset/confirm/',
            body,
        )
        self.assertNotIn('evil.example.com', body)

    def test_confirm_rejects_invalid_token(self) -> None:
        response = self.client.get(
            self._confirm_url(self.user, token='invalid-token'),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            str(constants.PASSWORD_RESET_INVALID_LINK_MESSAGE),
        )

    def test_reset_revokes_refresh_tokens_and_token_is_single_use(
        self,
    ) -> None:
        refresh_token = str(RefreshToken.for_user(self.user))
        response = self.client.get(self._confirm_url(self.user))
        self.assertEqual(response.status_code, 302)
        set_password_path = response['Location']
        response = self.client.post(
            set_password_path,
            {
                'new_password1': NEW_PASSWORD,
                'new_password2': NEW_PASSWORD,
            },
        )
        self.assertRedirects(
            response,
            reverse('users:password_reset_complete'),
        )
        refresh_response = self.client.post(
            reverse('authentication:token_refresh'),
            data=json.dumps({'refresh': refresh_token}),
            content_type='application/json',
        )
        self.assertEqual(refresh_response.status_code, 401)
        reused = self.client.get(set_password_path)
        self.assertEqual(reused.status_code, 200)
        self.assertContains(
            reused,
            str(constants.PASSWORD_RESET_INVALID_LINK_MESSAGE),
        )
        self.assertNotContains(reused, 'name="new_password1"')

    def test_reset_logs_out_current_authenticated_browser_and_revokes_session(
        self,
    ) -> None:
        login_response = self.client.post(
            reverse('login'),
            {
                'username': self.user.username,
                'password': OLD_PASSWORD,
            },
        )
        self.assertEqual(login_response.status_code, 302)
        self.assertTrue(
            UserSession.objects.filter(
                user=self.user,
                revoked_at__isnull=True,
            ).exists(),
        )

        self.user.refresh_from_db()
        confirm_response = self.client.get(self._confirm_url(self.user))
        self.assertEqual(confirm_response.status_code, 302)
        set_password_path = confirm_response['Location']

        reset_response = self.client.post(
            set_password_path,
            {
                'new_password1': NEW_PASSWORD,
                'new_password2': NEW_PASSWORD,
            },
        )
        self.assertRedirects(
            reset_response,
            reverse('users:password_reset_complete'),
        )
        for cookie_name in ('access_token', 'refresh_token'):
            with self.subTest(cookie=cookie_name):
                self.assertIn(cookie_name, reset_response.cookies)
                cookie = reset_response.cookies[cookie_name]
                self.assertEqual(cookie['max-age'], 0)
                self.assertEqual(cookie['domain'], '')
                self.assertEqual(cookie['path'], '/')
        self.assertFalse(
            UserSession.objects.filter(
                user=self.user,
                revoked_at__isnull=True,
            ).exists(),
        )
        self.assertNotIn('_auth_user_id', self.client.session)

        next_response = self.client.get(reverse('users:sessions'))
        self.assertEqual(next_response.status_code, 302)
        self.assertIn(reverse('login'), next_response['Location'])


@override_settings(
    EMAIL_BACKEND=LOCMEM_EMAIL_BACKEND,
    EMAIL_HOST='smtp.example.com',
    BASE_URL='https://money.example.com/',
)
class PasswordResetServiceDeliveryTest(TestCase):
    user: ClassVar[UserType]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='delivery-user',
            email='shared@example.com',
            password=OLD_PASSWORD,
        )

    def _service(
        self,
        scheduler: _RecordingScheduler,
        channel: _RecordingChannel,
    ) -> PasswordResetService:
        return PasswordResetService(
            repository=PasswordResetRepository(),
            channels=[channel],
            scheduler=scheduler,
        )

    def test_request_schedules_single_task_before_lookup(self) -> None:
        scheduler = _RecordingScheduler()
        channel = _RecordingChannel()
        repository = PasswordResetRepository()
        service = PasswordResetService(
            repository=repository,
            channels=[channel],
            scheduler=scheduler,
        )
        with patch.object(
            repository,
            'find_active_by_identifier',
            return_value=(self.user,),
        ) as lookup:
            service.request_reset(self.user.email.upper())
            self.assertEqual(len(scheduler.tasks), 1)
            self.assertEqual(channel.delivered, [])
            lookup.assert_not_called()
            scheduler.tasks[0]()
            lookup.assert_called_once_with(self.user.email)
        self.assertEqual(len(channel.delivered), 1)
        delivered_user, reset_url = channel.delivered[0]
        self.assertEqual(delivered_user, self.user)
        self.assertTrue(
            reset_url.startswith(
                'https://money.example.com/users/password-reset/confirm/',
            ),
        )

    @override_settings(BASE_URL='', TELEGRAM_BOT_TOKEN='')
    def test_request_does_not_send_when_base_url_missing(self) -> None:
        scheduler = _RecordingScheduler()
        channel = EmailPasswordResetChannel()
        self.assertFalse(channel.is_configured())
        service = PasswordResetService(
            repository=PasswordResetRepository(),
            channels=[channel],
            scheduler=scheduler,
        )
        service.request_reset(self.user.email)
        self.assertEqual(len(scheduler.tasks), 1)
        scheduler.tasks[0]()
        self.assertEqual(len(mail.outbox), 0)

    def test_email_channel_returns_false_when_user_email_empty(self) -> None:
        user_without_email: UserType = User.objects.create_user(
            username='no-email-user',
            email='',
            password=OLD_PASSWORD,
        )
        sent = EmailPasswordResetChannel().send_reset_link(
            user=user_without_email,
            reset_url=(
                'https://money.example.com/users/password-reset/confirm/MQ/tok/'
            ),
        )
        self.assertFalse(sent)
        self.assertEqual(len(mail.outbox), 0)

    def test_duplicate_emails_all_usable_active_users_delivered(self) -> None:
        second = User.objects.create_user(
            username='second-user',
            email='SHARED@example.com',
            password=OLD_PASSWORD,
        )
        third = User.objects.create_user(
            username='third-user',
            email='shared@example.com',
            password=OLD_PASSWORD,
        )
        User.objects.create_user(
            username='inactive-user',
            email='shared@example.com',
            password=OLD_PASSWORD,
            is_active=False,
        )
        User.objects.create_user(
            username='unusable-user',
            email='shared@example.com',
            password=None,
        )
        scheduler = _RecordingScheduler()
        channel = _RecordingChannel()
        service = self._service(scheduler, channel)
        service.request_reset('shared@example.com')
        self.assertEqual(len(scheduler.tasks), 1)
        scheduler.tasks[0]()
        self.assertEqual(
            [user.email for user, _ in channel.delivered],
            [self.user.email, second.email, third.email],
        )
        urls = {url for _, url in channel.delivered}
        self.assertEqual(len(urls), 3)

    def test_apply_new_password_rechecks_token(self) -> None:
        scheduler = _RecordingScheduler()
        channel = _RecordingChannel()
        service = self._service(scheduler, channel)
        result = service.apply_new_password(
            user_id=self.user.pk,
            token='invalid-token',
            new_password=NEW_PASSWORD,
        )
        self.assertIsNone(result)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD_PASSWORD))
        self.assertFalse(self.user.check_password(NEW_PASSWORD))

    def test_apply_new_password_rolls_back_when_blacklist_fails(self) -> None:
        scheduler = _RecordingScheduler()
        channel = _RecordingChannel()
        service = self._service(scheduler, channel)
        token = default_token_generator.make_token(self.user)
        with (
            patch(
                'hasta_la_vista_money.users.services.password_reset.'
                'blacklist_user_refresh_tokens',
                side_effect=RuntimeError('blacklist failed'),
            ),
            self.assertRaises(RuntimeError),
        ):
            service.apply_new_password(
                user_id=self.user.pk,
                token=token,
                new_password=NEW_PASSWORD,
            )
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD_PASSWORD))
        self.assertFalse(self.user.check_password(NEW_PASSWORD))

    def test_channel_exception_does_not_block_other_channels_or_leak_url(
        self,
    ) -> None:
        class _FailingChannel:
            def is_configured(self) -> bool:
                return True

            def send_reset_link(
                self,
                *,
                user: UserType,
                reset_url: str,
            ) -> bool:
                del user
                msg = f'boom sending {reset_url}'
                raise RuntimeError(msg)

        scheduler = _RecordingScheduler()
        recording = _RecordingChannel()
        service = PasswordResetService(
            repository=PasswordResetRepository(),
            channels=[_FailingChannel(), recording],
            scheduler=scheduler,
        )
        with structlog.testing.capture_logs() as captured:
            service.request_reset(self.user.email)
            scheduler.tasks[0]()
        self.assertEqual(len(recording.delivered), 1)
        delivered_user, reset_url = recording.delivered[0]
        self.assertEqual(delivered_user, self.user)
        serialized = repr(captured)
        self.assertIn('password_reset_channel_failed', serialized)
        self.assertNotIn(reset_url, serialized)
        self.assertNotIn('boom sending', serialized)


class PasswordResetSchedulerQueueTest(TestCase):
    def test_queued_tasks_run_when_workers_are_busy(self) -> None:
        scheduler = PasswordResetScheduler()
        workers = constants.PASSWORD_RESET_DELIVERY_WORKERS
        release = threading.Event()
        started = [threading.Event() for _ in range(workers)]
        third_started = threading.Event()
        try:
            for event in started:

                def blocker(started_event: threading.Event = event) -> None:
                    started_event.set()
                    release.wait(timeout=5)

                scheduler.submit(blocker)
            for event in started:
                self.assertTrue(event.wait(timeout=2))
            scheduler.submit(third_started.set)
            self.assertFalse(third_started.wait(timeout=0.2))
        finally:
            release.set()
        self.assertTrue(third_started.wait(timeout=2))


@patch.object(PasswordResetScheduler, 'submit', _run_task_sync)
@override_settings(
    EMAIL_BACKEND=LOCMEM_EMAIL_BACKEND,
    EMAIL_HOST='smtp.example.com',
    AXES_FAILURE_LIMIT=2,
    AXES_COOLOFF_TIME=1,
)
class PasswordResetRequestRateLimitTest(TestCase):
    user: ClassVar[UserType]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='limit-user',
            email='limit@example.com',
            password=OLD_PASSWORD,
        )

    def setUp(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)

    def test_blocks_repeated_requests_from_same_ip(self) -> None:
        url = reverse('users:password_reset')
        first = self.client.post(
            url,
            {'email': self.user.email},
            REMOTE_ADDR='203.0.113.10',
        )
        second = self.client.post(
            url,
            {'email': 'other@example.com'},
            REMOTE_ADDR='203.0.113.10',
        )
        third = self.client.post(
            url,
            {'email': self.user.email},
            REMOTE_ADDR='203.0.113.10',
        )
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(third.status_code, 429)
        self.assertContains(
            third,
            str(constants.PASSWORD_RESET_RATE_LIMIT_MESSAGE),
            status_code=429,
        )
        self.assertEqual(len(mail.outbox), 1)

    def test_blocks_repeated_requests_for_same_normalized_email(self) -> None:
        url = reverse('users:password_reset')
        first = self.client.post(
            url,
            {'email': self.user.email},
            REMOTE_ADDR='203.0.113.11',
        )
        second = self.client.post(
            url,
            {'email': 'LIMIT@EXAMPLE.COM'},
            REMOTE_ADDR='203.0.113.12',
        )
        third = self.client.post(
            url,
            {'email': self.user.email},
            REMOTE_ADDR='203.0.113.13',
        )
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(third.status_code, 429)
        self.assertEqual(len(mail.outbox), 2)

    def test_blocks_repeated_confirm_attempts(self) -> None:
        uidb64 = urlsafe_base64_encode(force_bytes(self.user.pk))
        url = reverse(
            'users:password_reset_confirm',
            kwargs={'uidb64': uidb64, 'token': 'invalid-token'},
        )
        first = self.client.get(url, REMOTE_ADDR='203.0.113.20')
        second = self.client.get(url, REMOTE_ADDR='203.0.113.20')
        third = self.client.get(url, REMOTE_ADDR='203.0.113.20')
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(third.status_code, 429)
        self.assertContains(
            third,
            str(constants.PASSWORD_RESET_RATE_LIMIT_MESSAGE),
            status_code=429,
        )

    def test_concurrent_requests_do_not_exceed_limit(self) -> None:
        limiter = PasswordResetRateLimiter()
        threads_count = 10
        barrier = threading.Barrier(threads_count)
        results: list[bool] = []
        results_lock = threading.Lock()

        def worker() -> None:
            request = RequestFactory().post('/', REMOTE_ADDR='203.0.113.30')
            barrier.wait()
            allowed = limiter.consume_request(request, 'limit@example.com')
            with results_lock:
                results.append(allowed)

        threads = [
            threading.Thread(target=worker) for _ in range(threads_count)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results), threads_count)
        self.assertEqual(sum(1 for allowed in results if allowed), 2)


@patch.object(PasswordResetScheduler, 'submit', _run_task_sync)
@override_settings(
    AXES_ENABLED=True,
    AXES_FAILURE_LIMIT=2,
    AXES_COOLOFF_TIME=1,
    TRUSTED_PROXY_COUNT=0,
    EMAIL_BACKEND=LOCMEM_EMAIL_BACKEND,
    EMAIL_HOST='smtp.example.com',
)
class PasswordResetAxesIntegrationTest(TestCase):
    user: ClassVar[UserType]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='axes-user',
            email='axes@example.com',
            password=OLD_PASSWORD,
        )

    def setUp(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)
        self.factory = RequestFactory()

    def _fail_login(self) -> None:
        for _ in range(2):
            request = self.factory.post(
                reverse('login'),
                REMOTE_ADDR='127.0.0.1',
            )
            authenticate(
                request=request,
                username=self.user.username,
                password='wrong-password',
            )

    def _axes_allows_login(self) -> bool:
        request = self.factory.post(
            reverse('login'),
            REMOTE_ADDR='127.0.0.1',
        )
        return bool(
            AxesProxyHandler.is_allowed(
                request,
                {'username': self.user.username},
            ),
        )

    def test_request_response_does_not_depend_on_axes_lockout(self) -> None:
        self._fail_login()
        self.assertFalse(self._axes_allows_login())
        existing_response = self.client.post(
            reverse('users:password_reset'),
            {'email': self.user.email},
            REMOTE_ADDR='127.0.0.1',
        )
        unknown_response = self.client.post(
            reverse('users:password_reset'),
            {'email': 'unknown@example.com'},
            REMOTE_ADDR='127.0.0.1',
        )
        self.assertEqual(existing_response.status_code, 302)
        self.assertEqual(unknown_response.status_code, 302)
        self.assertEqual(
            existing_response['Location'],
            unknown_response['Location'],
        )
        self.assertEqual(len(mail.outbox), 1)

    def test_successful_reset_clears_axes_lockout(self) -> None:
        self._fail_login()
        self.assertFalse(self._axes_allows_login())
        self.assertTrue(
            AccessAttempt.objects.filter(
                username=self.user.username,
            ).exists(),
        )
        uidb64 = urlsafe_base64_encode(force_bytes(self.user.pk))
        token = default_token_generator.make_token(self.user)
        confirm_url = reverse(
            'users:password_reset_confirm',
            kwargs={'uidb64': uidb64, 'token': token},
        )
        response = self.client.get(
            confirm_url,
            REMOTE_ADDR='127.0.0.1',
        )
        self.assertEqual(response.status_code, 302)
        set_password_path = response['Location']
        response = self.client.post(
            set_password_path,
            {
                'new_password1': NEW_PASSWORD,
                'new_password2': NEW_PASSWORD,
            },
            REMOTE_ADDR='127.0.0.1',
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            AccessAttempt.objects.filter(
                username=self.user.username,
            ).exists(),
        )
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertTrue(self._axes_allows_login())
        login_response = self.client.post(
            reverse('login'),
            {
                'username': self.user.username,
                'password': NEW_PASSWORD,
            },
            REMOTE_ADDR='127.0.0.1',
        )
        self.assertEqual(login_response.status_code, 302)
        self.assertIn('_auth_user_id', self.client.session)


@patch.object(PasswordResetScheduler, 'submit', _run_task_sync)
@override_settings(
    EMAIL_HOST='',
    TELEGRAM_BOT_TOKEN='telegram-token',
    BASE_URL='https://money.example.com/',
    AXES_FAILURE_LIMIT=2,
    AXES_COOLOFF_TIME=1,
)
class TelegramPasswordResetTest(TestCase):
    user: ClassVar[UserType]
    connection: ClassVar[TelegramConnection]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='tg-user',
            email='',
            password=OLD_PASSWORD,
        )
        cls.connection = TelegramConnection.objects.create(
            user=cls.user,
            chat_id=123456789,
            telegram_username='tguser',
            is_active=True,
        )

    def setUp(self) -> None:
        cache.clear()
        self.addCleanup(cache.clear)

    def _channel(
        self,
        bot_client: _FakeBotClient,
    ) -> TelegramPasswordResetChannel:
        return TelegramPasswordResetChannel(
            connection_repository=TelegramConnectionRepository(),
            bot_client=bot_client,
        )

    def test_channel_is_configured_follows_bot_client(self) -> None:
        self.assertFalse(
            self._channel(_FakeBotClient(configured=False)).is_configured(),
        )
        self.assertTrue(
            self._channel(_FakeBotClient(configured=True)).is_configured(),
        )

    def test_channel_sends_reset_link_to_personal_chat_outside_atomic(
        self,
    ) -> None:
        bot_client = _FakeBotClient()
        channel = self._channel(bot_client)
        reset_url = (
            'https://money.example.com/users/password-reset/confirm/MQ/tok/'
        )
        savepoint_depth_before = len(connection.savepoint_ids)
        sent = channel.send_reset_link(user=self.user, reset_url=reset_url)
        self.assertTrue(sent)
        self.assertEqual(
            bot_client.savepoint_depths_during_send,
            [savepoint_depth_before],
        )
        self.assertEqual(len(bot_client.sent), 1)
        chat_id, text, parse_mode = bot_client.sent[0]
        self.assertEqual(chat_id, self.connection.chat_id)
        self.assertIsNone(parse_mode)
        self.assertIn(reset_url, text)
        self.assertIn('проигнорируйте', text)

    def test_channel_never_sends_to_group_or_inactive_chat(self) -> None:
        group_user: UserType = User.objects.create_user(
            username='group-user',
            email='',
            password=OLD_PASSWORD,
        )
        TelegramConnection.objects.create(
            user=group_user,
            chat_id=-1001234567890,
            is_active=True,
        )
        inactive_user: UserType = User.objects.create_user(
            username='inactive-tg-user',
            email='',
            password=OLD_PASSWORD,
        )
        TelegramConnection.objects.create(
            user=inactive_user,
            chat_id=987654321,
            is_active=False,
        )
        bot_client = _FakeBotClient()
        channel = self._channel(bot_client)
        reset_url = (
            'https://money.example.com/users/password-reset/confirm/MQ/tok/'
        )
        self.assertFalse(
            channel.send_reset_link(user=group_user, reset_url=reset_url),
        )
        self.assertFalse(
            channel.send_reset_link(user=inactive_user, reset_url=reset_url),
        )
        self.assertEqual(bot_client.sent, [])

    def test_channel_deactivates_blocked_chat_and_does_not_log_url(
        self,
    ) -> None:
        error = TelegramBotAPIError(
            'Forbidden: bot was blocked by the user',
            status_code=403,
            is_permanent_blocked=True,
        )
        bot_client = _FakeBotClient(error=error)
        channel = self._channel(bot_client)
        secret_url = (
            'https://money.example.com/users/password-reset/'
            'confirm/MQ/super-secret-token/'
        )
        with self.assertLogs(
            'hasta_la_vista_money.notifications.services.channels.'
            'telegram_password_reset_channel',
            level='WARNING',
        ) as logs:
            sent = channel.send_reset_link(
                user=self.user,
                reset_url=secret_url,
            )
        self.assertFalse(sent)
        self.connection.refresh_from_db()
        self.assertFalse(self.connection.is_active)
        joined = '\n'.join(logs.output)
        self.assertNotIn('super-secret-token', joined)
        self.assertNotIn(secret_url, joined)

    def test_channel_keeps_connection_active_on_transient_error(self) -> None:
        error = TelegramBotAPIError(
            'Internal Server Error',
            status_code=500,
            retryable=True,
            is_permanent_blocked=False,
        )
        bot_client = _FakeBotClient(error=error)
        channel = self._channel(bot_client)
        reset_url = (
            'https://money.example.com/users/password-reset/confirm/MQ/tok/'
        )
        with self.assertLogs(
            'hasta_la_vista_money.notifications.services.channels.'
            'telegram_password_reset_channel',
            level='WARNING',
        ):
            sent = channel.send_reset_link(
                user=self.user,
                reset_url=reset_url,
            )
        self.assertFalse(sent)
        self.connection.refresh_from_db()
        self.assertTrue(self.connection.is_active)

    def test_full_flow_by_username_without_email_host_or_email(self) -> None:
        bot_client = _FakeBotClient()
        with patch(
            'hasta_la_vista_money.notifications.services.telegram_client.'
            'TelegramBotClient.send_message',
            bot_client.send_message,
        ):
            response = self.client.post(
                reverse('users:password_reset'),
                {'email': 'TG-USER'},
            )
        self.assertRedirects(response, reverse('users:password_reset_done'))
        self.assertEqual(len(bot_client.sent), 1)
        chat_id, text, _ = bot_client.sent[0]
        self.assertEqual(chat_id, self.connection.chat_id)
        links = RESET_LINK_PATTERN.findall(text)
        self.assertEqual(len(links), 1)

        confirm_path = urlsplit(links[0]).path
        confirm_response = self.client.get(confirm_path)
        self.assertEqual(confirm_response.status_code, 302)
        set_password_response = self.client.post(
            confirm_response['Location'],
            {
                'new_password1': NEW_PASSWORD,
                'new_password2': NEW_PASSWORD,
            },
        )
        self.assertRedirects(
            set_password_response,
            reverse('users:password_reset_complete'),
        )
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        login_response = self.client.post(
            reverse('login'),
            {'username': self.user.username, 'password': NEW_PASSWORD},
        )
        self.assertEqual(login_response.status_code, 302)
        self.assertIn('_auth_user_id', self.client.session)

    def test_neutral_response_identical_for_all_accounts(self) -> None:
        no_tg_user: UserType = User.objects.create_user(
            username='no-tg-user',
            email='notg@example.com',
            password=OLD_PASSWORD,
        )
        url = reverse('users:password_reset')
        bot_client = _FakeBotClient()
        with patch(
            'hasta_la_vista_money.notifications.services.telegram_client.'
            'TelegramBotClient.send_message',
            bot_client.send_message,
        ):
            with_tg = self.client.post(
                url,
                {'email': self.user.username},
                REMOTE_ADDR='203.0.113.41',
            )
            without_tg = self.client.post(
                url,
                {'email': no_tg_user.username},
                REMOTE_ADDR='203.0.113.42',
            )
            unknown = self.client.post(
                url,
                {'email': 'missing-user'},
                REMOTE_ADDR='203.0.113.43',
            )
        self.assertEqual(len(bot_client.sent), 1)
        self.assertEqual(with_tg.status_code, 302)
        self.assertEqual(without_tg.status_code, 302)
        self.assertEqual(unknown.status_code, 302)
        self.assertEqual(with_tg['Location'], without_tg['Location'])
        self.assertEqual(with_tg['Location'], unknown['Location'])
        done_page = self.client.get(with_tg['Location'])
        self.assertContains(
            done_page,
            str(constants.PASSWORD_RESET_NEUTRAL_MESSAGE),
        )

    def test_delivery_by_email_uses_telegram_and_rate_limits_username(
        self,
    ) -> None:
        self.user.email = 'tguser@example.com'
        self.user.save(update_fields=['email'])
        bot_client = _FakeBotClient()
        with patch(
            'hasta_la_vista_money.notifications.services.telegram_client.'
            'TelegramBotClient.send_message',
            bot_client.send_message,
        ):
            url = reverse('users:password_reset')
            first = self.client.post(
                url,
                {'email': 'TGUSER@EXAMPLE.COM'},
                REMOTE_ADDR='203.0.113.51',
            )
            second = self.client.post(
                url,
                {'email': 'tguser@example.com'},
                REMOTE_ADDR='203.0.113.52',
            )
            third = self.client.post(
                url,
                {'email': 'tguser@example.com'},
                REMOTE_ADDR='203.0.113.53',
            )
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(third.status_code, 429)
        self.assertEqual(len(bot_client.sent), 2)

    def test_delivery_rate_limited_across_email_and_username(self) -> None:
        self.user.email = 'tguser@example.com'
        self.user.save(update_fields=['email'])
        bot_client = _FakeBotClient()
        with patch(
            'hasta_la_vista_money.notifications.services.telegram_client.'
            'TelegramBotClient.send_message',
            bot_client.send_message,
        ):
            url = reverse('users:password_reset')
            first = self.client.post(
                url,
                {'email': self.user.email},
                REMOTE_ADDR='203.0.113.61',
            )
            second = self.client.post(
                url,
                {'email': self.user.username},
                REMOTE_ADDR='203.0.113.62',
            )
            third = self.client.post(
                url,
                {'email': self.user.username.upper()},
                REMOTE_ADDR='203.0.113.63',
            )
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(third.status_code, 302)
        self.assertEqual(len(bot_client.sent), 2)

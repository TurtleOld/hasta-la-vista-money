"""End-to-end tests for revoking user sessions via Telegram inline buttons."""

from __future__ import annotations

import json
from typing import Any, ClassVar, Final
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import Group
from django.core.cache import cache
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from hasta_la_vista_money.notifications import tasks as notification_tasks
from hasta_la_vista_money.notifications.models import (
    FamilyTelegramChat,
    TelegramConnection,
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

PASSWORD: Final = 'strong-tg-revoke-pass-123'
WEBHOOK_SECRET: Final = 'tg-revoke-webhook-secret'
OWNER_CHAT_ID: Final = 100200301
OTHER_CHAT_ID: Final = 100200302
FAMILY_CHAT_ID: Final = -100999888777
CHROME_UA: Final = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)
FIREFOX_UA: Final = (
    'Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0'
)
CALLBACK_PREFIX: Final = 'session_revoke:'


def _execute_new_login_task(**options: Any) -> None:
    task_kwargs: dict[str, Any] = options.get('kwargs') or {}
    notification_tasks.send_new_login_telegram_alert_task.run(**task_kwargs)


class _FakeTelegramBot:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.answers: list[dict[str, Any]] = []
        self.edited_texts: list[dict[str, Any]] = []
        self.edited_markups: list[dict[str, Any]] = []
        self.edit_error: Exception | None = None
        self.answer_error: Exception | None = None

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str | None = 'HTML',
    ) -> dict[str, Any]:
        self.sent.append(
            {
                'chat_id': chat_id,
                'text': text,
                'reply_markup': reply_markup,
                'parse_mode': parse_mode,
                'savepoint_depth': len(connection.savepoint_ids),
            },
        )
        return {'message_id': len(self.sent) + 100}

    def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str = '',
        show_alert: bool = False,
    ) -> None:
        if self.answer_error is not None:
            raise self.answer_error
        self.answers.append(
            {
                'callback_query_id': callback_query_id,
                'text': text,
                'show_alert': show_alert,
                'savepoint_depth': len(connection.savepoint_ids),
            },
        )

    def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str | None = 'HTML',
    ) -> None:
        if self.edit_error is not None:
            raise self.edit_error
        self.edited_texts.append(
            {
                'chat_id': chat_id,
                'message_id': message_id,
                'text': text,
                'reply_markup': reply_markup,
                'parse_mode': parse_mode,
                'savepoint_depth': len(connection.savepoint_ids),
            },
        )

    def edit_message_reply_markup(
        self,
        chat_id: int,
        message_id: int,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        self.edited_markups.append(
            {
                'chat_id': chat_id,
                'message_id': message_id,
                'reply_markup': reply_markup,
                'savepoint_depth': len(connection.savepoint_ids),
            },
        )


@override_settings(
    TELEGRAM_BOT_TOKEN='test-bot-token',
    TELEGRAM_BOT_USERNAME='hlvm_test_bot',
    TELEGRAM_WEBHOOK_SECRET=WEBHOOK_SECRET,
    BASE_URL='https://money.example.com/',
    TRUSTED_PROXY_COUNT=0,
)
class TelegramSessionRevokeWebhookTest(TestCase):
    owner: ClassVar[User]
    other: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.owner = User.objects.create_user(
            username='owner',
            password=PASSWORD,
            first_name='Александр',
            email='owner@example.com',
        )
        cls.other = User.objects.create_user(
            username='partner',
            password=PASSWORD,
            first_name='Мария',
            email='partner@example.com',
        )
        now = timezone.now()
        TelegramConnection.objects.create(
            user=cls.owner,
            chat_id=OWNER_CHAT_ID,
            telegram_username='owner',
            is_active=True,
            connected_at=now,
        )
        TelegramConnection.objects.create(
            user=cls.other,
            chat_id=OTHER_CHAT_ID,
            telegram_username='partner',
            is_active=True,
            connected_at=now,
        )
        group = Group.objects.create(name='Семья')
        FamilyGroupMembership.objects.create(
            group=group,
            user=cls.owner,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=group,
            user=cls.other,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        FamilyTelegramChat.objects.create(
            group=group,
            chat_id=FAMILY_CHAT_ID,
            chat_title='Семья',
            connected_by=cls.owner,
            is_active=True,
            send_new_login_alerts=True,
            send_family_alerts=False,
        )

    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.bot = _FakeTelegramBot()
        for method_name in (
            'send_message',
            'answer_callback_query',
            'edit_message_text',
            'edit_message_reply_markup',
        ):
            patcher = patch.object(
                TelegramBotClient,
                method_name,
                getattr(self.bot, method_name),
            )
            patcher.start()
            self.addCleanup(patcher.stop)
        task_patcher = patch.object(
            notification_tasks.send_new_login_telegram_alert_task,
            'apply_async',
            side_effect=_execute_new_login_task,
        )
        task_patcher.start()
        self.addCleanup(task_patcher.stop)
        self.webhook_url = reverse('notifications:telegram_webhook')
        self.sessions_url = reverse('users:sessions')
        self.login_url = reverse('login')
        self.token_url = reverse('authentication:token')
        self.token_refresh_url = reverse('authentication:token_refresh')
        self.api_list_url = reverse('finance_account:api_list')

    def _web_login(
        self,
        client: Client,
        *,
        user_agent: str = CHROME_UA,
        remote_addr: str = '198.51.100.10',
    ) -> Any:
        with self.captureOnCommitCallbacks(execute=True):
            return client.post(
                self.login_url,
                data={'username': self.owner.username, 'password': PASSWORD},
                HTTP_USER_AGENT=user_agent,
                REMOTE_ADDR=remote_addr,
            )

    def _post_callback(
        self,
        *,
        callback_id: str,
        chat_id: int,
        chat_type: str,
        from_id: int,
        data: str,
        message_id: int = 101,
        message_text: str = 'Новый вход в аккаунт',
    ) -> Any:
        payload = {
            'update_id': 1,
            'callback_query': {
                'id': callback_id,
                'from': {'id': from_id, 'first_name': 'User'},
                'data': data,
                'message': {
                    'message_id': message_id,
                    'chat': {'id': chat_id, 'type': chat_type},
                    'text': message_text,
                },
            },
        }
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                self.webhook_url,
                data=json.dumps(payload),
                content_type='application/json',
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN=WEBHOOK_SECRET,
            )

    def test_personal_alert_has_revoke_button_family_has_none(self) -> None:
        first_client = Client()
        self.assertEqual(self._web_login(first_client).status_code, 302)
        self.assertEqual(self.bot.sent, [])

        second_client = Client()
        self.assertEqual(
            self._web_login(
                second_client,
                user_agent=FIREFOX_UA,
                remote_addr='203.0.113.20',
            ).status_code,
            302,
        )

        new_session = UserSession.objects.get(
            user=self.owner,
            ip_address='203.0.113.20',
        )
        by_chat = {item['chat_id']: item for item in self.bot.sent}
        self.assertIn(OWNER_CHAT_ID, by_chat)
        self.assertIn(FAMILY_CHAT_ID, by_chat)

        personal_markup = by_chat[OWNER_CHAT_ID]['reply_markup']
        self.assertIsNotNone(personal_markup)
        button = personal_markup['inline_keyboard'][0][0]
        self.assertEqual(button['text'], 'Завершить эту сессию')
        expected_data = f'{CALLBACK_PREFIX}{new_session.sid.hex}'
        self.assertEqual(button['callback_data'], expected_data)
        self.assertLessEqual(len(button['callback_data'].encode('utf-8')), 64)

        self.assertIn(
            'https://money.example.com/users/profile/sessions/',
            by_chat[FAMILY_CHAT_ID]['text'],
        )
        self.assertIsNone(by_chat[FAMILY_CHAT_ID]['reply_markup'])

    def test_owner_revoke_terminates_web_session_and_edits_message(
        self,
    ) -> None:
        first_client = Client()
        self.assertEqual(self._web_login(first_client).status_code, 302)

        suspicious_client = Client()
        self.assertEqual(
            self._web_login(
                suspicious_client,
                user_agent=FIREFOX_UA,
                remote_addr='203.0.113.20',
            ).status_code,
            302,
        )
        self.assertEqual(
            suspicious_client.get(self.sessions_url).status_code,
            200,
        )

        personal = next(
            item for item in self.bot.sent if item['chat_id'] == OWNER_CHAT_ID
        )
        callback_data = personal['reply_markup']['inline_keyboard'][0][0][
            'callback_data'
        ]

        webhook_response = self._post_callback(
            callback_id='cb-revoke-web-1',
            chat_id=OWNER_CHAT_ID,
            chat_type='private',
            from_id=OWNER_CHAT_ID,
            data=callback_data,
            message_text=personal['text'],
        )
        self.assertEqual(webhook_response.status_code, 200)

        follow_up = suspicious_client.get(self.sessions_url)
        self.assertEqual(follow_up.status_code, 302)
        self.assertIn(self.login_url, follow_up.headers['Location'])

        self.assertEqual(len(self.bot.answers), 1)
        self.assertEqual(self.bot.answers[0]['text'], 'Сессия завершена.')
        self.assertEqual(
            self.bot.answers[0]['savepoint_depth'],
            len(connection.savepoint_ids),
        )

        self.assertEqual(len(self.bot.edited_texts), 1)
        edited = self.bot.edited_texts[0]
        self.assertEqual(edited['chat_id'], OWNER_CHAT_ID)
        self.assertEqual(edited['reply_markup'], {'inline_keyboard': []})
        self.assertIn('✅ Сессия завершена', edited['text'])
        self.assertIsNone(edited['parse_mode'])
        self.assertEqual(
            edited['savepoint_depth'],
            len(connection.savepoint_ids),
        )

        second_tap = self._post_callback(
            callback_id='cb-revoke-web-2',
            chat_id=OWNER_CHAT_ID,
            chat_type='private',
            from_id=OWNER_CHAT_ID,
            data=callback_data,
            message_text=edited['text'],
        )
        self.assertEqual(second_tap.status_code, 200)
        self.assertEqual(self.bot.answers[-1]['text'], 'Сессия уже завершена.')
        self.assertEqual(len(self.bot.edited_markups), 1)
        self.assertIsNone(self.bot.edited_markups[0]['reply_markup'])

    def test_repeat_tap_restores_mark_when_message_edit_missing(
        self,
    ) -> None:
        first_client = Client()
        self.assertEqual(self._web_login(first_client).status_code, 302)

        suspicious_client = Client()
        self.assertEqual(
            self._web_login(
                suspicious_client,
                user_agent=FIREFOX_UA,
                remote_addr='203.0.113.20',
            ).status_code,
            302,
        )
        new_session = UserSession.objects.get(
            user=self.owner,
            ip_address='203.0.113.20',
        )
        personal = next(
            item for item in self.bot.sent if item['chat_id'] == OWNER_CHAT_ID
        )
        callback_data = personal['reply_markup']['inline_keyboard'][0][0][
            'callback_data'
        ]
        UserSession.objects.filter(pk=new_session.pk).update(
            revoked_at=timezone.now(),
        )

        resp = self._post_callback(
            callback_id='cb-revoke-restore-mark',
            chat_id=OWNER_CHAT_ID,
            chat_type='private',
            from_id=OWNER_CHAT_ID,
            data=callback_data,
            message_text=personal['text'],
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.bot.answers[-1]['text'], 'Сессия уже завершена.')
        self.assertEqual(len(self.bot.edited_texts), 1)
        edited = self.bot.edited_texts[0]
        self.assertIn('✅ Сессия завершена', edited['text'])
        self.assertIn(personal['text'], edited['text'])
        self.assertEqual(edited['reply_markup'], {'inline_keyboard': []})
        self.assertIsNone(edited['parse_mode'])

    def test_english_notification_callback_answers_in_english(self) -> None:
        first_client = Client()
        self.assertEqual(self._web_login(first_client).status_code, 302)

        english_client = Client(HTTP_ACCEPT_LANGUAGE='en')
        self.assertEqual(
            self._web_login(
                english_client,
                user_agent=FIREFOX_UA,
                remote_addr='203.0.113.20',
            ).status_code,
            302,
        )
        personal = next(
            item for item in self.bot.sent if item['chat_id'] == OWNER_CHAT_ID
        )
        self.assertIn('New account sign-in', personal['text'])
        callback_data = personal['reply_markup']['inline_keyboard'][0][0][
            'callback_data'
        ]

        resp = self._post_callback(
            callback_id='cb-revoke-en',
            chat_id=OWNER_CHAT_ID,
            chat_type='private',
            from_id=OWNER_CHAT_ID,
            data=callback_data,
            message_text=personal['text'],
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.bot.answers[-1]['text'], 'Session ended.')
        self.assertEqual(len(self.bot.edited_texts), 1)
        edited = self.bot.edited_texts[0]
        self.assertIn('✅ Session revoked', edited['text'])
        self.assertNotIn('Сессия завершена', edited['text'])
        self.assertEqual(edited['reply_markup'], {'inline_keyboard': []})

    def test_owner_revoke_terminates_api_jwt_immediately(self) -> None:
        first_client = Client()
        self.assertEqual(self._web_login(first_client).status_code, 302)

        api_client = APIClient()
        with self.captureOnCommitCallbacks(execute=True):
            token_resp = api_client.post(
                self.token_url,
                data={'username': self.owner.username, 'password': PASSWORD},
                format='json',
                HTTP_USER_AGENT=FIREFOX_UA,
                REMOTE_ADDR='203.0.113.30',
            )
        self.assertEqual(token_resp.status_code, 200)
        access_token = token_resp.data['access']
        refresh_token = token_resp.data['refresh']

        api_client.credentials(HTTP_AUTHORIZATION=f'Bearer {access_token}')
        self.assertEqual(api_client.get(self.api_list_url).status_code, 200)

        personal = next(
            item for item in self.bot.sent if item['chat_id'] == OWNER_CHAT_ID
        )
        callback_data = personal['reply_markup']['inline_keyboard'][0][0][
            'callback_data'
        ]

        webhook_response = self._post_callback(
            callback_id='cb-revoke-api-1',
            chat_id=OWNER_CHAT_ID,
            chat_type='private',
            from_id=OWNER_CHAT_ID,
            data=callback_data,
            message_text=personal['text'],
        )
        self.assertEqual(webhook_response.status_code, 200)

        self.assertEqual(api_client.get(self.api_list_url).status_code, 401)
        refresh_resp = APIClient().post(
            self.token_refresh_url,
            data={'refresh': refresh_token},
            format='json',
        )
        self.assertEqual(refresh_resp.status_code, 401)

    def test_other_family_member_and_group_chat_cannot_revoke(self) -> None:
        first_client = Client()
        self.assertEqual(self._web_login(first_client).status_code, 302)

        suspicious_client = Client()
        self.assertEqual(
            self._web_login(
                suspicious_client,
                user_agent=FIREFOX_UA,
                remote_addr='203.0.113.20',
            ).status_code,
            302,
        )
        new_session = UserSession.objects.get(
            user=self.owner,
            ip_address='203.0.113.20',
        )
        callback_data = f'{CALLBACK_PREFIX}{new_session.sid.hex}'

        other_resp = self._post_callback(
            callback_id='cb-other-user',
            chat_id=OTHER_CHAT_ID,
            chat_type='private',
            from_id=OTHER_CHAT_ID,
            data=callback_data,
        )
        self.assertEqual(other_resp.status_code, 200)
        self.assertEqual(self.bot.answers[-1]['text'], 'Сессия уже завершена.')
        self.assertEqual(self.bot.edited_texts, [])
        new_session.refresh_from_db()
        self.assertIsNone(new_session.revoked_at)
        self.assertEqual(
            suspicious_client.get(self.sessions_url).status_code,
            200,
        )

        group_resp = self._post_callback(
            callback_id='cb-group-chat',
            chat_id=FAMILY_CHAT_ID,
            chat_type='supergroup',
            from_id=OWNER_CHAT_ID,
            data=callback_data,
        )
        self.assertEqual(group_resp.status_code, 200)
        new_session.refresh_from_db()
        self.assertIsNone(new_session.revoked_at)
        self.assertEqual(
            suspicious_client.get(self.sessions_url).status_code,
            200,
        )

    def test_invalid_and_missing_sid_rejected_safely(self) -> None:
        invalid_resp = self._post_callback(
            callback_id='cb-invalid-sid',
            chat_id=OWNER_CHAT_ID,
            chat_type='private',
            from_id=OWNER_CHAT_ID,
            data=f'{CALLBACK_PREFIX}not-a-valid-uuid',
        )
        self.assertEqual(invalid_resp.status_code, 200)
        self.assertEqual(self.bot.answers[-1]['text'], 'Некорректное действие.')

        missing_resp = self._post_callback(
            callback_id='cb-missing-sid',
            chat_id=OWNER_CHAT_ID,
            chat_type='private',
            from_id=OWNER_CHAT_ID,
            data=f'{CALLBACK_PREFIX}{uuid4().hex}',
        )
        self.assertEqual(missing_resp.status_code, 200)
        self.assertEqual(self.bot.answers[-1]['text'], 'Сессия уже завершена.')
        self.assertEqual(self.bot.edited_texts, [])

    def test_oversized_and_noncanonical_callback_data_rejected(self) -> None:
        first_client = Client()
        self.assertEqual(self._web_login(first_client).status_code, 302)

        suspicious_client = Client()
        self.assertEqual(
            self._web_login(
                suspicious_client,
                user_agent=FIREFOX_UA,
                remote_addr='203.0.113.20',
            ).status_code,
            302,
        )
        new_session = UserSession.objects.get(
            user=self.owner,
            ip_address='203.0.113.20',
        )
        bad_payloads = [
            f'{CALLBACK_PREFIX}{new_session.sid.hex}{"a" * 33}',
            f'{CALLBACK_PREFIX}{new_session.sid}',
            f'{CALLBACK_PREFIX}{new_session.sid.hex.upper()}',
            f' {CALLBACK_PREFIX}{new_session.sid.hex} ',
        ]
        for idx, bad_data in enumerate(bad_payloads):
            self.assertEqual(
                self._post_callback(
                    callback_id=f'cb-bad-{idx}',
                    chat_id=OWNER_CHAT_ID,
                    chat_type='private',
                    from_id=OWNER_CHAT_ID,
                    data=bad_data,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.bot.answers[-1]['text'],
                'Некорректное действие.',
            )
            new_session.refresh_from_db()
            self.assertIsNone(new_session.revoked_at)

    def test_telegram_edit_error_does_not_rollback_revocation(self) -> None:
        first_client = Client()
        self.assertEqual(self._web_login(first_client).status_code, 302)

        suspicious_client = Client()
        self.assertEqual(
            self._web_login(
                suspicious_client,
                user_agent=FIREFOX_UA,
                remote_addr='203.0.113.20',
            ).status_code,
            302,
        )
        new_session = UserSession.objects.get(
            user=self.owner,
            ip_address='203.0.113.20',
        )
        self.bot.edit_error = TelegramBotAPIError(
            'message is not modified',
            status_code=400,
        )

        resp = self._post_callback(
            callback_id='cb-edit-error',
            chat_id=OWNER_CHAT_ID,
            chat_type='private',
            from_id=OWNER_CHAT_ID,
            data=f'{CALLBACK_PREFIX}{new_session.sid.hex}',
        )
        self.assertEqual(resp.status_code, 200)
        new_session.refresh_from_db()
        self.assertIsNotNone(new_session.revoked_at)
        self.assertEqual(
            suspicious_client.get(self.sessions_url).status_code,
            302,
        )

from datetime import timedelta
from decimal import Decimal
from typing import Any, ClassVar
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from structlog.testing import capture_logs

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.notifications.models import (
    FamilyTelegramAlertLog,
    FamilyTelegramChat,
    FamilyTelegramLinkToken,
    Notification,
    NotificationDeliveryLog,
    NotificationPreference,
    TelegramConnection,
)
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
)
from hasta_la_vista_money.notifications.services.telegram_webhook_service import (  # noqa: E501
    TelegramWebhookService,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User

GROUP_CHAT_ID = -1001234567890
NEW_GROUP_CHAT_ID = -1009876543210
OWNER_TG_ID = 111001
VIEWER_TG_ID = 222002
OUTSIDER_TG_ID = 333003


class _FakeBotClient:
    def __init__(self) -> None:
        self.configured = True
        self.sent: list[dict[str, Any]] = []
        self.edited: list[dict[str, Any]] = []
        self.answers: list[dict[str, Any]] = []
        self.send_side_effects: list[Exception | dict[str, Any]] = []

    def is_configured(self) -> bool:
        return self.configured

    def send_message(
        self,
        chat_id: int,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str | None = 'HTML',
    ) -> dict[str, Any]:
        if self.send_side_effects:
            effect = self.send_side_effects.pop(0)
            if isinstance(effect, Exception):
                raise effect
            return effect
        item = {
            'chat_id': chat_id,
            'text': text,
            'reply_markup': reply_markup,
            'parse_mode': parse_mode,
        }
        self.sent.append(item)
        return {'message_id': len(self.sent)}

    def answer_callback_query(
        self,
        callback_query_id: str,
        *,
        text: str = '',
        show_alert: bool = False,
    ) -> None:
        self.answers.append(
            {
                'callback_query_id': callback_query_id,
                'text': text,
                'show_alert': show_alert,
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
        self.edited.append(
            {
                'chat_id': chat_id,
                'message_id': message_id,
                'text': text,
                'reply_markup': reply_markup,
                'parse_mode': parse_mode,
            },
        )

    def edit_message_reply_markup(
        self,
        chat_id: int,
        message_id: int,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        del chat_id, message_id, reply_markup

    def set_my_commands(self, commands: Any) -> bool:
        del commands
        return True

    def set_webhook(self, url: str, *, secret_token: str) -> bool:
        del url, secret_token
        return True

    def get_webhook_info(self) -> dict[str, Any]:
        return {}

    def delete_webhook(self) -> bool:
        return True

    def get_file(self, file_id: str) -> dict[str, Any]:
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


@override_settings(
    TELEGRAM_BOT_TOKEN='test-bot-token',
    TELEGRAM_BOT_USERNAME='hlvm_test_bot',
)
class FamilyTelegramBaseTestCase(TestCase):
    owner: ClassVar[User]
    viewer: ClassVar[User]
    outsider: ClassVar[User]
    group: ClassVar[Group]
    viewer_conn: ClassVar[TelegramConnection]
    outsider_conn: ClassVar[TelegramConnection]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.owner = User.objects.create_user(
            username='owner_tg',
            email='owner@example.com',
            first_name='Александр',
        )
        cls.viewer = User.objects.create_user(
            username='viewer_tg',
            email='viewer@example.com',
            first_name='Мария',
        )
        cls.outsider = User.objects.create_user(
            username='outsider_tg',
            email='outsider@example.com',
            first_name='Иван',
        )
        cls.group = Group.objects.create(name='Семья')
        cls.owner.groups.add(cls.group)
        cls.viewer.groups.add(cls.group)
        FamilyGroupMembership.objects.create(
            group=cls.group,
            user=cls.owner,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=cls.group,
            user=cls.viewer,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        cls.viewer_conn = TelegramConnection.objects.create(
            user=cls.viewer,
            chat_id=VIEWER_TG_ID,
            telegram_username='viewer_tg',
            is_active=True,
            connected_at=timezone.now(),
        )
        cls.outsider_conn = TelegramConnection.objects.create(
            user=cls.outsider,
            chat_id=OUTSIDER_TG_ID,
            telegram_username='outsider_tg',
            is_active=True,
            connected_at=timezone.now(),
        )

    def setUp(self) -> None:
        super().setUp()
        cache.clear()
        self.container = ApplicationContainer()
        self.bot = _FakeBotClient()
        self.owner_conn = TelegramConnection.objects.create(
            user=self.owner,
            chat_id=OWNER_TG_ID,
            telegram_username='owner_tg',
            is_active=True,
            connected_at=timezone.now(),
        )
        self.family_service = (
            self.container.notifications.family_telegram_chat_service()
        )
        self.family_service.bot_client = self.bot
        self.webhook = TelegramWebhookService(
            connection_repository=self.container.notifications.telegram_connection_repository(),
            callback_event_repository=self.container.notifications.telegram_callback_event_repository(),
            link_service=self.container.notifications.telegram_link_service(),
            notification_service=self.container.notifications.notification_service(),
            bot_client=self.bot,
            command_service=self.container.notifications.telegram_command_service(),
            quick_entry_service=self.container.notifications.telegram_quick_entry_service(),
            receipt_service=self.container.notifications.telegram_receipt_service(),
            family_chat_service=self.family_service,
        )

    def _group_message(
        self,
        text: str,
        *,
        chat_id: int = GROUP_CHAT_ID,
        chat_type: str = 'supergroup',
        chat_title: str = 'Семейный чат',
        from_id: int = OWNER_TG_ID,
        first_name: str = 'Александр',
    ) -> dict[str, Any]:
        return {
            'message': {
                'chat': {
                    'id': chat_id,
                    'type': chat_type,
                    'title': chat_title,
                },
                'from': {
                    'id': from_id,
                    'first_name': first_name,
                },
                'text': text,
            },
        }

    def _group_callback(
        self,
        data: str,
        *,
        callback_id: str = 'cb-1',
        chat_id: int = GROUP_CHAT_ID,
        from_id: int = OWNER_TG_ID,
        first_name: str = 'Александр',
        message_id: int = 10,
    ) -> dict[str, Any]:
        return {
            'callback_query': {
                'id': callback_id,
                'from': {'id': from_id, 'first_name': first_name},
                'data': data,
                'message': {
                    'message_id': message_id,
                    'chat': {
                        'id': chat_id,
                        'type': 'supergroup',
                        'title': 'Семейный чат',
                    },
                },
            },
        }

    def _connect_family_chat(
        self,
        *,
        send_family_alerts: bool = False,
        send_new_login_alerts: bool = False,
    ) -> FamilyTelegramChat:
        return FamilyTelegramChat.objects.create(
            group=self.group,
            chat_id=GROUP_CHAT_ID,
            chat_title='Семейный чат',
            connected_by=self.owner,
            send_family_alerts=send_family_alerts,
            send_new_login_alerts=send_new_login_alerts,
            is_active=True,
        )


class FamilyTelegramBindingAndViewsTest(FamilyTelegramBaseTestCase):
    def test_owner_can_generate_link_and_connect_group(self) -> None:
        raw_token, token_obj, deep_link = self.family_service.create_link_token(
            self.owner,
            self.group,
        )
        self.assertIn(f'startgroup={raw_token}', deep_link)
        self.assertIsNone(token_obj.used_at)

        self.webhook.handle_update(
            self._group_message(
                f'/connect_family {raw_token}',
                from_id=OWNER_TG_ID,
            ),
        )
        family_chat = FamilyTelegramChat.objects.get(group=self.group)
        self.assertEqual(family_chat.chat_id, GROUP_CHAT_ID)
        self.assertEqual(family_chat.chat_title, 'Семейный чат')
        self.assertEqual(family_chat.connected_by_id, self.owner.pk)
        self.assertTrue(family_chat.is_active)

        token_obj.refresh_from_db()
        self.assertIsNotNone(token_obj.used_at)

        reused, _msg = self.family_service.consume_link_token(
            raw_token,
            chat_id=GROUP_CHAT_ID,
            chat_title='Семейный чат',
            from_telegram_id=OWNER_TG_ID,
        )
        self.assertIsNone(reused)

    def test_connect_rejects_expired_token_non_owner_and_private_chat(
        self,
    ) -> None:
        raw_token, token_obj, _ = self.family_service.create_link_token(
            self.owner,
            self.group,
        )
        private_res, _ = self.family_service.consume_link_token(
            raw_token,
            chat_id=OWNER_TG_ID,
            chat_title='',
            from_telegram_id=OWNER_TG_ID,
        )
        self.assertIsNone(private_res)

        viewer_res, _ = self.family_service.consume_link_token(
            raw_token,
            chat_id=GROUP_CHAT_ID,
            chat_title='Семья',
            from_telegram_id=VIEWER_TG_ID,
        )
        self.assertIsNone(viewer_res)

        FamilyTelegramLinkToken.objects.filter(pk=token_obj.pk).update(
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        expired_res, _ = self.family_service.consume_link_token(
            raw_token,
            chat_id=GROUP_CHAT_ID,
            chat_title='Семья',
            from_telegram_id=OWNER_TG_ID,
        )
        self.assertIsNone(expired_res)

    def test_views_allow_owner_and_forbid_viewer_and_outsider(self) -> None:
        link_url = reverse(
            'notifications:telegram_family_link',
            args=[self.group.pk],
        )
        alerts_url = reverse(
            'notifications:telegram_family_alerts',
            args=[self.group.pk],
        )
        disconnect_url = reverse(
            'notifications:telegram_family_disconnect',
            args=[self.group.pk],
        )

        for non_owner in (self.viewer, self.outsider):
            self.client.force_login(non_owner)
            self.assertEqual(self.client.post(link_url).status_code, 403)
            self.assertEqual(self.client.post(alerts_url).status_code, 403)
            self.assertEqual(self.client.post(disconnect_url).status_code, 403)

        self._connect_family_chat(send_family_alerts=False)
        self.client.force_login(self.owner)

        with patch(
            'hasta_la_vista_money.notifications.services.telegram_client.'
            'TelegramBotClient.is_configured',
            return_value=True,
        ):
            resp_link = self.client.post(link_url)
        self.assertEqual(resp_link.status_code, 302)
        resp_link_page = self.client.get(resp_link['Location'])
        self.assertEqual(resp_link_page.status_code, 200)
        self.assertContains(resp_link_page, '/connect_family ')
        resp_link_reload = self.client.get(
            f'{reverse("users:profile", args=[self.owner.pk])}'
            '?tab=notifications',
        )
        self.assertEqual(resp_link_reload.status_code, 200)
        self.assertNotContains(resp_link_reload, '/connect_family ')

        resp_alerts = self.client.post(
            alerts_url,
            {'send_family_alerts': '1'},
        )
        self.assertEqual(resp_alerts.status_code, 302)
        self.assertTrue(
            FamilyTelegramChat.objects.get(
                group=self.group,
            ).send_family_alerts,
        )

        resp_disc = self.client.post(disconnect_url)
        self.assertEqual(resp_disc.status_code, 302)
        self.assertFalse(
            FamilyTelegramChat.objects.filter(group=self.group).exists(),
        )

    def test_rebind_to_new_chat_resets_send_new_login_alerts(self) -> None:
        family_chat = self._connect_family_chat(
            send_family_alerts=True,
            send_new_login_alerts=True,
        )
        raw_token, _token_obj, _deep_link = (
            self.family_service.create_link_token(self.owner, self.group)
        )

        linked, _reply = self.family_service.consume_link_token(
            raw_token,
            chat_id=NEW_GROUP_CHAT_ID,
            chat_title='Новый семейный чат',
            from_telegram_id=OWNER_TG_ID,
        )

        self.assertIsNotNone(linked)
        family_chat.refresh_from_db()
        self.assertEqual(family_chat.chat_id, NEW_GROUP_CHAT_ID)
        self.assertFalse(family_chat.send_new_login_alerts)
        self.assertTrue(family_chat.send_family_alerts)

    def test_toggle_alerts_rejects_invalid_post_without_changes(self) -> None:
        family_chat = self._connect_family_chat(
            send_family_alerts=True,
            send_new_login_alerts=True,
        )
        self.client.force_login(self.owner)
        alerts_url = reverse(
            'notifications:telegram_family_alerts',
            args=[self.group.pk],
        )

        for payload in (
            {},
            {'send_family_alerts': 'maybe'},
            {'send_new_login_alerts': '2'},
            {'send_family_alerts': ''},
            {'send_new_login_alerts': ''},
        ):
            response = self.client.post(alerts_url, payload)
            self.assertEqual(response.status_code, 302)
            family_chat.refresh_from_db()
            self.assertTrue(family_chat.send_family_alerts)
            self.assertTrue(family_chat.send_new_login_alerts)

    def test_disconnect_command_only_for_owner(self) -> None:
        self._connect_family_chat()
        self.webhook.handle_update(
            self._group_message(
                '/disconnect_family',
                from_id=VIEWER_TG_ID,
            ),
        )
        self.assertTrue(
            FamilyTelegramChat.objects.filter(group=self.group).exists(),
        )
        self.webhook.handle_update(
            self._group_message(
                '/disconnect_family',
                from_id=OWNER_TG_ID,
            ),
        )
        self.assertFalse(
            FamilyTelegramChat.objects.filter(group=self.group).exists(),
        )

    def test_link_generate_returns_403_for_non_owner_when_unconfigured(
        self,
    ) -> None:
        link_url = reverse(
            'notifications:telegram_family_link',
            args=[self.group.pk],
        )
        self.client.force_login(self.viewer)
        with patch(
            'hasta_la_vista_money.notifications.services.telegram_client.'
            'TelegramBotClient.is_configured',
            return_value=False,
        ):
            resp = self.client.post(link_url)
        self.assertEqual(resp.status_code, 403)


class FamilyOverlappingGroupsAlertsTest(FamilyTelegramBaseTestCase):
    def test_overlapping_groups_send_alert_only_to_matching_chat(
        self,
    ) -> None:
        family_chat = self._connect_family_chat(send_family_alerts=True)
        other_group = Group.objects.create(name='Вторая семья')
        for user in (self.owner, self.outsider):
            user.groups.add(other_group)
            FamilyGroupMembership.objects.create(
                group=other_group,
                user=user,
                role=FamilyGroupMembership.Role.OWNER,
            )
        other_chat = FamilyTelegramChat.objects.create(
            group=other_group,
            chat_id=-1007770001110,
            chat_title='Вторая семья',
            connected_by=self.owner,
            send_family_alerts=True,
            is_active=True,
        )
        current_month = timezone.localdate().replace(day=1)
        for group in (self.group, other_group):
            Budget.objects.create(
                group=group,
                period=current_month,
                amount_limit=Decimal('1000.00'),
                currency='RUB',
                alert_threshold=80,
            )
        for owner, amount in (
            (self.owner, '100.00'),
            (self.viewer, '1000.00'),
            (self.outsider, '500.00'),
        ):
            account = Account.objects.create(
                user=owner,
                name_account=f'{owner.username} RUB',
                balance=Decimal('10000.00'),
                currency='RUB',
                type_account=constants.ACCOUNT_TYPE_DEBIT,
            )
            category = Category.objects.create(
                user=owner,
                name=f'{owner.username} food',
                type=TransactionType.EXPENSE,
            )
            Transaction.objects.create(
                user=owner,
                account=account,
                category=category,
                type=TransactionType.EXPENSE,
                amount=Decimal(amount),
                date=timezone.now(),
            )
        NotificationPreference.objects.update_or_create(
            user=self.owner,
            defaults={
                'include_family_critical': True,
                'notify_budget': True,
            },
        )
        evaluator = (
            self.container.notifications.notification_evaluation_service()
        )
        evaluator.evaluate_user(
            self.owner,
            kinds=[Notification.Kind.BUDGET_LIMIT],
        )
        notifications = list(
            Notification.objects.filter(
                user=self.owner,
                kind=Notification.Kind.BUDGET_LIMIT,
                payload__is_family=True,
            ),
        )
        self.assertEqual(len(notifications), 1)
        self.assertEqual(
            notifications[0].payload['group_id'],
            self.group.pk,
        )
        self.assertEqual(
            notifications[0].payload['family_member_ids'],
            sorted([self.owner.pk, self.viewer.pk]),
        )

        sent = self.family_service.dispatch_family_alerts()

        self.assertEqual(sent, 1)
        self.assertEqual(len(self.bot.sent), 1)
        self.assertEqual(
            self.bot.sent[0]['chat_id'],
            family_chat.chat_id,
        )
        self.assertFalse(
            FamilyTelegramAlertLog.objects.filter(
                family_chat=other_chat,
            ).exists(),
        )


class FamilyTelegramCommandsAndAuthTest(FamilyTelegramBaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.family_chat = self._connect_family_chat()
        self.owner_account = Account.objects.create(
            user=self.owner,
            name_account='Сбер Александр',
            balance=Decimal('10000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        self.viewer_account = Account.objects.create(
            user=self.viewer,
            name_account='Тинькофф Мария',
            balance=Decimal('5000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        self.owner_cat = Category.objects.create(
            user=self.owner,
            name='Продукты',
            type=TransactionType.EXPENSE,
        )
        self.viewer_cat = Category.objects.create(
            user=self.viewer,
            name='Кофе',
            type=TransactionType.EXPENSE,
        )

    def test_plain_text_ignored_in_group_chat(self) -> None:
        self.webhook.handle_update(
            self._group_message('привет, как дела?', from_id=OWNER_TG_ID),
        )
        self.webhook.handle_update(
            self._group_message('кофе 350', from_id=OWNER_TG_ID),
        )
        self.assertEqual(self.bot.sent, [])
        self.assertEqual(Transaction.objects.count(), 0)

    def test_add_uses_author_account_and_protects_callbacks(self) -> None:
        self.webhook.handle_update(
            self._group_message(
                '/add продукты 2400',
                from_id=OWNER_TG_ID,
                first_name='Александр',
            ),
        )
        tx = Transaction.objects.get()
        self.assertEqual(tx.user_id, self.owner.pk)
        self.assertEqual(tx.account_id, self.owner_account.pk)
        self.assertIn('Александр', self.bot.sent[-1]['text'])

        # Another member tries to delete owner's transaction
        self.webhook.handle_update(
            self._group_callback(
                f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_DEL}{tx.pk}',
                callback_id='cb-viewer-del',
                from_id=VIEWER_TG_ID,
            ),
        )
        self.assertTrue(Transaction.objects.filter(pk=tx.pk).exists())
        self.assertIn('не найдена', self.bot.answers[-1]['text'].lower())

        # Owner deletes their own transaction
        self.webhook.handle_update(
            self._group_callback(
                f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_DEL}{tx.pk}',
                callback_id='cb-owner-del',
                from_id=OWNER_TG_ID,
            ),
        )
        self.assertFalse(Transaction.objects.filter(pk=tx.pk).exists())

    def test_removed_member_immediately_loses_access(self) -> None:
        FamilyGroupMembership.objects.filter(
            group=self.group,
            user=self.viewer,
        ).delete()
        self.webhook.handle_update(
            self._group_message('/balance', from_id=VIEWER_TG_ID),
        )
        self.assertIn('нет доступа', self.bot.sent[-1]['text'].lower())

        self.webhook.handle_update(
            self._group_message('/add кофе 300', from_id=VIEWER_TG_ID),
        )
        self.assertEqual(Transaction.objects.count(), 0)

    def test_readonly_commands_use_group_scope_without_toggle_markup(
        self,
    ) -> None:
        Budget.objects.create(
            user=self.owner,
            period=timezone.localdate().replace(day=1),
            currency='RUB',
            amount_limit=Decimal('20000.00'),
        )
        for cmd in ('/balance', '/upcoming', '/budget', '/month', '/help'):
            self.webhook.handle_update(
                self._group_message(cmd, from_id=OWNER_TG_ID),
            )
            self.assertIsNone(self.bot.sent[-1]['reply_markup'])
        self.assertIn('Сбер Александр', self.bot.sent[0]['text'])
        self.assertIn('Тинькофф Мария', self.bot.sent[0]['text'])

    def test_personal_notification_callback_rejected_in_group(self) -> None:
        self.webhook.handle_update(
            self._group_callback(
                f'{constants.TELEGRAM_CALLBACK_PREFIX_READ}1',
                callback_id='cb-notif-group',
                from_id=OWNER_TG_ID,
            ),
        )
        self.assertIn('недоступно', self.bot.answers[-1]['text'].lower())

    def test_group_tx_edit_callbacks_preserve_author_label(self) -> None:
        alt_account = Account.objects.create(
            user=self.owner,
            name_account='Наличные',
            balance=Decimal('3000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_CASH,
        )
        alt_cat = Category.objects.create(
            user=self.owner,
            name='Кафе',
            type=TransactionType.EXPENSE,
        )
        self.webhook.handle_update(
            self._group_message(
                '/add продукты 500',
                from_id=OWNER_TG_ID,
                first_name='Александр',
            ),
        )
        tx = Transaction.objects.get()

        self.webhook.handle_update(
            self._group_callback(
                f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_SETCAT}'
                f'{tx.pk}:{alt_cat.pk}',
                callback_id='cb-setcat',
                from_id=OWNER_TG_ID,
                first_name='Александр',
            ),
        )
        self.assertIn(
            '✅ <b>Александр</b> записал:',
            self.bot.edited[-1]['text'],
        )

        self.webhook.handle_update(
            self._group_callback(
                f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_SETACC}'
                f'{tx.pk}:{alt_account.pk}',
                callback_id='cb-setacc',
                from_id=OWNER_TG_ID,
                first_name='Александр',
            ),
        )
        self.assertIn(
            '✅ <b>Александр</b> записал:',
            self.bot.edited[-1]['text'],
        )

        self.webhook.handle_update(
            self._group_callback(
                f'{constants.TELEGRAM_CALLBACK_PREFIX_TX_BACK}{tx.pk}',
                callback_id='cb-back',
                from_id=OWNER_TG_ID,
                first_name='Александр',
            ),
        )
        self.assertIn(
            '✅ <b>Александр</b> записал:',
            self.bot.edited[-1]['text'],
        )


class FamilyTelegramAlertsAndMigrationTest(FamilyTelegramBaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.family_chat = self._connect_family_chat(send_family_alerts=True)

    def _create_notification(
        self,
        user: User,
        *,
        kind: str,
        dedup_key: str,
        is_family: bool,
        is_critical: bool,
        member_ids: list[int] | None = None,
    ) -> Notification:
        payload: dict[str, Any] = {
            'is_family': is_family,
            'is_critical': is_critical,
        }
        if member_ids is not None:
            payload['family_member_ids'] = member_ids
        return Notification.objects.create(
            user=user,
            kind=kind,
            severity=(
                Notification.Severity.DANGER
                if is_critical
                else Notification.Severity.WARNING
            ),
            status=Notification.Status.ACTIVE,
            dedup_key=dedup_key,
            title=f'Title {kind}',
            message=f'Message {kind}',
            payload=payload,
        )

    def test_family_alerts_deduplicated_and_personal_never_sent(self) -> None:
        members = [self.owner.pk, self.viewer.pk]
        # Same family alert created for BOTH members -> must be sent ONCE
        self._create_notification(
            self.owner,
            kind=Notification.Kind.BUDGET_LIMIT,
            dedup_key='family:budget_limit:overall:RUB:2026-12',
            is_family=True,
            is_critical=True,
            member_ids=members,
        )
        self._create_notification(
            self.viewer,
            kind=Notification.Kind.BUDGET_LIMIT,
            dedup_key='family:budget_limit:overall:RUB:2026-12',
            is_family=True,
            is_critical=True,
            member_ids=members,
        )
        self._create_notification(
            self.owner,
            kind=Notification.Kind.CASHFLOW_GAP,
            dedup_key='family:cashflow_gap:RUB',
            is_family=True,
            is_critical=True,
            member_ids=members,
        )
        # Personal / forbidden notifications -> NEVER sent
        self._create_notification(
            self.owner,
            kind=Notification.Kind.LOW_BALANCE,
            dedup_key='low_balance:1',
            is_family=False,
            is_critical=True,
        )
        self._create_notification(
            self.owner,
            kind=Notification.Kind.RECEIPT_ERROR,
            dedup_key='receipt_error:1',
            is_family=False,
            is_critical=True,
        )
        self._create_notification(
            self.owner,
            kind=Notification.Kind.STATEMENT_ISSUE,
            dedup_key='statement_issue:1',
            is_family=False,
            is_critical=True,
        )
        # Alert from a DIFFERENT group -> NEVER sent
        self._create_notification(
            self.owner,
            kind=Notification.Kind.BUDGET_LIMIT,
            dedup_key='family:budget_limit:other-group',
            is_family=True,
            is_critical=True,
            member_ids=[self.owner.pk, self.outsider.pk],
        )

        sent = self.family_service.dispatch_family_alerts()
        self.assertEqual(sent, 2)
        self.assertEqual(len(self.bot.sent), 2)
        self.assertEqual(
            FamilyTelegramAlertLog.objects.filter(
                family_chat=self.family_chat,
            ).count(),
            2,
        )
        # Second run sends nothing
        self.assertEqual(self.family_service.dispatch_family_alerts(), 0)

    def test_chat_migration_via_webhook_and_api_retry(self) -> None:
        self.webhook.handle_update(
            {
                'message': {
                    'chat': {'id': GROUP_CHAT_ID, 'type': 'group'},
                    'migrate_to_chat_id': NEW_GROUP_CHAT_ID,
                },
            },
        )
        self.family_chat.refresh_from_db()
        self.assertEqual(self.family_chat.chat_id, NEW_GROUP_CHAT_ID)

        migrated_back = -1005556667778
        self._create_notification(
            self.owner,
            kind=Notification.Kind.CASHFLOW_GAP,
            dedup_key='family:cashflow_gap:USD',
            is_family=True,
            is_critical=True,
            member_ids=[self.owner.pk, self.viewer.pk],
        )
        self.bot.send_side_effects.append(
            TelegramBotAPIError(
                'group chat was upgraded to a supergroup chat',
                status_code=400,
                migrate_to_chat_id=migrated_back,
            ),
        )
        sent = self.family_service.dispatch_family_alerts()
        self.assertEqual(sent, 1)
        self.family_chat.refresh_from_db()
        self.assertEqual(self.family_chat.chat_id, migrated_back)

    def test_forbidden_error_deactivates_family_chat(self) -> None:
        self._create_notification(
            self.owner,
            kind=Notification.Kind.CASHFLOW_GAP,
            dedup_key='family:cashflow_gap:EUR',
            is_family=True,
            is_critical=True,
            member_ids=[self.owner.pk, self.viewer.pk],
        )
        self.bot.send_side_effects.append(
            TelegramBotAPIError(
                'Forbidden: bot was kicked from the group chat',
                status_code=403,
                is_permanent_blocked=True,
            ),
        )
        sent = self.family_service.dispatch_family_alerts()
        self.assertEqual(sent, 0)
        self.family_chat.refresh_from_db()
        self.assertFalse(self.family_chat.is_active)

    def test_password_reset_channel_never_sends_to_group_chat(self) -> None:
        self.owner_conn.chat_id = GROUP_CHAT_ID
        self.owner_conn.save(update_fields=['chat_id'])
        channel = self.container.notifications.telegram_password_reset_channel()
        channel._bot_client = self.bot
        with override_settings(BASE_URL='https://example.com'):
            ok = channel.send_reset_link(
                user=self.owner,
                reset_url='https://example.com/reset/abc',
            )
        self.assertFalse(ok)
        self.assertEqual(self.bot.sent, [])

    def test_overlapping_groups_do_not_leak_subset_alert(self) -> None:
        larger_group = Group.objects.create(name='Большая семья')
        for member, role in (
            (self.owner, FamilyGroupMembership.Role.OWNER),
            (self.viewer, FamilyGroupMembership.Role.VIEWER),
            (self.outsider, FamilyGroupMembership.Role.VIEWER),
        ):
            member.groups.add(larger_group)
            FamilyGroupMembership.objects.create(
                group=larger_group,
                user=member,
                role=role,
            )
        larger_chat = FamilyTelegramChat.objects.create(
            group=larger_group,
            chat_id=-1007778889990,
            chat_title='Большая семья',
            connected_by=self.owner,
            send_family_alerts=True,
            is_active=True,
        )
        self._create_notification(
            self.owner,
            kind=Notification.Kind.BUDGET_LIMIT,
            dedup_key='family:budget_limit:subset-only',
            is_family=True,
            is_critical=True,
            member_ids=[self.owner.pk, self.viewer.pk],
        )

        sent = self.family_service.dispatch_family_alerts()
        self.assertEqual(sent, 1)
        self.assertEqual(len(self.bot.sent), 1)
        self.assertEqual(self.bot.sent[0]['chat_id'], self.family_chat.chat_id)
        self.assertFalse(
            FamilyTelegramAlertLog.objects.filter(
                family_chat=larger_chat,
            ).exists(),
        )

    def test_retryable_error_releases_alert_log_for_next_dispatch(
        self,
    ) -> None:
        self._create_notification(
            self.owner,
            kind=Notification.Kind.CASHFLOW_GAP,
            dedup_key='family:cashflow_gap:retryable',
            is_family=True,
            is_critical=True,
            member_ids=[self.owner.pk, self.viewer.pk],
        )
        self.bot.send_side_effects.append(
            TelegramBotAPIError(
                'Too Many Requests',
                status_code=429,
                retryable=True,
            ),
        )
        self.assertEqual(self.family_service.dispatch_family_alerts(), 0)
        self.assertFalse(
            FamilyTelegramAlertLog.objects.filter(
                family_chat=self.family_chat,
                dedup_key='family:cashflow_gap:retryable:occ:1',
            ).exists(),
        )
        self.assertEqual(self.family_service.dispatch_family_alerts(), 1)
        self.assertEqual(len(self.bot.sent), 1)

    def test_new_login_retryable_error_logs_warning_and_releases_log(
        self,
    ) -> None:
        FamilyTelegramChat.objects.filter(pk=self.family_chat.pk).update(
            send_new_login_alerts=True,
        )
        self.bot.send_side_effects.append(
            TelegramBotAPIError(
                'Too Many Requests',
                status_code=429,
                retryable=True,
            ),
        )

        with capture_logs() as cap_logs:
            sent = self.family_service.send_new_login_alerts(
                self.owner,
                text='Новый вход',
                dedup_key='new_login:retryable-test',
            )

        self.assertEqual(sent, 0)
        self.assertFalse(
            FamilyTelegramAlertLog.objects.filter(
                family_chat=self.family_chat,
                dedup_key='new_login:retryable-test',
            ).exists(),
        )
        warnings = [
            entry
            for entry in cap_logs
            if entry.get('event') == 'new_login_family_telegram_delivery_failed'
        ]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0].get('log_level'), 'warning')
        self.assertTrue(warnings[0].get('retryable'))
        self.assertIn('Too Many Requests', str(warnings[0].get('error')))

    def test_connect_family_escapes_group_name_and_missing_token_hint(
        self,
    ) -> None:
        html_group = Group.objects.create(name='Иван & <Мария>')
        FamilyGroupMembership.objects.create(
            group=html_group,
            user=self.owner,
            role=FamilyGroupMembership.Role.OWNER,
        )
        raw_token, _token_obj, _deep_link = (
            self.family_service.create_link_token(
                self.owner,
                html_group,
            )
        )
        _chat, missing_reply = self.family_service.consume_link_token(
            '',
            chat_id=-1005554443332,
            chat_title='HTML Group',
            from_telegram_id=OWNER_TG_ID,
        )
        self.assertIn('&lt;токен&gt;', missing_reply)
        self.assertNotIn('<токен>', missing_reply)

        linked, reply = self.family_service.consume_link_token(
            raw_token,
            chat_id=-1005554443332,
            chat_title='HTML Group',
            from_telegram_id=OWNER_TG_ID,
        )
        self.assertIsNotNone(linked)
        self.assertIn('Иван &amp; &lt;Мария&gt;', reply)
        self.assertNotIn('Иван & <Мария>', reply)

    def test_alert_dedup_includes_occurrence_version_and_fails_stale_pending(
        self,
    ) -> None:
        notif = self._create_notification(
            self.owner,
            kind=Notification.Kind.CASHFLOW_GAP,
            dedup_key='family:cashflow_gap:occ-test',
            is_family=True,
            is_critical=True,
            member_ids=[self.owner.pk, self.viewer.pk],
        )
        self.assertEqual(self.family_service.dispatch_family_alerts(), 1)
        self.assertEqual(self.family_service.dispatch_family_alerts(), 0)

        notif.occurrence_version = 2
        notif.save(update_fields=['occurrence_version'])
        self.assertEqual(self.family_service.dispatch_family_alerts(), 1)
        self.assertTrue(
            FamilyTelegramAlertLog.objects.filter(
                family_chat=self.family_chat,
                dedup_key='family:cashflow_gap:occ-test:occ:1',
            ).exists(),
        )
        self.assertTrue(
            FamilyTelegramAlertLog.objects.filter(
                family_chat=self.family_chat,
                dedup_key='family:cashflow_gap:occ-test:occ:2',
            ).exists(),
        )

        stale = FamilyTelegramAlertLog.objects.create(
            family_chat=self.family_chat,
            dedup_key='family:cashflow_gap:stale:occ:1',
            kind=Notification.Kind.CASHFLOW_GAP,
            status=NotificationDeliveryLog.Status.PENDING,
        )
        stale_time = timezone.now() - timedelta(
            minutes=constants.NOTIFICATION_DELIVERY_PENDING_LEASE_MINUTES + 5,
        )
        FamilyTelegramAlertLog.objects.filter(pk=stale.pk).update(
            created_at=stale_time,
        )
        self.family_service.dispatch_family_alerts()
        stale.refresh_from_db()
        self.assertEqual(stale.status, NotificationDeliveryLog.Status.FAILED)
        self.assertEqual(
            stale.error_message,
            constants.NOTIFICATION_STALE_PENDING_ERROR,
        )

    def test_evaluation_generates_family_alert_when_send_family_alerts_enabled(
        self,
    ) -> None:
        NotificationPreference.objects.update_or_create(
            user=self.owner,
            defaults={
                'include_family_critical': False,
                'notify_budget': True,
            },
        )
        NotificationPreference.objects.update_or_create(
            user=self.viewer,
            defaults={
                'include_family_critical': False,
                'notify_budget': True,
            },
        )
        acc = Account.objects.create(
            user=self.owner,
            name_account='Owner RUB',
            balance=Decimal('10000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
        )
        cat = Category.objects.create(
            user=self.owner,
            name='Family Food',
            type=TransactionType.EXPENSE,
        )
        current_month = timezone.localdate().replace(day=1)
        Budget.objects.create(
            user=self.owner,
            category=cat,
            period=current_month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
            alert_threshold=80,
        )
        Transaction.objects.create(
            user=self.owner,
            account=acc,
            category=cat,
            type=TransactionType.EXPENSE,
            amount=Decimal('1200.00'),
            date=timezone.now(),
        )
        container = ApplicationContainer()
        evaluator = container.notifications.notification_evaluation_service()
        evaluator.evaluate_user(
            self.owner,
            kinds=[Notification.Kind.BUDGET_LIMIT],
        )
        self.assertTrue(
            Notification.objects.filter(
                user=self.owner,
                kind=Notification.Kind.BUDGET_LIMIT,
                payload__is_family=True,
                payload__is_critical=True,
            ).exists(),
        )

    @override_settings(TELEGRAM_BOT_USERNAME='MyFinanceBot')
    def test_group_command_ignores_other_bot_username(self) -> None:
        self.webhook.handle_update(
            {
                'message': {
                    'chat': {
                        'id': self.family_chat.chat_id,
                        'type': 'supergroup',
                        'title': 'Семья',
                    },
                    'from': {'id': OWNER_TG_ID},
                    'text': '/balance@OtherBot',
                },
            },
        )
        self.assertEqual(len(self.bot.sent), 0)

        self.webhook.handle_update(
            {
                'message': {
                    'chat': {
                        'id': self.family_chat.chat_id,
                        'type': 'supergroup',
                        'title': 'Семья',
                    },
                    'from': {'id': OWNER_TG_ID},
                    'text': '/balance@myfinancebot',
                },
            },
        )
        self.assertEqual(len(self.bot.sent), 1)

    def test_safe_send_retries_on_migrate_to_chat_id(self) -> None:
        self.bot.send_side_effects.append(
            TelegramBotAPIError(
                'Group migrated',
                status_code=400,
                migrate_to_chat_id=NEW_GROUP_CHAT_ID,
            ),
        )
        self.webhook._safe_send(
            self.family_chat.chat_id,
            'hello',
        )
        self.family_chat.refresh_from_db()
        self.assertEqual(self.family_chat.chat_id, NEW_GROUP_CHAT_ID)
        self.assertEqual(len(self.bot.sent), 1)
        self.assertEqual(self.bot.sent[0]['chat_id'], NEW_GROUP_CHAT_ID)

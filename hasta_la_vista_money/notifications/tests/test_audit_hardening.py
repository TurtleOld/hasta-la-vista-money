from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, cast
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import Group
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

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
from hasta_la_vista_money.notifications.repositories import (
    NotificationDeliveryLogRepository,
)
from hasta_la_vista_money.notifications.services import (
    NotificationDispatchService,
    NotificationEvaluationService,
)
from hasta_la_vista_money.notifications.services.rules import (
    RecurringOperationRule,
)
from hasta_la_vista_money.notifications.services.telegram_webhook_service import (  # noqa: E501
    TelegramWebhookService,
)
from hasta_la_vista_money.notifications.types import (
    DailyDigestPayload,
    DeliveryResult,
    WeeklySummaryPayload,
)
from hasta_la_vista_money.recurring.models import (
    FrequencyUnit,
    RecurringOperation,
    RecurringOperationStatus,
    RollRule,
    StopRule,
)
from hasta_la_vista_money.transactions.models import Category, TransactionType
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import (
    FamilyGroupMembership,
    User,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.protocols import (
        ObligationRuleProtocol,
    )


class _RecordingChannel:
    def __init__(
        self,
        channel_name: str,
        *,
        on_instant: Any = None,
        on_digest: Any = None,
    ) -> None:
        self.channel_name = channel_name
        self.on_instant = on_instant
        self.on_digest = on_digest
        self.instant_calls: list[dict[str, Any]] = []
        self.digest_calls: list[DailyDigestPayload] = []
        self.weekly_calls: list[WeeklySummaryPayload] = []

    def is_configured(self) -> bool:
        return True

    def is_enabled_for(
        self,
        user: Any,
        preference: NotificationPreference,
    ) -> bool:
        del user
        if self.channel_name == NotificationDeliveryLog.Channel.EMAIL:
            return preference.email_enabled
        return preference.telegram_enabled

    def send_instant(
        self,
        user: Any,
        preference: NotificationPreference,
        notification: Notification,
        *,
        text: str,
        action_url: str,
        hide_amounts: bool,
    ) -> DeliveryResult:
        del user, preference
        self.instant_calls.append(
            {
                'notification_id': notification.pk,
                'text': text,
                'action_url': action_url,
                'hide_amounts': hide_amounts,
            },
        )
        if self.on_instant is not None:
            self.on_instant()
        return DeliveryResult(status=NotificationDeliveryLog.Status.SENT)

    def send_daily_digest(
        self,
        user: Any,
        preference: NotificationPreference,
        digest: DailyDigestPayload,
    ) -> DeliveryResult:
        del user, preference
        self.digest_calls.append(digest)
        if self.on_digest is not None:
            self.on_digest()
        return DeliveryResult(status=NotificationDeliveryLog.Status.SENT)

    def send_weekly_summary(
        self,
        user: Any,
        preference: NotificationPreference,
        summary: WeeklySummaryPayload,
    ) -> DeliveryResult:
        del user, preference
        self.weekly_calls.append(summary)
        return DeliveryResult(status=NotificationDeliveryLog.Status.SENT)


class FamilyAccessActionHardeningTest(TestCase):
    user: ClassVar[User]
    relative: ClassVar[User]
    group: ClassVar[Group]
    membership_user: ClassVar[FamilyGroupMembership]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create(username='owner-audit')
        cls.relative = UserFactory.create(username='relative-audit')
        cls.group = Group.objects.create(name='Audit Family')
        cls.membership_user = FamilyGroupMembership.objects.create(
            user=cls.user,
            group=cls.group,
        )

    def setUp(self) -> None:
        self.membership_relative = FamilyGroupMembership.objects.create(
            user=self.relative,
            group=self.group,
        )
        self.notification = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.CASHFLOW_GAP,
            severity=Notification.Severity.DANGER,
            dedup_key='family:cashflow_gap:RUB',
            title='Кассовый разрыв',
            message='Не хватает 5000.00 RUB',
            masked_message='Не хватает средств',
            payload={
                'is_family': True,
                'is_critical': True,
                'family_member_ids': [self.user.pk, self.relative.pk],
            },
        )
        self.client.force_login(self.user)

    def test_web_actions_return_404_when_family_access_revoked(self) -> None:
        self.membership_relative.delete()
        for url_name in (
            'notifications:mark_read',
            'notifications:snooze',
            'notifications:dismiss',
        ):
            response = self.client.post(
                reverse(url_name, args=[self.notification.pk]),
            )
            self.assertEqual(response.status_code, 404)
        self.notification.refresh_from_db()
        self.assertEqual(self.notification.status, Notification.Status.ACTIVE)

    def test_web_actions_succeed_with_active_family_access(self) -> None:
        response = self.client.post(
            reverse('notifications:mark_read', args=[self.notification.pk]),
        )
        self.assertEqual(response.status_code, 302)
        self.notification.refresh_from_db()
        self.assertEqual(self.notification.status, Notification.Status.READ)

    def test_telegram_callback_refuses_when_family_access_revoked(self) -> None:
        container = ApplicationContainer()
        TelegramConnection.objects.create(
            user=self.user,
            chat_id=990011,
            is_active=True,
        )
        bot_client = MagicMock()
        webhook_service = TelegramWebhookService(
            connection_repository=container.notifications.telegram_connection_repository(),
            callback_event_repository=container.notifications.telegram_callback_event_repository(),
            link_service=container.notifications.telegram_link_service(),
            notification_service=container.notifications.notification_service(),
            bot_client=bot_client,
        )
        self.membership_relative.delete()

        webhook_service.handle_update(
            {
                'callback_query': {
                    'id': 'cb-family-revoked-1',
                    'from': {'id': 990011},
                    'data': f'notif:read:{self.notification.pk}',
                    'message': {
                        'message_id': 77,
                        'chat': {'id': 990011, 'type': 'private'},
                    },
                },
            },
        )

        self.notification.refresh_from_db()
        self.assertEqual(self.notification.status, Notification.Status.ACTIVE)
        bot_client.edit_message_reply_markup.assert_not_called()
        bot_client.answer_callback_query.assert_called_once()


class DispatchFreshStateAndOccurrenceTest(TestCase):
    user: ClassVar[User]
    preference: ClassVar[NotificationPreference]
    now: ClassVar[datetime]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create(
            username='dispatch-audit',
            email='dispatch-audit@example.com',
        )
        cls.preference = NotificationPreference.objects.create(
            user=cls.user,
            email_enabled=True,
            telegram_enabled=True,
            quiet_hours_enabled=False,
            daily_digest_enabled=True,
            daily_digest_hour=10,
            weekly_summary_enabled=False,
            hide_amounts_external=False,
        )
        cls.now = datetime(2026, 12, 20, 7, 0, tzinfo=UTC)

    def setUp(self) -> None:
        self.container = ApplicationContainer()

    def _build_dispatch_service(
        self,
        channels: list[_RecordingChannel],
    ) -> NotificationDispatchService:
        return NotificationDispatchService(
            notification_repository=self.container.notifications.notification_repository(),
            preference_repository=self.container.notifications.preference_repository(),
            delivery_log_repository=self.container.notifications.delivery_log_repository(),
            summary_repository=self.container.notifications.summary_repository(),
            spending_repository=self.container.notifications.spending_repository(),
            obligations_repository=self.container.notifications.obligations_repository(),
            account_service=self.container.core.account_service(),
            channels=channels,
        )

    def test_instant_stops_when_notification_read_between_channels(
        self,
    ) -> None:
        notification = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.BUDGET_LIMIT,
            severity=Notification.Severity.DANGER,
            dedup_key='budget_limit:audit-stop',
            title='Лимит бюджета',
            message='Превышен на 1500.00 RUB',
            masked_message='Лимит превышен',
            payload={'is_critical': True},
        )

        def mark_read_after_first() -> None:
            Notification.objects.filter(pk=notification.pk).update(
                status=Notification.Status.READ,
            )

        email_channel = _RecordingChannel(
            NotificationDeliveryLog.Channel.EMAIL,
            on_instant=mark_read_after_first,
        )
        tg_channel = _RecordingChannel(
            NotificationDeliveryLog.Channel.TELEGRAM,
        )
        service = self._build_dispatch_service([email_channel, tg_channel])

        service.dispatch_for_user(self.user, now=self.now)

        self.assertEqual(len(email_channel.instant_calls), 1)
        self.assertEqual(len(tg_channel.instant_calls), 0)

    def test_instant_and_digest_mask_when_hide_amounts_enabled_mid_dispatch(
        self,
    ) -> None:
        Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.BUDGET_LIMIT,
            severity=Notification.Severity.DANGER,
            dedup_key='budget_limit:audit-mask',
            title='Лимит бюджета',
            message='Превышен на 1500.00 RUB',
            masked_message='Лимит превышен',
            payload={'is_critical': True},
        )

        def enable_masking() -> None:
            NotificationPreference.objects.filter(
                pk=self.preference.pk,
            ).update(hide_amounts_external=True)

        email_channel = _RecordingChannel(
            NotificationDeliveryLog.Channel.EMAIL,
            on_instant=enable_masking,
        )
        tg_channel = _RecordingChannel(
            NotificationDeliveryLog.Channel.TELEGRAM,
        )
        service = self._build_dispatch_service([email_channel, tg_channel])

        service.dispatch_for_user(self.user, now=self.now)

        self.assertEqual(len(email_channel.instant_calls), 1)
        self.assertFalse(email_channel.instant_calls[0]['hide_amounts'])
        self.assertIn('1500.00', email_channel.instant_calls[0]['text'])

        self.assertEqual(len(tg_channel.instant_calls), 1)
        self.assertTrue(tg_channel.instant_calls[0]['hide_amounts'])
        self.assertNotIn('1500.00', tg_channel.instant_calls[0]['text'])
        self.assertEqual(
            tg_channel.instant_calls[0]['text'],
            'Лимит превышен',
        )

        self.assertEqual(len(email_channel.digest_calls), 1)
        self.assertTrue(email_channel.digest_calls[0].hide_amounts)

    def test_reopened_incident_delivers_instant_again(self) -> None:
        notification_service = (
            self.container.notifications.notification_service()
        )
        notification = notification_service.upsert_notification(
            self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.DANGER,
            dedup_key='low_balance:audit-reopen',
            title='Низкий остаток',
            message='Остаток 100.00 RUB',
            masked_message='Низкий остаток',
            payload={'is_critical': True},
            now=self.now,
        )
        self.assertEqual(notification.occurrence_version, 1)

        email_channel = _RecordingChannel(
            NotificationDeliveryLog.Channel.EMAIL,
        )
        service = self._build_dispatch_service([email_channel])
        service.dispatch_for_user(self.user, now=self.now)
        self.assertEqual(len(email_channel.instant_calls), 1)

        notification_service.resolve_by_key(
            self.user,
            'low_balance:audit-reopen',
            now=self.now + timedelta(hours=1),
        )
        reopened = notification_service.upsert_notification(
            self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.DANGER,
            dedup_key='low_balance:audit-reopen',
            title='Низкий остаток',
            message='Остаток 50.00 RUB',
            masked_message='Низкий остаток',
            payload={'is_critical': True},
            now=self.now + timedelta(hours=2),
        )
        self.assertEqual(reopened.occurrence_version, 2)

        service.dispatch_for_user(
            self.user,
            now=self.now + timedelta(hours=2),
        )
        self.assertEqual(len(email_channel.instant_calls), 2)
        self.assertEqual(
            list(
                NotificationDeliveryLog.objects.filter(
                    notification=reopened,
                    channel=NotificationDeliveryLog.Channel.EMAIL,
                    delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
                )
                .order_by('period_key')
                .values_list('period_key', flat=True),
            ),
            ['occ:1', 'occ:2'],
        )

    def test_stale_pending_log_marked_failed_without_retry(self) -> None:
        notification = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.DANGER,
            dedup_key='low_balance:stale-pending',
            title='Низкий остаток',
            message='Остаток 10.00 RUB',
            masked_message='Низкий остаток',
            payload={'is_critical': True},
        )
        stale_log = NotificationDeliveryLog.objects.create(
            user=self.user,
            notification=notification,
            channel=NotificationDeliveryLog.Channel.EMAIL,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
            period_key='occ:1',
            status=NotificationDeliveryLog.Status.PENDING,
        )
        old_time = self.now - timedelta(
            minutes=constants.NOTIFICATION_DELIVERY_PENDING_LEASE_MINUTES + 1,
        )
        NotificationDeliveryLog.objects.filter(pk=stale_log.pk).update(
            updated_at=old_time,
        )

        repo = NotificationDeliveryLogRepository()
        updated = repo.fail_stale_pending(now=self.now)
        self.assertEqual(updated, 1)

        stale_log.refresh_from_db()
        self.assertEqual(
            stale_log.status,
            NotificationDeliveryLog.Status.FAILED,
        )
        self.assertEqual(
            stale_log.error_message,
            constants.NOTIFICATION_STALE_PENDING_ERROR,
        )
        self.assertIsNone(stale_log.next_retry_at)

        self.assertIsNone(
            repo.claim_instant(
                self.user,
                notification,
                NotificationDeliveryLog.Channel.EMAIL,
                now=self.now,
            ),
        )

    def test_mark_finished_does_not_overwrite_stale_pending(self) -> None:
        notification = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.DANGER,
            dedup_key='low_balance:late-finish',
            title='Низкий остаток',
            message='Остаток 10.00 RUB',
            masked_message='Низкий остаток',
            payload={'is_critical': True},
        )
        stale_log = NotificationDeliveryLog.objects.create(
            user=self.user,
            notification=notification,
            channel=NotificationDeliveryLog.Channel.EMAIL,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
            period_key='occ:1',
            status=NotificationDeliveryLog.Status.FAILED,
            error_message=constants.NOTIFICATION_STALE_PENDING_ERROR,
        )
        repo = NotificationDeliveryLogRepository()

        updated = repo.mark_finished(
            stale_log.pk,
            status=NotificationDeliveryLog.Status.FAILED,
            error_message='retryable: late timeout',
        )
        self.assertFalse(updated)
        stale_log.refresh_from_db()
        self.assertEqual(
            stale_log.error_message,
            constants.NOTIFICATION_STALE_PENDING_ERROR,
        )

    def test_post_claim_change_marks_instant_skipped_without_sending(
        self,
    ) -> None:
        notification = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.BUDGET_LIMIT,
            severity=Notification.Severity.DANGER,
            dedup_key='budget_limit:post-claim-skip',
            title='Лимит бюджета',
            message='Превышен на 1500.00 RUB',
            masked_message='Лимит превышен',
            payload={'is_critical': True},
        )
        email_channel = _RecordingChannel(
            NotificationDeliveryLog.Channel.EMAIL,
        )
        service = self._build_dispatch_service([email_channel])
        original_claim = service.delivery_log_repository.claim_instant

        def claim_and_bump_occurrence(
            *args: Any,
            **kwargs: Any,
        ) -> NotificationDeliveryLog | None:
            log = original_claim(*args, **kwargs)
            Notification.objects.filter(pk=notification.pk).update(
                occurrence_version=2,
            )
            return log

        with patch.object(
            service.delivery_log_repository,
            'claim_instant',
            side_effect=claim_and_bump_occurrence,
        ):
            service.dispatch_for_user(self.user, now=self.now)

        self.assertEqual(len(email_channel.instant_calls), 0)
        log = NotificationDeliveryLog.objects.get(
            user=self.user,
            notification=notification,
            channel=NotificationDeliveryLog.Channel.EMAIL,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
            period_key='occ:1',
        )
        self.assertEqual(log.status, NotificationDeliveryLog.Status.SKIPPED)
        self.assertEqual(log.error_message, 'occurrence_changed')


class EvaluationPrepareOutsideAtomicTest(TransactionTestCase):
    def test_ensure_planned_runs_outside_atomic_in_user_pk_order(self) -> None:
        user_a = UserFactory.create(username='eval-order-a')
        user_b = UserFactory.create(username='eval-order-b')
        account_a = Account.objects.create(
            user=user_a,
            name_account='Acc A',
            balance=Decimal('1000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        account_b = Account.objects.create(
            user=user_b,
            name_account='Acc B',
            balance=Decimal('1000.00'),
            currency='RUB',
            type_account=constants.ACCOUNT_TYPE_DEBIT_CARD,
        )
        cat_a = Category.objects.create(
            user=user_a,
            name='Cat A',
            type=TransactionType.EXPENSE,
        )
        cat_b = Category.objects.create(
            user=user_b,
            name='Cat B',
            type=TransactionType.EXPENSE,
        )
        RecurringOperation.objects.create(
            user=user_b,
            type=TransactionType.EXPENSE,
            account=account_b,
            category=cat_b,
            amount=Decimal('500.00'),
            name='Op B',
            start_date=date(2026, 12, 1),
            frequency_unit=FrequencyUnit.MONTHS,
            interval=1,
            roll_rule=RollRule.NONE,
            stop_rule=StopRule.NEVER,
            status=RecurringOperationStatus.ACTIVE,
        )
        RecurringOperation.objects.create(
            user=user_a,
            type=TransactionType.EXPENSE,
            account=account_a,
            category=cat_a,
            amount=Decimal('500.00'),
            name='Op A',
            start_date=date(2026, 12, 1),
            frequency_unit=FrequencyUnit.MONTHS,
            interval=1,
            roll_rule=RollRule.NONE,
            stop_rule=StopRule.NEVER,
            status=RecurringOperationStatus.ACTIVE,
        )

        container = ApplicationContainer()
        obligations_repo = container.notifications.obligations_repository()
        recurring_service = MagicMock()
        observed_calls: list[tuple[int, bool]] = []

        def record_ensure_planned(
            operation: RecurringOperation,
            today: date,
            *,
            end_date: date | None = None,
            horizon_end: date | None = None,
        ) -> None:
            del today, end_date, horizon_end
            observed_calls.append(
                (operation.user_id, connection.in_atomic_block),
            )

        recurring_service.ensure_planned.side_effect = record_ensure_planned
        rule = RecurringOperationRule(obligations_repo, recurring_service)
        pref = NotificationPreference.objects.create(user=user_a)

        rule.prepare(
            [user_b, user_a],
            pref,
            date(2026, 12, 20),
            now=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
        )
        self.assertEqual(
            [uid for uid, _ in observed_calls],
            sorted([user_a.pk, user_b.pk]),
        )

        observed_calls.clear()
        evaluation_service = NotificationEvaluationService(
            container.notifications.notification_service(),
            [cast('ObligationRuleProtocol', rule)],
        )
        with patch.object(
            NotificationEvaluationService,
            '_kind_lock',
        ) as kind_lock:
            evaluation_service.evaluate_user(
                user_a,
                now=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
            )
            kind_lock.assert_called_once_with(
                user_a.pk,
                Notification.Kind.RECURRING_OPERATION,
            )
        self.assertEqual(len(observed_calls), 1)
        self.assertFalse(observed_calls[0][1])


class TelegramTokenRevocationOnDisconnectTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create(username='tg-revoke-audit')
        TelegramConnection.objects.create(
            user=cls.user,
            chat_id=554433,
            is_active=True,
        )
        NotificationPreference.objects.create(
            user=cls.user,
            telegram_enabled=True,
        )

    def setUp(self) -> None:
        self.container = ApplicationContainer()
        self.link_service = self.container.notifications.telegram_link_service()

    def test_disconnect_revokes_unused_tokens(self) -> None:
        raw_token, token_obj, _ = self.link_service.create_link_token(
            self.user,
        )
        self.assertIsNone(token_obj.used_at)

        self.link_service.disconnect(self.user)

        token_obj.refresh_from_db()
        self.assertIsNotNone(token_obj.used_at)
        self.assertIsNone(
            self.link_service.consume_link_token(
                raw_token,
                chat_id=554433,
            ),
        )

    def test_stop_by_chat_id_revokes_unused_tokens(self) -> None:
        raw_token, token_obj, _ = self.link_service.create_link_token(
            self.user,
        )
        self.assertIsNone(token_obj.used_at)

        stopped = self.link_service.stop_by_chat_id(554433)
        self.assertTrue(stopped)

        token_obj.refresh_from_db()
        self.assertIsNotNone(token_obj.used_at)
        self.assertEqual(
            TelegramLinkToken.objects.filter(
                user=self.user,
                used_at__isnull=True,
            ).count(),
            0,
        )
        self.assertIsNone(
            self.link_service.consume_link_token(
                raw_token,
                chat_id=554433,
            ),
        )


class ReverseMigration0007Test(TransactionTestCase):
    def test_revert_deduplicates_multiple_occurrences(self) -> None:
        executor = MigrationExecutor(connection)
        latest_targets = executor.loader.graph.leaf_nodes('notifications')
        target_forward = [
            ('notifications', '0007_notification_occurrence_version'),
        ]
        target_reverse = [
            (
                'notifications',
                '0006_notificationdeliverylog_next_retry_at_and_more',
            ),
        ]
        executor.migrate(target_forward)
        user = UserFactory.create(username='mig-0007-reverse')
        notification = Notification.objects.create(
            user=user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.DANGER,
            dedup_key='low_balance:mig-0007',
            title='Низкий остаток',
            message='Остаток 10.00 RUB',
            masked_message='Низкий остаток',
            occurrence_version=2,
            payload={'is_critical': True},
        )
        first = NotificationDeliveryLog.objects.create(
            user=user,
            notification=notification,
            channel=NotificationDeliveryLog.Channel.EMAIL,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
            period_key='occ:1',
            status=NotificationDeliveryLog.Status.SENT,
        )
        second = NotificationDeliveryLog.objects.create(
            user=user,
            notification=notification,
            channel=NotificationDeliveryLog.Channel.EMAIL,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
            period_key='occ:2',
            status=NotificationDeliveryLog.Status.SENT,
        )

        try:
            executor = MigrationExecutor(connection)
            executor.migrate(target_reverse)

            rows = list(
                NotificationDeliveryLog.objects.filter(
                    user=user,
                    notification=notification,
                    channel=NotificationDeliveryLog.Channel.EMAIL,
                    delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
                ).values_list('pk', 'period_key'),
            )
            self.assertEqual(rows, [(second.pk, '')])
            self.assertFalse(
                NotificationDeliveryLog.objects.filter(pk=first.pk).exists(),
            )
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(latest_targets)

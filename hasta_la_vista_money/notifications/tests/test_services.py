from datetime import timedelta
from typing import Any, ClassVar, cast

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationPreference,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User


def _notification_payload(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        'kind': Notification.Kind.LOW_BALANCE,
        'severity': Notification.Severity.WARNING,
        'dedup_key': 'low-balance:1',
        'title': 'Низкий остаток',
        'message': 'На счёте осталось 100 ₽',
        'masked_message': 'На счёте заканчиваются деньги',
        'action_url': '/finance_account/',
        'action_label': 'Открыть счёт',
        'currency': 'RUB',
        'payload': {'account_id': 1},
    }
    values.update(overrides)
    return values


class NotificationServiceTestCase(TestCase):
    user: ClassVar[User]
    other: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()
        cls.other = UserFactory.create()

    def setUp(self) -> None:
        container = ApplicationContainer()
        self.service = container.notifications.notification_service()

    def _create(self, **overrides: Any) -> Notification:
        return cast(
            'Notification',
            self.service.upsert_notification(
                user=self.user,
                **_notification_payload(**overrides),
            ),
        )

    def test_upsert_creates_notification(self) -> None:
        notification = self._create()

        self.assertEqual(notification.status, Notification.Status.ACTIVE)
        self.assertEqual(notification.user, self.user)
        self.assertEqual(notification.kind, Notification.Kind.LOW_BALANCE)
        self.assertEqual(notification.currency, 'RUB')
        self.assertEqual(notification.payload, {'account_id': 1})

    def test_upsert_locks_existing_notification_and_updates_fields(
        self,
    ) -> None:
        notification = self._create()

        with CaptureQueriesContext(connection) as queries:
            self.service.upsert_notification(
                user=self.user,
                **_notification_payload(title='Обновлено'),
            )

        sql = '\n'.join(query['sql'] for query in queries.captured_queries)
        self.assertIn('FOR UPDATE', sql.upper())
        updates = [
            query['sql']
            for query in queries.captured_queries
            if query['sql'].lstrip().upper().startswith('UPDATE')
        ]
        self.assertEqual(len(updates), 1)
        self.assertIn('"status"', updates[0])
        self.assertIn('"title"', updates[0])
        self.assertNotIn('"dedup_key"', updates[0])
        notification.refresh_from_db()
        self.assertEqual(notification.title, 'Обновлено')

    def test_upsert_rejects_external_action_url(self) -> None:
        for action_url in (
            'https://evil.example/phish',
            '//evil.example/phish',
            'javascript:alert(1)',
            '/finance_account/\n',
            '/finance_account/\x7f',
        ):
            with (
                self.subTest(
                    action_url=action_url,
                ),
                self.assertRaises(ValidationError),
            ):
                self.service.upsert_notification(
                    user=self.user,
                    **_notification_payload(
                        dedup_key=f'url-{action_url}',
                        action_url=action_url,
                    ),
                )
        self.assertFalse(
            Notification.objects.filter(user=self.user).exists(),
        )

    def test_upsert_updates_same_dedup_key_without_duplicate(self) -> None:
        first = self._create()

        second = self.service.upsert_notification(
            user=self.user,
            **_notification_payload(
                title='Новый заголовок',
                message='Новый текст',
            ),
        )

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(Notification.objects.count(), 1)
        second.refresh_from_db()
        self.assertEqual(second.title, 'Новый заголовок')
        self.assertEqual(second.message, 'Новый текст')

    def test_upsert_does_not_reopen_dismissed(self) -> None:
        notification = self._create()
        self.service.dismiss(self.user, notification.pk)

        reopened = self._create(title='Инцидент вернулся')

        reopened.refresh_from_db()
        self.assertEqual(reopened.pk, notification.pk)
        self.assertEqual(reopened.status, Notification.Status.DISMISSED)
        self.assertEqual(Notification.objects.count(), 1)

    def test_upsert_reopens_resolved_incident(self) -> None:
        notification = self._create()
        self.service.resolve_by_key(self.user, notification.dedup_key)

        reopened = self._create(title='Инцидент вернулся')

        reopened.refresh_from_db()
        self.assertEqual(reopened.status, Notification.Status.ACTIVE)
        self.assertIsNone(reopened.resolved_at)

    def test_snooze_keeps_status_until_deadline(self) -> None:
        notification = self._create()
        before = timezone.now()

        self.service.snooze(self.user, notification.pk, days=3)

        after = timezone.now()
        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.SNOOZED)
        if notification.snoozed_until is None:
            self.fail('snoozed_until is not set')
        self.assertGreaterEqual(
            notification.snoozed_until,
            before + timedelta(days=3),
        )
        self.assertLessEqual(
            notification.snoozed_until,
            after + timedelta(days=3),
        )

        still_snoozed = self._create(title='Обновление')
        still_snoozed.refresh_from_db()
        self.assertEqual(still_snoozed.status, Notification.Status.SNOOZED)

    def test_upsert_reactivates_expired_snooze(self) -> None:
        notification = self._create()
        self.service.snooze(self.user, notification.pk, days=1)
        notification.snoozed_until = timezone.now() - timedelta(minutes=1)
        notification.save(update_fields=['snoozed_until'])

        refreshed = self._create(title='После окончания паузы')

        refreshed.refresh_from_db()
        self.assertEqual(refreshed.status, Notification.Status.ACTIVE)
        self.assertIsNone(refreshed.snoozed_until)

    def test_snooze_rejects_unsupported_days(self) -> None:
        notification = self._create()

        with self.assertRaises(ValidationError):
            self.service.snooze(self.user, notification.pk, days=5)

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.ACTIVE)

    def test_snooze_rejects_foreign_notification(self) -> None:
        notification = self._create()

        with self.assertRaises(Notification.DoesNotExist):
            self.service.snooze(self.other, notification.pk, days=1)

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.ACTIVE)

    def test_mark_read_sets_status_and_timestamp(self) -> None:
        notification = self._create()

        with CaptureQueriesContext(connection) as queries:
            self.service.mark_read(self.user, notification.pk)

        sql = '\n'.join(query['sql'] for query in queries.captured_queries)
        self.assertIn('FOR UPDATE', sql.upper())
        updates = [
            query['sql']
            for query in queries.captured_queries
            if query['sql'].lstrip().upper().startswith('UPDATE')
        ]
        self.assertEqual(len(updates), 1)
        self.assertNotIn('"title"', updates[0])
        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.READ)
        self.assertIsNotNone(notification.read_at)

    def test_mark_read_rejects_foreign_notification(self) -> None:
        notification = self._create()

        with self.assertRaises(Notification.DoesNotExist):
            self.service.mark_read(self.other, notification.pk)

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.ACTIVE)

    def test_mark_all_read_scopes_to_user_and_active(self) -> None:
        first = self._create(dedup_key='low-balance:1')
        second = self._create(dedup_key='low-balance:2')
        dismissed = self._create(dedup_key='low-balance:3')
        foreign = self.service.upsert_notification(
            user=self.other,
            **_notification_payload(dedup_key='low-balance:4'),
        )
        self.service.dismiss(self.user, dismissed.pk)

        updated = self.service.mark_all_read(self.user)

        self.assertEqual(updated, 2)
        first.refresh_from_db()
        second.refresh_from_db()
        dismissed.refresh_from_db()
        foreign.refresh_from_db()
        self.assertEqual(first.status, Notification.Status.READ)
        self.assertEqual(second.status, Notification.Status.READ)
        self.assertEqual(dismissed.status, Notification.Status.DISMISSED)
        self.assertEqual(foreign.status, Notification.Status.ACTIVE)

    def test_unread_count_counts_only_active(self) -> None:
        active = self._create(dedup_key='low-balance:1')
        read = self._create(dedup_key='low-balance:2')
        snoozed = self._create(dedup_key='low-balance:3')
        dismissed = self._create(dedup_key='low-balance:4')
        resolved = self._create(dedup_key='low-balance:5')
        self._create(dedup_key='low-balance:6')
        self.service.mark_read(self.user, read.pk)
        self.service.snooze(self.user, snoozed.pk, days=1)
        self.service.dismiss(self.user, dismissed.pk)
        self.service.resolve_by_key(self.user, resolved.dedup_key)
        self.service.upsert_notification(
            user=self.other,
            **_notification_payload(dedup_key='low-balance:7'),
        )

        self.assertEqual(self.service.unread_count(self.user), 2)
        self.assertEqual(active.status, Notification.Status.ACTIVE)

    def test_list_for_user_filters(self) -> None:
        active = self._create(dedup_key='k1')
        read = self._create(dedup_key='k2')
        snoozed = self._create(dedup_key='k3')
        dismissed = self._create(dedup_key='k4')
        resolved = self._create(dedup_key='k5')
        foreign = self.service.upsert_notification(
            user=self.other,
            **_notification_payload(dedup_key='k6'),
        )
        self.service.mark_read(self.user, read.pk)
        self.service.snooze(self.user, snoozed.pk, days=1)
        self.service.dismiss(self.user, dismissed.pk)
        self.service.resolve_by_key(self.user, resolved.dedup_key)

        def pks(**kwargs: Any) -> set[int]:
            return set(
                self.service.list_for_user(self.user, **kwargs).values_list(
                    'pk',
                    flat=True,
                ),
            )

        self.assertEqual(pks(filter_name='actual'), {active.pk, read.pk})
        self.assertEqual(pks(filter_name='read'), {read.pk})
        self.assertEqual(pks(filter_name='snoozed'), {snoozed.pk})
        self.assertEqual(
            pks(filter_name='archive'),
            {dismissed.pk, resolved.pk},
        )
        self.assertNotIn(foreign.pk, pks(filter_name='actual'))

    def test_list_for_user_limit_and_expired_snooze(self) -> None:
        notifications = [
            self._create(dedup_key=f'k{index}') for index in range(3)
        ]
        snoozed = self._create(dedup_key='snoozed')
        self.service.snooze(self.user, snoozed.pk, days=1)
        snoozed.snoozed_until = timezone.now() - timedelta(minutes=1)
        snoozed.save(update_fields=['snoozed_until'])

        limited = list(
            self.service.list_for_user(
                self.user,
                filter_name='actual',
                limit=2,
            ),
        )
        self.assertEqual(len(limited), 2)

        actual_pks = set(
            self.service.list_for_user(
                self.user,
                filter_name='actual',
            ).values_list('pk', flat=True),
        )
        self.assertIn(snoozed.pk, actual_pks)
        self.assertTrue({item.pk for item in notifications} <= actual_pks)
        snoozed.refresh_from_db()
        self.assertEqual(snoozed.status, Notification.Status.SNOOZED)

    def test_resolve_missing_closes_only_missing_keys_of_kind(self) -> None:
        remaining = self._create(dedup_key='remaining')
        missing = self._create(dedup_key='missing')
        dismissed = self._create(dedup_key='dismissed')
        self.service.dismiss(self.user, dismissed.pk)
        other_kind = self.service.upsert_notification(
            user=self.user,
            **_notification_payload(
                kind=Notification.Kind.RECEIPT_ERROR,
                dedup_key='other-kind-key',
            ),
        )

        closed = self.service.resolve_missing(
            self.user,
            Notification.Kind.LOW_BALANCE,
            {'remaining'},
        )

        self.assertEqual(closed, 1)
        remaining.refresh_from_db()
        missing.refresh_from_db()
        dismissed.refresh_from_db()
        other_kind.refresh_from_db()
        self.assertEqual(remaining.status, Notification.Status.ACTIVE)
        self.assertEqual(missing.status, Notification.Status.RESOLVED)
        self.assertIsNotNone(missing.resolved_at)
        self.assertEqual(dismissed.status, Notification.Status.DISMISSED)
        self.assertEqual(other_kind.status, Notification.Status.ACTIVE)

    def test_resolve_by_key_keeps_dismissed(self) -> None:
        dismissed = self._create(dedup_key='dismissed')
        self.service.dismiss(self.user, dismissed.pk)

        closed = self.service.resolve_by_key(self.user, dismissed.dedup_key)

        self.assertEqual(closed, 0)
        dismissed.refresh_from_db()
        self.assertEqual(dismissed.status, Notification.Status.DISMISSED)

    def test_get_preferences_creates_once(self) -> None:
        first = self.service.get_preferences(self.user)
        second = self.service.get_preferences(self.user)

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(NotificationPreference.objects.count(), 1)
        self.assertEqual(first.daily_digest_hour, 9)

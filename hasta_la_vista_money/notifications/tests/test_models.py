from datetime import timedelta
from decimal import Decimal
from typing import ClassVar

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationPreference,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User


class NotificationModelTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()

    def test_defaults(self) -> None:
        notification = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='low-balance:1',
            title='Низкий остаток',
            message='На счёте осталось 100 ₽',
        )

        self.assertEqual(notification.status, Notification.Status.ACTIVE)
        self.assertEqual(notification.payload, {})
        self.assertEqual(notification.currency, '')
        self.assertIsNone(notification.read_at)
        self.assertIsNone(notification.resolved_at)
        self.assertIsNone(notification.snoozed_until)

    def test_dedup_key_is_unique_per_user(self) -> None:
        Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='same-key',
            title='Первое',
            message='Текст',
        )

        with self.assertRaises(IntegrityError), transaction.atomic():
            Notification.objects.create(
                user=self.user,
                kind=Notification.Kind.LOW_BALANCE,
                severity=Notification.Severity.WARNING,
                dedup_key='same-key',
                title='Второе',
                message='Текст',
            )

    def test_same_dedup_key_allowed_for_another_user(self) -> None:
        other = UserFactory.create()
        Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='same-key',
            title='Первое',
            message='Текст',
        )

        second = Notification.objects.create(
            user=other,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='same-key',
            title='Второе',
            message='Текст',
        )

        self.assertEqual(second.status, Notification.Status.ACTIVE)

    def test_effective_status_reactivates_expired_snooze(self) -> None:
        now = timezone.now()
        expired = Notification(
            user=self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='expired',
            title='Отложенное',
            message='Текст',
            status=Notification.Status.SNOOZED,
            snoozed_until=now - timedelta(minutes=1),
        )
        active = Notification(
            user=self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='future',
            title='Отложенное',
            message='Текст',
            status=Notification.Status.SNOOZED,
            snoozed_until=now + timedelta(days=1),
        )
        read = Notification(
            user=self.user,
            kind=Notification.Kind.LOW_BALANCE,
            severity=Notification.Severity.WARNING,
            dedup_key='read',
            title='Прочитанное',
            message='Текст',
            status=Notification.Status.READ,
        )

        self.assertEqual(
            expired.effective_status(now),
            Notification.Status.ACTIVE,
        )
        self.assertTrue(expired.is_effectively_active)
        self.assertEqual(
            active.effective_status(now),
            Notification.Status.SNOOZED,
        )
        self.assertFalse(active.is_effectively_active)
        self.assertEqual(read.effective_status(now), Notification.Status.READ)
        self.assertFalse(read.is_effectively_active)


class NotificationPreferenceModelTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()

    def test_defaults(self) -> None:
        preference = NotificationPreference.objects.create(user=self.user)

        self.assertTrue(preference.in_app_enabled)
        self.assertFalse(preference.email_enabled)
        self.assertFalse(preference.telegram_enabled)
        self.assertTrue(preference.daily_digest_enabled)
        self.assertEqual(preference.daily_digest_hour, 9)
        self.assertTrue(preference.quiet_hours_enabled)
        self.assertEqual(preference.quiet_hours_start, 22)
        self.assertEqual(preference.quiet_hours_end, 8)
        self.assertTrue(preference.weekly_summary_enabled)
        self.assertEqual(preference.weekly_summary_weekday, 6)
        self.assertEqual(preference.weekly_summary_hour, 19)
        self.assertTrue(preference.notify_credit_cards)
        self.assertTrue(preference.notify_loans)
        self.assertTrue(preference.notify_deposits)
        self.assertTrue(preference.notify_recurring)
        self.assertTrue(preference.notify_cashflow_gap)
        self.assertTrue(preference.notify_budget)
        self.assertTrue(preference.notify_anomalies)
        self.assertTrue(preference.notify_statements)
        self.assertTrue(preference.notify_low_balance)
        self.assertTrue(preference.notify_receipts)
        self.assertEqual(preference.grace_remind_days, 7)
        self.assertEqual(preference.loan_remind_days, 3)
        self.assertEqual(preference.deposit_remind_days, 7)
        self.assertEqual(preference.recurring_remind_days, 2)
        self.assertEqual(preference.cashflow_horizon_days, 14)
        self.assertFalse(preference.include_family_critical)
        self.assertFalse(preference.hide_amounts_external)

    def test_out_of_range_values_fail_validation(self) -> None:
        cases = (
            ('daily_digest_hour', 24),
            ('quiet_hours_start', -1),
            ('quiet_hours_end', 24),
            ('weekly_summary_weekday', 7),
            ('weekly_summary_hour', 24),
            ('grace_remind_days', -1),
            ('loan_remind_days', 366),
            ('deposit_remind_days', -1),
            ('recurring_remind_days', -1),
            ('cashflow_horizon_days', 0),
        )
        for field_name, value in cases:
            with self.subTest(field=field_name, value=value):
                preference = NotificationPreference(
                    user=self.user,
                    **{field_name: value},
                )
                with self.assertRaises(ValidationError) as error:
                    preference.full_clean()
                self.assertIn(field_name, error.exception.message_dict)


class AccountLowBalanceThresholdModelTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()

    def test_threshold_is_optional(self) -> None:
        account = Account.objects.create(
            user=self.user,
            name_account='Карта',
        )

        self.assertIsNone(account.low_balance_threshold)

    def test_negative_threshold_fails_validation(self) -> None:
        account = Account(
            user=self.user,
            name_account='Карта',
            low_balance_threshold=Decimal('-1.00'),
        )

        with self.assertRaises(ValidationError) as error:
            account.full_clean()
        self.assertIn('low_balance_threshold', error.exception.message_dict)

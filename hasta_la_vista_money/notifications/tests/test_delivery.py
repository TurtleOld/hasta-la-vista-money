from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, ClassVar
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.core import mail
from django.core.mail import EmailMultiAlternatives
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django_celery_beat.models import PeriodicTask

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.constants import (
    ACCOUNT_TYPE_CREDIT_CARD,
    ACCOUNT_TYPE_DEBIT_CARD,
)
from hasta_la_vista_money.deposits.models import Deposit, DepositTerm
from hasta_la_vista_money.finance_account.models import (
    Account,
    Bank,
    TransferMoneyLog,
)
from hasta_la_vista_money.loan.models import Loan, PaymentSchedule
from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationDeliveryLog,
    NotificationPreference,
)
from hasta_la_vista_money.notifications.services import (
    NotificationDispatchService,
)
from hasta_la_vista_money.notifications.services.dispatch_service import (
    is_in_quiet_hours,
)
from hasta_la_vista_money.notifications.tasks import (
    dispatch_pending_notifications,
)
from hasta_la_vista_money.notifications.types import (
    DailyDigestPayload,
    DeliveryResult,
    WeeklySummaryPayload,
)
from hasta_la_vista_money.recurring.models import (
    FrequencyUnit,
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
    RecurringOperationStatus,
    RollRule,
    StopRule,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import (
    FamilyGroupMembership,
    User,
)


class NotificationDeliveryLogModelTest(TestCase):
    user: ClassVar[User]
    notification: ClassVar[Notification]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()
        cls.notification = Notification.objects.create(
            user=cls.user,
            kind=Notification.Kind.BUDGET_LIMIT,
            severity=Notification.Severity.DANGER,
            dedup_key='budget_limit:1',
            title='Лимит бюджета',
            message='Лимит превышен: 1500.00 RUB из 1000.00 RUB.',
            masked_message='Лимит превышен.',
            payload={'is_critical': True},
        )

    def test_defaults(self) -> None:
        log = NotificationDeliveryLog.objects.create(
            notification=self.notification,
            user=self.user,
            channel=NotificationDeliveryLog.Channel.EMAIL,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
            status=NotificationDeliveryLog.Status.PENDING,
        )

        self.assertEqual(log.period_key, '')
        self.assertEqual(log.error_message, '')
        self.assertIsNone(log.sent_at)

    def test_instant_delivery_is_unique_per_notification_and_channel(
        self,
    ) -> None:
        NotificationDeliveryLog.objects.create(
            notification=self.notification,
            user=self.user,
            channel=NotificationDeliveryLog.Channel.EMAIL,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
            status=NotificationDeliveryLog.Status.SENT,
        )

        with self.assertRaises(IntegrityError), transaction.atomic():
            NotificationDeliveryLog.objects.create(
                notification=self.notification,
                user=self.user,
                channel=NotificationDeliveryLog.Channel.EMAIL,
                delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
                status=NotificationDeliveryLog.Status.SENT,
            )

        telegram_log = NotificationDeliveryLog.objects.create(
            notification=self.notification,
            user=self.user,
            channel=NotificationDeliveryLog.Channel.TELEGRAM,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
            status=NotificationDeliveryLog.Status.SENT,
        )
        self.assertEqual(
            telegram_log.channel,
            NotificationDeliveryLog.Channel.TELEGRAM,
        )

    def test_period_delivery_is_unique_per_user_channel_kind_and_period(
        self,
    ) -> None:
        NotificationDeliveryLog.objects.create(
            notification=None,
            user=self.user,
            channel=NotificationDeliveryLog.Channel.EMAIL,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.DAILY_DIGEST,
            period_key='2026-12-18',
            status=NotificationDeliveryLog.Status.SENT,
        )

        with self.assertRaises(IntegrityError), transaction.atomic():
            NotificationDeliveryLog.objects.create(
                notification=None,
                user=self.user,
                channel=NotificationDeliveryLog.Channel.EMAIL,
                delivery_kind=(
                    NotificationDeliveryLog.DeliveryKind.DAILY_DIGEST
                ),
                period_key='2026-12-18',
                status=NotificationDeliveryLog.Status.SENT,
            )

        next_day = NotificationDeliveryLog.objects.create(
            notification=None,
            user=self.user,
            channel=NotificationDeliveryLog.Channel.EMAIL,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.DAILY_DIGEST,
            period_key='2026-12-19',
            status=NotificationDeliveryLog.Status.SENT,
        )
        self.assertEqual(next_day.period_key, '2026-12-19')

        weekly = NotificationDeliveryLog.objects.create(
            notification=None,
            user=self.user,
            channel=NotificationDeliveryLog.Channel.EMAIL,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.WEEKLY_SUMMARY,
            period_key='2026-W51',
            status=NotificationDeliveryLog.Status.SENT,
        )
        self.assertEqual(weekly.period_key, '2026-W51')


class _RecordingChannel:
    """In-memory channel spy for testing dispatch scheduling and privacy."""

    channel_name: str = NotificationDeliveryLog.Channel.EMAIL

    def __init__(
        self,
        *,
        configured: bool = True,
        fail_next: bool = False,
    ) -> None:
        self.configured = configured
        self.fail_next = fail_next
        self.instant_calls: list[dict[str, Any]] = []
        self.digest_calls: list[dict[str, Any]] = []
        self.weekly_calls: list[dict[str, Any]] = []
        self.in_atomic_flags: list[bool] = []

    def is_configured(self) -> bool:
        return self.configured

    def is_enabled_for(
        self,
        user: Any,
        preference: NotificationPreference,
    ) -> bool:
        return bool(
            preference.email_enabled and (user.email or '').strip(),
        )

    def _result(self) -> DeliveryResult:
        self.in_atomic_flags.append(connection.in_atomic_block)
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError('SMTP temporary failure')
        return DeliveryResult(status=NotificationDeliveryLog.Status.SENT)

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
        self.instant_calls.append(
            {
                'user': user,
                'notification': notification,
                'text': text,
                'action_url': action_url,
                'hide_amounts': hide_amounts,
            },
        )
        return self._result()

    def send_daily_digest(
        self,
        user: Any,
        preference: NotificationPreference,
        digest: DailyDigestPayload,
    ) -> DeliveryResult:
        self.digest_calls.append({'user': user, 'digest': digest})
        return self._result()

    def send_weekly_summary(
        self,
        user: Any,
        preference: NotificationPreference,
        summary: WeeklySummaryPayload,
    ) -> DeliveryResult:
        self.weekly_calls.append({'user': user, 'summary': summary})
        return self._result()


class NotificationDispatchServiceTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create(
            email='user@example.com',
            timezone_name='Europe/Moscow',
        )

    def setUp(self) -> None:
        self.preference = NotificationPreference.objects.create(
            user=self.user,
            email_enabled=True,
            quiet_hours_enabled=True,
            quiet_hours_start=22,
            quiet_hours_end=8,
            daily_digest_enabled=True,
            daily_digest_hour=9,
            weekly_summary_enabled=True,
            weekly_summary_weekday=6,
            weekly_summary_hour=19,
        )
        self.channel = _RecordingChannel()
        self.container = ApplicationContainer()

    def _service(self, channel: _RecordingChannel | None = None) -> Any:
        return NotificationDispatchService(
            notification_repository=(
                self.container.notifications.notification_repository()
            ),
            preference_repository=(
                self.container.notifications.preference_repository()
            ),
            delivery_log_repository=(
                self.container.notifications.delivery_log_repository()
            ),
            summary_repository=(
                self.container.notifications.summary_repository()
            ),
            spending_repository=(
                self.container.notifications.spending_repository()
            ),
            obligations_repository=(
                self.container.notifications.obligations_repository()
            ),
            account_service=self.container.core.account_service(),
            channels=[channel or self.channel],
        )

    def _make_notification(
        self,
        *,
        dedup_key: str,
        severity: str = Notification.Severity.DANGER,
        status: str = Notification.Status.ACTIVE,
        message: str = 'Долг: 12345.67 RUB.',
        masked_message: str = 'Есть просроченный долг.',
        action_url: str = '/accounts/transfer/?to_account=1&amount=12345.67',
        is_critical: bool = True,
        extra_payload: dict[str, Any] | None = None,
    ) -> Notification:
        payload: dict[str, Any] = {'is_critical': is_critical}
        if extra_payload:
            payload.update(extra_payload)
        return Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.CREDIT_CARD_GRACE,
            severity=severity,
            status=status,
            dedup_key=dedup_key,
            title='Кредитная карта',
            message=message,
            masked_message=masked_message,
            action_url=action_url,
            action_label='Открыть',
            currency='RUB',
            payload=payload,
        )

    def test_quiet_hours_overnight_and_same_day(self) -> None:
        overnight_cases = (
            (21, False),
            (22, True),
            (23, True),
            (0, True),
            (7, True),
            (8, False),
        )
        for hour, expected in overnight_cases:
            with self.subTest(mode='overnight', hour=hour):
                self.assertEqual(
                    is_in_quiet_hours(self.preference, hour),
                    expected,
                )

        self.preference.quiet_hours_start = 13
        self.preference.quiet_hours_end = 15
        sameday_cases = (
            (12, False),
            (13, True),
            (14, True),
            (15, False),
        )
        for hour, expected in sameday_cases:
            with self.subTest(mode='same_day', hour=hour):
                self.assertEqual(
                    is_in_quiet_hours(self.preference, hour),
                    expected,
                )

        self.preference.quiet_hours_start = 9
        self.preference.quiet_hours_end = 9
        self.assertFalse(is_in_quiet_hours(self.preference, 9))

        self.preference.quiet_hours_start = 22
        self.preference.quiet_hours_end = 8
        self.preference.quiet_hours_enabled = False
        self.assertFalse(is_in_quiet_hours(self.preference, 23))

    def test_instant_only_sends_critical_and_respects_timezone_quiet_hours(
        self,
    ) -> None:
        critical = self._make_notification(dedup_key='crit:1', is_critical=True)
        self._make_notification(
            dedup_key='warn:1',
            severity=Notification.Severity.WARNING,
            is_critical=False,
        )
        snoozed = self._make_notification(
            dedup_key='snoozed:1',
            status=Notification.Status.SNOOZED,
            is_critical=True,
        )
        snoozed.snoozed_until = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
        snoozed.save(update_fields=['snoozed_until'])
        service = self._service()

        quiet_now = datetime(2026, 12, 18, 20, 0, tzinfo=UTC)
        service.dispatch_for_user(self.user, now=quiet_now)
        self.assertEqual(len(self.channel.instant_calls), 0)

        active_now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
        service.dispatch_for_user(self.user, now=active_now)
        self.assertEqual(len(self.channel.instant_calls), 1)
        self.assertEqual(
            self.channel.instant_calls[0]['notification'].pk,
            critical.pk,
        )

        service.dispatch_for_user(self.user, now=active_now)
        self.assertEqual(len(self.channel.instant_calls), 1)

    def test_instant_ambiguous_failure_not_retried_and_retryable_is_retried(
        self,
    ) -> None:
        ambiguous = self._make_notification(dedup_key='crit:ambiguous')
        failing = _RecordingChannel(fail_next=True)
        service = self._service(failing)
        now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

        service.dispatch_for_user(self.user, now=now)
        log = NotificationDeliveryLog.objects.get(
            user=self.user,
            notification=ambiguous,
        )
        self.assertEqual(log.status, NotificationDeliveryLog.Status.FAILED)
        self.assertIn('SMTP temporary failure', log.error_message)

        service.dispatch_for_user(self.user, now=now)
        log.refresh_from_db()
        self.assertEqual(log.status, NotificationDeliveryLog.Status.FAILED)
        self.assertEqual(len(failing.instant_calls), 1)

        retryable = self._make_notification(dedup_key='crit:retryable')
        log_retry = NotificationDeliveryLog.objects.create(
            user=self.user,
            notification=retryable,
            channel=NotificationDeliveryLog.Channel.EMAIL,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
            period_key='occ:1',
            status=NotificationDeliveryLog.Status.FAILED,
            error_message='retryable: connection refused',
        )
        service.dispatch_for_user(self.user, now=now)
        log_retry.refresh_from_db()
        self.assertEqual(log_retry.status, NotificationDeliveryLog.Status.SENT)
        self.assertIsNotNone(log_retry.sent_at)

    def test_hide_amounts_masks_text_and_strips_amount_query_param(
        self,
    ) -> None:
        self.preference.hide_amounts_external = True
        self.preference.save(update_fields=['hide_amounts_external'])
        self._make_notification(
            dedup_key='crit:masked',
            message='Долг: 99999.99 RUB.',
            masked_message='Есть просрочка по карте.',
            action_url='/accounts/transfer/?to_account=5&amount=99999.99',
        )
        self._make_notification(
            dedup_key='crit:nomask',
            message='Секретный остаток 77777.00 RUB.',
            masked_message='',
            action_url='/accounts/transfer/?to_account=5&amount=77777.00',
        )
        service = self._service()
        now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

        service.dispatch_for_user(self.user, now=now)

        self.assertEqual(len(self.channel.instant_calls), 2)
        for call in self.channel.instant_calls:
            self.assertTrue(call['hide_amounts'])
            self.assertNotIn('99999.99', call['text'])
            self.assertNotIn('77777.00', call['text'])
            self.assertNotIn('amount=', call['action_url'])

    def test_former_family_member_does_not_receive_family_notification(
        self,
    ) -> None:
        other = UserFactory.create(email='other@example.com')
        group = Group.objects.create(name='family_ex_delivery')
        FamilyGroupMembership.objects.create(user=other, group=group)
        self._make_notification(
            dedup_key='family:other:crit',
            extra_payload={
                'is_family': True,
                'owner_id': other.pk,
                'family_member_ids': [other.pk],
            },
        )
        service = self._service()
        digest_now = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)

        service.dispatch_for_user(self.user, now=digest_now)

        self.assertEqual(len(self.channel.instant_calls), 0)
        self.assertEqual(len(self.channel.digest_calls), 0)

    def test_daily_digest_groups_by_severity_skips_empty_and_deduplicates(
        self,
    ) -> None:
        service = self._service()
        digest_now = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)

        service.dispatch_for_user(self.user, now=digest_now)
        self.assertEqual(len(self.channel.digest_calls), 0)
        self.assertFalse(
            NotificationDeliveryLog.objects.filter(
                user=self.user,
                delivery_kind=(
                    NotificationDeliveryLog.DeliveryKind.DAILY_DIGEST
                ),
            ).exists(),
        )

        self._make_notification(
            dedup_key='d:info',
            severity=Notification.Severity.INFO,
            is_critical=False,
        )
        self._make_notification(
            dedup_key='d:danger',
            severity=Notification.Severity.DANGER,
            is_critical=True,
        )
        self._make_notification(
            dedup_key='d:warn',
            severity=Notification.Severity.WARNING,
            is_critical=False,
        )
        self._make_notification(
            dedup_key='d:read',
            severity=Notification.Severity.WARNING,
            status=Notification.Status.READ,
            is_critical=False,
        )

        service.dispatch_for_user(self.user, now=digest_now)
        self.assertEqual(len(self.channel.digest_calls), 1)
        digest = self.channel.digest_calls[0]['digest']
        self.assertEqual(digest.period_key, '2026-12-18')
        self.assertEqual(digest.total_count, 3)
        self.assertEqual(
            [group.severity for group in digest.groups],
            [
                Notification.Severity.DANGER,
                Notification.Severity.WARNING,
                Notification.Severity.INFO,
            ],
        )

        service.dispatch_for_user(self.user, now=digest_now)
        self.assertEqual(len(self.channel.digest_calls), 1)

    def test_daily_digest_excludes_new_login_notifications(self) -> None:
        self._make_notification(
            dedup_key='digest:visible',
            is_critical=False,
        )
        Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.NEW_LOGIN,
            severity=Notification.Severity.WARNING,
            dedup_key='new_login:digest-test',
            title='Новый вход в аккаунт',
            message='Новый вход в аккаунт: Chrome, IP 203.0.113.20.',
            masked_message='Новый вход в аккаунт.',
            action_url='/users/profile/sessions/',
            payload={'session_sid': 'digest-test'},
        )
        service = self._service()
        digest_now = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)

        service.dispatch_for_user(self.user, now=digest_now)

        self.assertEqual(len(self.channel.digest_calls), 1)
        digest = self.channel.digest_calls[0]['digest']
        self.assertEqual(digest.total_count, 1)
        item_kinds = [
            item.kind for group in digest.groups for item in group.items
        ]
        self.assertEqual(
            item_kinds,
            [Notification.Kind.CREDIT_CARD_GRACE],
        )

    def test_unconfigured_channel_skips_without_permanent_log(self) -> None:
        self._make_notification(dedup_key='crit:unconf', is_critical=True)
        unconfigured = _RecordingChannel(configured=False)
        service = self._service(unconfigured)
        now = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)

        service.dispatch_for_user(self.user, now=now)

        self.assertEqual(len(unconfigured.instant_calls), 0)
        self.assertEqual(len(unconfigured.digest_calls), 0)
        self.assertEqual(NotificationDeliveryLog.objects.count(), 0)

    def test_weekly_summary_separates_currencies_and_includes_obligations(
        self,
    ) -> None:
        bank = Bank.objects.get(code='SBERBANK')
        rub_account = Account.objects.create(
            user=self.user,
            bank=bank,
            name_account='RUB Карта',
            type_account=ACCOUNT_TYPE_DEBIT_CARD,
            currency='RUB',
            balance=Decimal('10000.00'),
        )
        usd_account = Account.objects.create(
            user=self.user,
            bank=bank,
            name_account='USD Карта',
            type_account=ACCOUNT_TYPE_DEBIT_CARD,
            currency='USD',
            balance=Decimal('500.00'),
        )
        credit_card = Account.objects.create(
            user=self.user,
            bank=bank,
            name_account='Кредитка',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            currency='RUB',
            balance=Decimal('0.00'),
            limit_credit=Decimal('50000.00'),
            grace_period_days=30,
        )
        expense_cat = Category.objects.create(
            user=self.user,
            name='Еда',
            type=TransactionType.EXPENSE,
        )
        income_cat = Category.objects.create(
            user=self.user,
            name='Зарплата',
            type=TransactionType.INCOME,
        )
        weekly_now = datetime(2026, 12, 20, 16, 0, tzinfo=UTC)
        local_today = date(2026, 12, 20)
        Transaction.objects.create(
            user=self.user,
            account=rub_account,
            category=expense_cat,
            type=TransactionType.EXPENSE,
            amount=Decimal('900.00'),
            date=weekly_now - timedelta(days=2),
        )
        Transaction.objects.create(
            user=self.user,
            account=rub_account,
            category=income_cat,
            type=TransactionType.INCOME,
            amount=Decimal('5000.00'),
            date=weekly_now - timedelta(days=3),
        )
        Transaction.objects.create(
            user=self.user,
            account=usd_account,
            category=expense_cat,
            type=TransactionType.EXPENSE,
            amount=Decimal('50.00'),
            date=weekly_now - timedelta(days=1),
        )
        Budget.objects.create(
            user=self.user,
            category=expense_cat,
            period=date(2026, 12, 1),
            currency='RUB',
            amount_limit=Decimal('1000.00'),
            alert_threshold=80,
        )
        Budget.objects.create(
            user=self.user,
            category=None,
            period=date(2026, 12, 1),
            currency='USD',
            amount_limit=Decimal('40.00'),
            alert_threshold=80,
        )
        TransferMoneyLog.objects.create(
            user=self.user,
            from_account=credit_card,
            to_account=rub_account,
            amount=Decimal('2500.00'),
            exchange_date=datetime(2026, 11, 25, 10, 0, tzinfo=UTC),
        )
        loan = Loan.objects.create(
            user=self.user,
            account=rub_account,
            loan_amount=Decimal('100000.00'),
            annual_interest_rate=Decimal('12.00'),
            type_loan='annuity',
            date=datetime(2026, 1, 1, 10, 0, tzinfo=UTC),
            period_loan=12,
        )
        PaymentSchedule.objects.create(
            user=self.user,
            loan=loan,
            date=datetime(2026, 12, 23, 10, 0, tzinfo=UTC),
            balance=Decimal('90000.00'),
            monthly_payment=Decimal('3500.00'),
            interest=Decimal('900.00'),
            principal_payment=Decimal('2600.00'),
        )
        recurring = RecurringOperation.objects.create(
            user=self.user,
            name='Интернет',
            type=TransactionType.EXPENSE,
            account=rub_account,
            category=expense_cat,
            amount=Decimal('600.00'),
            frequency_unit=FrequencyUnit.MONTHS,
            interval=1,
            roll_rule=RollRule.NONE,
            start_date=date(2026, 12, 1),
            stop_rule=StopRule.NEVER,
            status=RecurringOperationStatus.ACTIVE,
        )
        PlannedOperation.objects.create(
            recurring=recurring,
            anchor_date=local_today + timedelta(days=2),
            due_date=local_today + timedelta(days=2),
            amount=Decimal('600.00'),
            status=PlannedOperationStatus.EXPECTED,
        )
        deposit_account = Account.objects.create(
            user=self.user,
            bank=bank,
            name_account='Вклад',
            type_account=ACCOUNT_TYPE_DEBIT_CARD,
            currency='RUB',
            balance=Decimal('50000.00'),
        )
        deposit = Deposit.objects.create(
            account=deposit_account,
            bank=bank,
            name='Накопительный',
        )
        DepositTerm.objects.create(
            deposit=deposit,
            opened_on=date(2026, 6, 1),
            matures_on=local_today + timedelta(days=5),
            is_current=True,
        )

        service = self._service()
        service.dispatch_for_user(self.user, now=weekly_now)

        self.assertEqual(len(self.channel.weekly_calls), 1)
        summary = self.channel.weekly_calls[0]['summary']
        self.assertEqual(summary.period_key, '2026-W51')
        totals = {item.currency: item for item in summary.currency_totals}
        self.assertEqual(totals['RUB'].expense_total, Decimal('900.00'))
        self.assertEqual(totals['RUB'].income_total, Decimal('5000.00'))
        self.assertEqual(totals['USD'].expense_total, Decimal('50.00'))
        self.assertEqual(totals['USD'].income_total, Decimal(0))
        self.assertEqual(summary.budget_status.near_limit_count, 1)
        self.assertEqual(summary.budget_status.exceeded_count, 1)
        obligation_kinds = {item.kind for item in summary.upcoming_obligations}
        self.assertIn(Notification.Kind.LOAN_PAYMENT, obligation_kinds)
        self.assertIn(Notification.Kind.RECURRING_OPERATION, obligation_kinds)
        self.assertIn(Notification.Kind.DEPOSIT_MATURITY, obligation_kinds)

        service.dispatch_for_user(self.user, now=weekly_now)
        self.assertEqual(len(self.channel.weekly_calls), 1)

    def test_daily_digest_uses_user_timezone_not_utc(self) -> None:
        moscow_user = self.user
        tokyo_user = UserFactory.create(
            email='tokyo@example.com',
            timezone_name='Asia/Tokyo',
        )
        NotificationPreference.objects.create(
            user=tokyo_user,
            email_enabled=True,
            daily_digest_enabled=True,
            daily_digest_hour=9,
        )
        for owner in (moscow_user, tokyo_user):
            Notification.objects.create(
                user=owner,
                kind=Notification.Kind.LOW_BALANCE,
                severity=Notification.Severity.WARNING,
                dedup_key='tz-digest',
                title='Низкий остаток',
                message='Остаток 100 RUB.',
                masked_message='Низкий остаток.',
                payload={'is_critical': False},
            )
        service = self._service()
        utc_midnight = datetime(2026, 12, 18, 0, 0, tzinfo=UTC)

        service.dispatch_for_user(moscow_user, now=utc_midnight)
        service.dispatch_for_user(tokyo_user, now=utc_midnight)

        self.assertEqual(len(self.channel.digest_calls), 1)
        self.assertEqual(
            self.channel.digest_calls[0]['user'].pk,
            tokyo_user.pk,
        )


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    EMAIL_HOST='smtp.example.com',
    DEFAULT_FROM_EMAIL='noreply@example.com',
    BASE_URL='https://money.example.com/',
)
class EmailNotificationChannelTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create(
            email='alice@example.com',
            timezone_name='Europe/Moscow',
        )

    def setUp(self) -> None:
        self.preference = NotificationPreference.objects.create(
            user=self.user,
            email_enabled=True,
            quiet_hours_enabled=False,
            daily_digest_enabled=True,
            daily_digest_hour=9,
            weekly_summary_enabled=True,
            weekly_summary_weekday=6,
            weekly_summary_hour=19,
        )
        self.service = (
            ApplicationContainer().notifications.notification_dispatch_service()
        )

    @override_settings(EMAIL_HOST='')
    def test_empty_email_host_skips_without_error(self) -> None:
        Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.BUDGET_LIMIT,
            severity=Notification.Severity.DANGER,
            dedup_key='budget:1',
            title='Лимит бюджета',
            message='Превышен: 2000 RUB.',
            masked_message='Превышен.',
            payload={'is_critical': True},
        )

        stats = self.service.dispatch_for_user(
            self.user,
            now=datetime(2026, 12, 18, 6, 0, tzinfo=UTC),
        )

        self.assertEqual(stats['instant_sent'], 0)
        self.assertEqual(stats['digest_sent'], 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_empty_user_email_skips_without_error(self) -> None:
        no_email_user = UserFactory.create(email='')
        NotificationPreference.objects.create(
            user=no_email_user,
            email_enabled=True,
            quiet_hours_enabled=False,
        )
        Notification.objects.create(
            user=no_email_user,
            kind=Notification.Kind.BUDGET_LIMIT,
            severity=Notification.Severity.DANGER,
            dedup_key='budget:no-email',
            title='Лимит бюджета',
            message='Превышен: 2000 RUB.',
            payload={'is_critical': True},
        )

        stats = self.service.dispatch_for_user(
            no_email_user,
            now=datetime(2026, 12, 18, 12, 0, tzinfo=UTC),
        )

        self.assertEqual(stats['instant_sent'], 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_instant_digest_and_weekly_emails_respect_hide_amounts(
        self,
    ) -> None:
        self.preference.hide_amounts_external = True
        self.preference.save(update_fields=['hide_amounts_external'])
        bank = Bank.objects.get(code='SBERBANK')
        account = Account.objects.create(
            user=self.user,
            bank=bank,
            name_account='Дебетовая',
            type_account=ACCOUNT_TYPE_DEBIT_CARD,
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        cat = Category.objects.create(
            user=self.user,
            name='Продукты',
            type=TransactionType.EXPENSE,
        )
        weekly_now = datetime(2026, 12, 20, 16, 0, tzinfo=UTC)
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=cat,
            type=TransactionType.EXPENSE,
            amount=Decimal('54321.99'),
            date=weekly_now - timedelta(days=1),
        )
        Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.CREDIT_CARD_GRACE,
            severity=Notification.Severity.DANGER,
            dedup_key='grace:mask',
            title='Кредитная карта',
            message='Задолженность: 88888.77 RUB.',
            masked_message='Приближается конец льготного периода.',
            action_url='/accounts/transfer/?to_account=1&amount=88888.77',
            action_label='Открыть',
            payload={'is_critical': True},
        )
        digest_now = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)

        self.service.dispatch_for_user(self.user, now=digest_now)
        self.service.dispatch_for_user(self.user, now=weekly_now)

        self.assertEqual(len(mail.outbox), 3)
        unsubscribe = (
            f'https://money.example.com/users/profile/{self.user.pk}/'
            '?tab=notifications'
        )
        for email_message in mail.outbox:
            if not isinstance(email_message, EmailMultiAlternatives):
                self.fail('Expected EmailMultiAlternatives')
            html_part = str(email_message.alternatives[0][0])
            combined = (
                f'{email_message.subject}\n{email_message.body}\n{html_part}'
            )
            self.assertEqual(email_message.to, ['alice@example.com'])
            self.assertEqual(email_message.from_email, 'noreply@example.com')
            self.assertNotIn('88888.77', combined)
            self.assertNotIn('54321.99', combined)
            self.assertNotIn('amount=', combined)
            self.assertIn(unsubscribe, combined)
            self.assertIn('https://money.example.com/', combined)

    def test_weekly_summary_email_renders_amounts_when_allowed(self) -> None:
        bank = Bank.objects.get(code='SBERBANK')
        account = Account.objects.create(
            user=self.user,
            bank=bank,
            name_account='Дебетовая',
            type_account=ACCOUNT_TYPE_DEBIT_CARD,
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        cat = Category.objects.create(
            user=self.user,
            name='Продукты',
            type=TransactionType.EXPENSE,
        )
        weekly_now = datetime(2026, 12, 20, 16, 0, tzinfo=UTC)
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=cat,
            type=TransactionType.EXPENSE,
            amount=Decimal('1234.56'),
            date=weekly_now - timedelta(days=1),
        )

        self.service.dispatch_for_user(self.user, now=weekly_now)

        self.assertEqual(len(mail.outbox), 1)
        email_message = mail.outbox[0]
        if not isinstance(email_message, EmailMultiAlternatives):
            self.fail('Expected EmailMultiAlternatives')
        html_part = str(email_message.alternatives[0][0])
        combined = f'{email_message.body}\n{html_part}'
        self.assertIn('1234.56 RUB', combined)

    def test_dispatch_periodic_task_is_seeded_and_callable(self) -> None:
        task = PeriodicTask.objects.get(
            name=constants.NOTIFICATION_DISPATCH_TASK_NAME,
        )
        self.assertEqual(task.task, constants.NOTIFICATION_DISPATCH_TASK_NAME)
        self.assertTrue(task.enabled)
        self.assertIsNotNone(task.interval)
        self.assertEqual(task.interval.every, 15)
        self.assertEqual(task.interval.period, 'minutes')

        result = dispatch_pending_notifications.run()
        self.assertIn('users', result)
        self.assertIn('instant_sent', result)

    def test_email_channel_classifies_retryable_and_ambiguous_errors(
        self,
    ) -> None:
        now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
        retry_notif = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.BUDGET_LIMIT,
            severity=Notification.Severity.DANGER,
            dedup_key='budget:conn-refused',
            title='Лимит бюджета',
            message='Превышен.',
            payload={'is_critical': True},
        )
        with patch.object(
            EmailMultiAlternatives,
            'send',
            side_effect=ConnectionRefusedError('refused'),
        ):
            self.service.dispatch_for_user(self.user, now=now)
        retry_log = NotificationDeliveryLog.objects.get(
            user=self.user,
            notification=retry_notif,
        )
        self.assertEqual(
            retry_log.status,
            NotificationDeliveryLog.Status.FAILED,
        )
        self.assertTrue(retry_log.error_message.startswith('retryable:'))

        self.service.dispatch_for_user(self.user, now=now)
        retry_log.refresh_from_db()
        self.assertEqual(retry_log.status, NotificationDeliveryLog.Status.SENT)

        timeout_notif = Notification.objects.create(
            user=self.user,
            kind=Notification.Kind.BUDGET_LIMIT,
            severity=Notification.Severity.DANGER,
            dedup_key='budget:timeout',
            title='Лимит бюджета',
            message='Превышен.',
            payload={'is_critical': True},
        )
        with patch.object(
            EmailMultiAlternatives,
            'send',
            side_effect=TimeoutError('timed out'),
        ):
            self.service.dispatch_for_user(self.user, now=now)
        timeout_log = NotificationDeliveryLog.objects.get(
            user=self.user,
            notification=timeout_notif,
        )
        self.assertEqual(
            timeout_log.status,
            NotificationDeliveryLog.Status.FAILED,
        )
        self.assertFalse(timeout_log.error_message.startswith('retryable:'))

        self.service.dispatch_for_user(self.user, now=now)
        timeout_log.refresh_from_db()
        self.assertEqual(
            timeout_log.status,
            NotificationDeliveryLog.Status.FAILED,
        )


class DispatchAtomicityTest(TransactionTestCase):
    def test_channel_send_runs_outside_transaction_atomic(self) -> None:
        user = UserFactory.create(
            email='atomic@example.com',
            timezone_name='Europe/Moscow',
        )
        NotificationPreference.objects.create(
            user=user,
            email_enabled=True,
            quiet_hours_enabled=False,
            daily_digest_enabled=True,
            daily_digest_hour=9,
            weekly_summary_enabled=True,
            weekly_summary_weekday=4,
            weekly_summary_hour=9,
        )
        Notification.objects.create(
            user=user,
            kind=Notification.Kind.BUDGET_LIMIT,
            severity=Notification.Severity.DANGER,
            dedup_key='atomic:crit',
            title='Лимит бюджета',
            message='Превышен: 100 RUB.',
            masked_message='Превышен.',
            payload={'is_critical': True},
        )
        channel = _RecordingChannel()
        container = ApplicationContainer()
        service = NotificationDispatchService(
            notification_repository=(
                container.notifications.notification_repository()
            ),
            preference_repository=(
                container.notifications.preference_repository()
            ),
            delivery_log_repository=(
                container.notifications.delivery_log_repository()
            ),
            summary_repository=container.notifications.summary_repository(),
            spending_repository=container.notifications.spending_repository(),
            obligations_repository=(
                container.notifications.obligations_repository()
            ),
            account_service=container.core.account_service(),
            channels=[channel],
        )

        service.dispatch_for_user(
            user,
            now=datetime(2026, 12, 18, 6, 0, tzinfo=UTC),
        )

        self.assertEqual(len(channel.in_atomic_flags), 3)
        self.assertEqual(channel.in_atomic_flags, [False, False, False])

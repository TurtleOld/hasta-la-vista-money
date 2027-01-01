from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, ClassVar, cast
from unittest import mock
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase

from config.containers import ApplicationContainer
from hasta_la_vista_money.constants import ACCOUNT_TYPE_CREDIT_CARD
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationPreference,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import FamilyGroupMembership
from hasta_la_vista_money.users.services import (
    summary_statistics_service as summary_module,
)
from hasta_la_vista_money.users.services.cache import (
    get_user_detailed_statistics_cache_key,
)
from hasta_la_vista_money.users.services.monthly_statistics_service import (
    StatisticsFilters,
)
from hasta_la_vista_money.users.services.summary_statistics_service import (
    PaymentScheduleItemDict,
    _statistics_alerts,
    get_user_detailed_statistics,
)


def _payment(**overrides: Any) -> PaymentScheduleItemDict:
    values: dict[str, Any] = {
        'month': '07.2026',
        'sum_expense': Decimal('1000.00'),
        'payments_made': Decimal('0.00'),
        'remaining_debt': Decimal('1000.00'),
        'payment_due': '31.10.2026',
        'is_overdue': False,
        'days_until_due': 5,
        'is_paid': False,
        'grace_end_date': date(2026, 10, 31),
    }
    values.update(overrides)
    return cast('PaymentScheduleItemDict', values)


class StatisticsAlertsGraceSyncTest(TestCase):
    def test_grace_thresholds_match_notification_rules(self) -> None:
        cases = (
            (True, 0, Notification.Severity.DANGER),
            (False, 2, Notification.Severity.DANGER),
            (False, 3, Notification.Severity.WARNING),
            (False, 7, Notification.Severity.WARNING),
            (False, 8, None),
        )
        for overdue, days, expected in cases:
            with self.subTest(overdue=overdue, days=days):
                alerts = _statistics_alerts(
                    users=[],
                    stats_filter=StatisticsFilters(),
                    budgets=[],
                    credit_cards=[
                        {
                            'name': 'Card',
                            'currency': 'RUB',
                            'payment_schedule': [
                                _payment(
                                    is_overdue=overdue,
                                    days_until_due=days,
                                ),
                            ],
                        },
                    ],
                    today=date(2026, 9, 26),
                )
                grace_alerts = [
                    alert
                    for alert in alerts
                    if alert['title'] == 'Кредитная карта'
                ]
                if expected is None:
                    self.assertEqual(grace_alerts, [])
                else:
                    self.assertEqual(len(grace_alerts), 1)
                    self.assertEqual(grace_alerts[0]['type'], expected)
                    self.assertIn('1000.00 RUB', grace_alerts[0]['message'])


class StatisticsAlertsPreferenceAndFilterTest(TestCase):
    user: ClassVar[Any]
    card: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()
        bank = Bank.objects.get(code='SBERBANK')
        cls.card = Account.objects.create(
            user=cls.user,
            name_account='Кредитная карта',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance=Decimal('90000.00'),
            currency='RUB',
            bank=bank,
            limit_credit=Decimal('100000.00'),
        )
        category = Category.objects.create(
            user=cls.user,
            name='Покупки',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=cls.user,
            account=cls.card,
            category=category,
            amount=Decimal('10000.00'),
            date=datetime(2026, 7, 15, 12, 0, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )
        preference, _ = NotificationPreference.objects.get_or_create(
            user=cls.user,
        )
        preference.grace_remind_days = 2
        preference.save(update_fields=['grace_remind_days'])

    def setUp(self) -> None:
        cache.clear()
        self.now = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)

    def tearDown(self) -> None:
        cache.clear()
        super().tearDown()

    def _alerts(
        self,
        stats_filter: StatisticsFilters | None = None,
    ) -> list[dict[str, Any]]:
        with patch('django.utils.timezone.now', return_value=self.now):
            stats = get_user_detailed_statistics(
                self.user,
                container=ApplicationContainer(),
                stats_filter=stats_filter
                or StatisticsFilters(
                    period='range',
                    date_from=date(2026, 10, 1),
                    date_to=date(2026, 10, 27),
                ),
            )
        return stats['statistics_alerts']

    def test_alerts_use_preference_threshold_and_ignore_period_filter(
        self,
    ) -> None:
        self.assertEqual(
            [
                alert
                for alert in self._alerts()
                if alert['title'] == 'Кредитная карта'
            ],
            [],
        )

        preference = NotificationPreference.objects.get(user=self.user)
        with self.captureOnCommitCallbacks(execute=True):
            preference.grace_remind_days = 10
            preference.save(update_fields=['grace_remind_days'])

        alerts = [
            alert
            for alert in self._alerts()
            if alert['title'] == 'Кредитная карта'
        ]
        self.assertEqual(len(alerts), 1)
        self.assertIn('10000.00 RUB', alerts[0]['message'])
        self.assertIn('4 дн.', alerts[0]['message'])


class StatisticsAlertsFiltersAndLocalDateTest(
    StatisticsAlertsPreferenceAndFilterTest,
):
    def _add_card(
        self,
        *,
        name: str,
        currency: str,
        amount: str = '5000.00',
    ) -> Account:
        bank = Bank.objects.get(code='SBERBANK')
        card = Account.objects.create(
            user=self.user,
            name_account=name,
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance=Decimal('100000.00') - Decimal(amount),
            currency=currency,
            bank=bank,
            limit_credit=Decimal('100000.00'),
        )
        category = Category.objects.create(
            user=self.user,
            name=f'Покупки {name}',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=card,
            category=category,
            amount=Decimal(amount),
            date=datetime(2026, 7, 15, 12, 0, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )
        return card

    def _set_remind_days(self, days: int) -> None:
        preference = NotificationPreference.objects.get(user=self.user)
        with self.captureOnCommitCallbacks(execute=True):
            preference.grace_remind_days = days
            preference.save(update_fields=['grace_remind_days'])

    def test_alerts_respect_currency_filter(self) -> None:
        self._set_remind_days(10)
        usd_card = self._add_card(name='USD карта', currency='USD')

        alerts = [
            alert
            for alert in self._alerts(
                StatisticsFilters(
                    period='range',
                    date_from=date(2026, 10, 1),
                    date_to=date(2026, 10, 27),
                    currency='RUB',
                ),
            )
            if alert['title'] == 'Кредитная карта'
        ]

        self.assertEqual(len(alerts), 1)
        self.assertIn('10000.00 RUB', alerts[0]['message'])
        self.assertNotIn('5000.00 USD', alerts[0]['message'])
        self.assertNotIn(usd_card.name_account, alerts[0]['message'])

    def test_alerts_respect_selected_accounts(self) -> None:
        self._set_remind_days(10)
        second_card = self._add_card(name='Вторая карта', currency='RUB')

        alerts = [
            alert
            for alert in self._alerts(
                StatisticsFilters(
                    period='range',
                    date_from=date(2026, 10, 1),
                    date_to=date(2026, 10, 27),
                    account_ids=[self.card.pk],
                ),
            )
            if alert['title'] == 'Кредитная карта'
        ]

        self.assertEqual(len(alerts), 1)
        self.assertIn(self.card.name_account, alerts[0]['message'])
        self.assertNotIn(second_card.name_account, alerts[0]['message'])

    def test_alerts_use_user_local_date_near_midnight(self) -> None:
        self.user.timezone_name = 'Europe/Moscow'
        self.user.save(update_fields=['timezone_name'])
        self.now = datetime(2026, 10, 31, 21, 30, tzinfo=UTC)

        alerts = [
            alert
            for alert in self._alerts(
                StatisticsFilters(
                    period='range',
                    date_from=date(2026, 10, 1),
                    date_to=date(2026, 10, 31),
                ),
            )
            if alert['title'] == 'Кредитная карта'
        ]

        self.assertEqual(len(alerts), 1)
        self.assertIn('просрочен', alerts[0]['message'])

    def test_cache_key_depends_on_user_local_date(self) -> None:
        self.user.timezone_name = 'Europe/Moscow'
        self.user.save(update_fields=['timezone_name'])
        stats_filter = StatisticsFilters(period='6')
        with patch(
            'django.utils.timezone.now',
            return_value=datetime(2026, 10, 20, 20, 0, tzinfo=UTC),
        ):
            first = get_user_detailed_statistics(
                self.user,
                container=ApplicationContainer(),
                stats_filter=stats_filter,
            )
        old_key = get_user_detailed_statistics_cache_key(
            self.user.pk,
            stats_filter.cache_suffix,
            local_day=date(2026, 10, 20),
        )
        cached = cache.get(old_key)
        if cached is None:
            self.fail('Aggregates were not cached for the first local date')
        cached['months_data'] = []
        cache.set(old_key, cached, 600)
        self.assertTrue(first['months_data'])

        self.now = datetime(2026, 10, 20, 21, 30, tzinfo=UTC)
        with patch('django.utils.timezone.now', return_value=self.now):
            second = get_user_detailed_statistics(
                self.user,
                container=ApplicationContainer(),
                stats_filter=stats_filter,
            )

        new_key = get_user_detailed_statistics_cache_key(
            self.user.pk,
            stats_filter.cache_suffix,
            local_day=date(2026, 10, 21),
        )
        self.assertNotEqual(old_key, new_key)
        self.assertTrue(second['months_data'])

    def _family_owner_with_card(
        self,
        *,
        viewer_tz: str,
        owner_tz: str,
    ) -> tuple[object, Account]:
        self.user.timezone_name = viewer_tz
        self.user.save(update_fields=['timezone_name'])
        owner = UserFactory.create()
        owner.timezone_name = owner_tz
        owner.save(update_fields=['timezone_name'])
        group = Group.objects.create(name=f'family-{owner.pk}')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=group,
            user=owner,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        bank = Bank.objects.get(code='SBERBANK')
        card = Account.objects.create(
            user=owner,
            name_account='Карта владельца',
            type_account=ACCOUNT_TYPE_CREDIT_CARD,
            balance=Decimal('90000.00'),
            currency='RUB',
            bank=bank,
            limit_credit=Decimal('100000.00'),
        )
        category = Category.objects.create(
            user=owner,
            name='Покупки владельца',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=owner,
            account=card,
            category=category,
            amount=Decimal('10000.00'),
            date=datetime(2026, 7, 15, 12, 0, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )
        return owner, card

    def test_family_alerts_use_card_owner_local_date(self) -> None:
        _owner, card = self._family_owner_with_card(
            viewer_tz='Europe/Moscow',
            owner_tz='America/Los_Angeles',
        )
        self.now = datetime(2026, 10, 31, 21, 30, tzinfo=UTC)
        preference = NotificationPreference.objects.get_or_create(
            user=self.user,
        )[0]
        preference.include_family_critical = True
        with self.captureOnCommitCallbacks(execute=True):
            preference.save(update_fields=['include_family_critical'])

        with patch('django.utils.timezone.now', return_value=self.now):
            container = ApplicationContainer()
            container.notifications.notification_evaluation_service().evaluate_user(
                self.user,
                now=self.now,
            )
            notifications = list(
                Notification.objects.filter(
                    user=self.user,
                    kind=Notification.Kind.CREDIT_CARD_GRACE,
                ),
            )
            stats = get_user_detailed_statistics(
                self.user,
                container=container,
                stats_filter=StatisticsFilters(
                    member='family',
                    period='range',
                    date_from=date(2026, 10, 1),
                    date_to=date(2026, 10, 31),
                ),
            )

        owner_notifications = [
            item for item in notifications if card.name_account in item.message
        ]
        self.assertEqual(len(owner_notifications), 1)
        owner_alert_messages = [
            alert['message']
            for alert in stats['statistics_alerts']
            if alert['title'] == 'Кредитная карта'
            and card.name_account in alert['message']
        ]
        self.assertEqual(len(owner_alert_messages), 1)
        self.assertNotIn('просрочен', owner_alert_messages[0])
        self.assertIn('0 дн.', owner_alert_messages[0])
        self.assertIn(owner_alert_messages[0], owner_notifications[0].message)
        self.assertNotIn('просрочен', owner_notifications[0].message)

    def test_family_cache_key_tracks_owner_local_date(self) -> None:
        self._family_owner_with_card(
            viewer_tz='Europe/Moscow',
            owner_tz='America/Los_Angeles',
        )
        stats_filter = StatisticsFilters(member='family', period='6')
        with (
            mock.patch.object(
                summary_module,
                '_build_statistics_aggregates',
                wraps=summary_module._build_statistics_aggregates,
            ) as build,
            patch(
                'django.utils.timezone.now',
                return_value=datetime(2026, 10, 21, 6, 0, tzinfo=UTC),
            ),
        ):
            get_user_detailed_statistics(
                self.user,
                container=ApplicationContainer(),
                stats_filter=stats_filter,
            )
            with patch(
                'django.utils.timezone.now',
                return_value=datetime(2026, 10, 21, 8, 0, tzinfo=UTC),
            ):
                get_user_detailed_statistics(
                    self.user,
                    container=ApplicationContainer(),
                    stats_filter=stats_filter,
                )

        self.assertEqual(build.call_count, 2)

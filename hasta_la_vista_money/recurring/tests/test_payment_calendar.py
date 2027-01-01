"""Waiting recurring dates on the payment calendar of the statistics page.

The calendar reads what a schedule still expects, so it refreshes the
schedules it shows on the way: a schedule nobody opened for months shows
its arrived dates as overdue instead of hiding them. Only waiting dates
belong there, only of the users the reading scope covers, and they are
assembled after the ten-minute cache of the aggregates, so pausing or
closing a date shows on the next open without waiting for the cache.
"""

import html
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar
from unittest import mock
from urllib.parse import quote

from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.core.timezones import local_date
from hasta_la_vista_money.finance_account.factories import AccountFactory
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.recurring import schedule
from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import (
    FamilyGroupMembership,
    User,
)
from hasta_la_vista_money.users.services.cache import (
    get_user_detailed_statistics_cache_key,
)
from hasta_la_vista_money.users.services.detailed_statistics import (
    StatisticsFilters,
    get_user_detailed_statistics,
)

from .test_views import cache_weekend_calendar

if TYPE_CHECKING:
    from hasta_la_vista_money.recurring.models import RecurringOperation
    from hasta_la_vista_money.recurring.protocols import (
        PlannedOperationActionServiceProtocol,
        RecurringOperationServiceProtocol,
    )

TODAY = timezone.localdate()


def link_with(body: str, marker: str) -> str:
    """The href of the first link whose URL contains the marker."""
    match = re.search(rf'href="([^"]*{re.escape(marker)}[^"]*)"', body)
    if match is None:
        message = f'ссылка с {marker} не найдена'
        raise AssertionError(message)
    url = html.unescape(match.group(1))
    if url.startswith('?'):
        return f'{reverse("users:statistics")}{url}'
    return url


# 22:30 UTC is already the next day in Moscow: the calendar has to judge
# overdue and its horizon by the local date, not by the UTC one.
LATE_UTC_EVENING = datetime(2026, 6, 30, 22, 30, tzinfo=UTC)


class PaymentCalendarTestCase(TestCase):
    """A logged-in owner with one account and a category per type."""

    user: ClassVar[User]
    account: ClassVar[Account]
    expense_category: ClassVar[Category]
    income_category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()
        cls.account = AccountFactory.create(
            user=cls.user,
            balance=Decimal('1000.00'),
        )
        cls.expense_category = Category.objects.create(
            user=cls.user,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        cls.income_category = Category.objects.create(
            user=cls.user,
            name='Зарплата',
            type=TransactionType.INCOME,
        )

    def setUp(self) -> None:
        cache_weekend_calendar(TODAY.year, TODAY.year + 2)
        cache.clear()
        self.container = ApplicationContainer()
        self.service: RecurringOperationServiceProtocol = (
            self.container.recurring.recurring_operation_service()
        )
        self.actions: PlannedOperationActionServiceProtocol = (
            self.container.recurring.planned_operation_action_service()
        )
        self.client.force_login(self.user)

    def tearDown(self) -> None:
        cache.clear()
        super().tearDown()

    def make_schedule(
        self,
        *,
        owner: 'User | None' = None,
        account: 'Account | None' = None,
        category: Category | None = None,
        operation_type: str = TransactionType.EXPENSE,
        **overrides: Any,
    ) -> 'RecurringOperation':
        owner = owner or self.user
        values: dict[str, Any] = {
            'name': 'Интернет',
            'type': operation_type,
            'amount': Decimal('600.00'),
            'account': account or self.account,
            'category': category or self.expense_category,
            'comment': '',
            'start_date': TODAY,
            'interval': constants.ONE,
            'frequency_unit': 'months',
            'roll_rule': 'none',
            'stop_rule': 'never',
            'stop_date': None,
            'repeat_count': None,
        }
        values.update(overrides)
        return self.service.create(owner, values)

    def waiting_dates(
        self,
        *,
        user: 'User | None' = None,
        member: str = 'my',
        group_id: str = '',
    ) -> list[dict[str, Any]]:
        """Recurring rows of the calendar the statistics page builds."""
        statistics = get_user_detailed_statistics(
            user or self.user,
            container=self.container,
            stats_filter=StatisticsFilters(member=member, group_id=group_id),
        )
        return [
            event
            for event in statistics['payment_calendar']
            if event['type'] == constants.PAYMENT_CALENDAR_RECURRING
        ]

    def planned_date(self, operation: 'RecurringOperation', day: date) -> int:
        planned = PlannedOperation.objects.filter(
            recurring=operation,
            due_date=day,
        ).first()
        if planned is None:
            self.fail(f'плановая операция на {day} не сформирована')
        return planned.pk


class CalendarContentTests(PaymentCalendarTestCase):
    """What a waiting date says about itself on the calendar."""

    def test_waiting_expense_is_shown_with_its_sum_and_currency(self) -> None:
        self.make_schedule()

        events = self.waiting_dates()

        self.assertTrue(events)
        first = events[0]
        self.assertEqual(first['date'], TODAY)
        self.assertEqual(first['title'], 'Интернет')
        self.assertEqual(first['amount'], Decimal('600.00'))
        self.assertEqual(first['currency'], self.account.currency)
        self.assertEqual(first['movement_type'], TransactionType.EXPENSE)
        self.assertFalse(first['is_overdue'])
        self.assertFalse(first['is_tentative'])

    def test_waiting_income_is_shown_as_an_income(self) -> None:
        self.make_schedule(
            name='Зарплата',
            operation_type=TransactionType.INCOME,
            category=self.income_category,
        )

        events = self.waiting_dates()

        self.assertTrue(events)
        self.assertEqual(events[0]['movement_type'], TransactionType.INCOME)

    def test_dates_do_not_reach_past_the_calendar_horizon(self) -> None:
        self.make_schedule()

        events = self.waiting_dates()

        horizon = schedule.add_months(
            TODAY,
            constants.RECURRING_HORIZON_MONTHS,
        )
        self.assertTrue(events)
        for event in events:
            self.assertLessEqual(event['date'], horizon)

    def test_page_shows_the_waiting_date(self) -> None:
        self.make_schedule()

        response = self.client.get(reverse('users:statistics'))

        self.assertContains(response, 'Интернет')

    def test_page_marks_an_overdue_date_in_words(self) -> None:
        self.make_schedule(start_date=schedule.add_months(TODAY, -2))

        response = self.client.get(reverse('users:statistics'))

        self.assertContains(response, 'Интернет')
        self.assertContains(response, 'Просрочено')


class LazyGenerationTests(PaymentCalendarTestCase):
    """The calendar materialises what nobody has opened for months."""

    def test_arrived_dates_are_generated_and_marked_overdue(self) -> None:
        start = schedule.add_months(TODAY, -8)
        operation = self.make_schedule(start_date=start)

        events = self.waiting_dates()

        overdue = [event for event in events if event['date'] < TODAY]
        self.assertGreaterEqual(len(overdue), 8)
        for event in overdue:
            self.assertTrue(event['is_overdue'])
        earliest = (
            PlannedOperation.objects.filter(recurring=operation)
            .order_by('due_date')
            .first()
        )
        if earliest is None:
            self.fail('плановые операции не сформированы')
        self.assertEqual(earliest.due_date, start)

    def test_second_read_plans_no_duplicate_dates(self) -> None:
        operation = self.make_schedule(
            start_date=schedule.add_months(TODAY, -2),
        )

        self.waiting_dates()
        self.waiting_dates()

        anchors = list(
            PlannedOperation.objects.filter(
                recurring=operation,
            ).values_list('anchor_date', flat=True),
        )
        self.assertEqual(len(anchors), len(set(anchors)))


class OnlyWaitingDatesTests(PaymentCalendarTestCase):
    """A closed date is history, not something the calendar promises."""

    def test_fulfilled_and_skipped_dates_are_not_shown(self) -> None:
        operation = self.make_schedule()
        self.waiting_dates()
        fulfilled_day = schedule.add_months(TODAY, constants.ONE)
        skipped_day = schedule.add_months(TODAY, 2)
        self.actions.confirm(
            self.user,
            self.planned_date(operation, fulfilled_day),
            {
                'amount': Decimal('600.00'),
                'date': fulfilled_day,
                'account': self.account,
                'category': self.expense_category,
                'description': 'Интернет',
            },
        )
        self.actions.skip(
            self.user,
            self.planned_date(operation, skipped_day),
        )

        shown = {event['date'] for event in self.waiting_dates()}

        self.assertNotIn(fulfilled_day, shown)
        self.assertNotIn(skipped_day, shown)
        self.assertIn(TODAY, shown)

    def test_future_dates_of_a_paused_schedule_are_not_shown(self) -> None:
        operation = self.make_schedule(
            start_date=schedule.add_months(TODAY, -2),
        )
        self.waiting_dates()

        self.service.pause(operation, TODAY)
        shown = [event['date'] for event in self.waiting_dates()]

        self.assertTrue(shown)
        for day in shown:
            self.assertLess(day, TODAY)

    def test_future_dates_of_a_finished_schedule_are_not_shown(self) -> None:
        operation = self.make_schedule(
            start_date=schedule.add_months(TODAY, -2),
        )
        self.waiting_dates()

        self.service.complete(operation, TODAY)
        shown = [event['date'] for event in self.waiting_dates()]

        for day in shown:
            self.assertLess(day, TODAY)


class CacheFreshnessTests(PaymentCalendarTestCase):
    """The aggressive cache of the page must not keep stale recurring dates."""

    def cache_key(self) -> str:
        return get_user_detailed_statistics_cache_key(
            self.user.pk,
            StatisticsFilters().cache_suffix,
            local_day=local_date(self.user),
        )

    def test_a_paused_schedule_leaves_the_calendar_with_a_warm_cache(
        self,
    ) -> None:
        operation = self.make_schedule(
            start_date=schedule.add_months(TODAY, -2),
        )
        before = self.waiting_dates()
        self.assertIsNotNone(cache.get(self.cache_key()))
        self.assertTrue(
            [event for event in before if event['date'] >= TODAY],
        )

        self.service.pause(operation, TODAY)
        after = self.waiting_dates()

        self.assertEqual(
            [event['date'] for event in after],
            [event['date'] for event in before if event['date'] < TODAY],
        )
        cached = cache.get(self.cache_key())
        if cached is None:
            self.fail('агрегаты статистики не попали в кеш')
        # Календарь живёт вне кеша агрегатов.
        self.assertNotIn('payment_calendar', cached)

    def test_a_skipped_date_leaves_the_calendar_with_a_warm_cache(self) -> None:
        operation = self.make_schedule()
        self.waiting_dates()

        self.actions.skip(
            self.user,
            self.planned_date(operation, TODAY),
        )
        shown = {event['date'] for event in self.waiting_dates()}

        self.assertNotIn(TODAY, shown)

    def test_a_new_schedule_appears_with_a_warm_cache(self) -> None:
        self.waiting_dates()

        self.make_schedule(name='Новый интернет')

        titles = {event['title'] for event in self.waiting_dates()}
        self.assertIn('Новый интернет', titles)

    def test_csv_export_reads_the_same_fresh_dates(self) -> None:
        operation = self.make_schedule()
        self.client.get(reverse('users:statistics_export'))

        self.actions.skip(
            self.user,
            self.planned_date(operation, TODAY),
        )
        content = self.client.get(
            reverse('users:statistics_export'),
        ).content.decode()

        waiting = PlannedOperation.objects.filter(
            recurring=operation,
            status=PlannedOperationStatus.EXPECTED,
        ).values_list('due_date', flat=True)
        self.assertNotIn(f'Календарь,{TODAY},expense,Интернет,600.00', content)
        for day in waiting:
            self.assertIn(
                f'Календарь,{day},expense,Интернет,600.00',
                content,
            )


class ReadingScopeTests(PaymentCalendarTestCase):
    """The calendar follows the reading scope of the page."""

    def setUp(self) -> None:
        super().setUp()
        self.member = UserFactory.create()
        self.group = Group.objects.create(name='calendar-family')
        for user, role in (
            (self.user, FamilyGroupMembership.Role.OWNER),
            (self.member, FamilyGroupMembership.Role.VIEWER),
        ):
            FamilyGroupMembership.objects.create(
                group=self.group,
                user=user,
                role=role,
            )
        self.member_account = AccountFactory.create(
            user=self.member,
            balance=Decimal('500.00'),
        )
        self.member_schedule = self.make_schedule(
            owner=self.member,
            account=self.member_account,
            name='Связь участника',
        )

    def test_my_scope_hides_the_dates_of_another_member(self) -> None:
        shown = self.waiting_dates(member='my')

        self.assertEqual(shown, [])

    def test_family_scope_shows_the_dates_of_another_member(self) -> None:
        shown = self.waiting_dates(member='family')

        self.assertTrue(shown)
        self.assertEqual(shown[0]['title'], 'Связь участника')
        self.assertTrue(
            PlannedOperation.objects.filter(
                recurring=self.member_schedule,
            ).exists(),
        )


class GroupScopeTests(PaymentCalendarTestCase):
    """A calendar of one group, and only of that group."""

    def setUp(self) -> None:
        super().setUp()
        self.first_group = Group.objects.create(name='calendar-first')
        self.second_group = Group.objects.create(name='calendar-second')
        self.first_member = UserFactory.create()
        self.second_member = UserFactory.create()
        for user, group in (
            (self.user, self.first_group),
            (self.first_member, self.first_group),
            (self.second_member, self.second_group),
        ):
            FamilyGroupMembership.objects.create(
                group=group,
                user=user,
                role=FamilyGroupMembership.Role.OWNER,
            )
        self.first_account = AccountFactory.create(
            user=self.first_member,
            balance=Decimal('500.00'),
        )
        self.second_account = AccountFactory.create(
            user=self.second_member,
            balance=Decimal('500.00'),
        )
        for member, account, name in (
            (self.first_member, self.first_account, 'Связь первой группы'),
            (self.second_member, self.second_account, 'Связь второй группы'),
        ):
            self.make_schedule(owner=member, account=account, name=name)

    def group_scope(self, group: Group) -> str:
        return f'{constants.GROUP_SCOPE_PREFIX}{group.pk}'

    def test_group_scope_shows_only_its_own_dates(self) -> None:
        shown = self.waiting_dates(member=self.group_scope(self.first_group))

        self.assertTrue(shown)
        self.assertEqual(
            {event['title'] for event in shown},
            {'Связь первой группы'},
        )

    def test_the_member_select_offers_the_groups_of_the_user(self) -> None:
        response = self.client.get(reverse('users:statistics'))

        self.assertContains(
            response,
            f'value="{self.group_scope(self.first_group)}"',
        )
        self.assertContains(response, self.first_group.name)
        # Группа, в которой пользователь не состоит, в фильтре не нужна.
        self.assertNotContains(response, self.second_group.name)

    def test_a_chosen_group_survives_a_period_change(self) -> None:
        response = self.client.get(
            reverse('users:statistics'),
            {'member': self.group_scope(self.first_group), 'period': '12'},
        )

        self.assertContains(response, 'Связь первой группы')
        self.assertNotContains(response, 'Связь второй группы')
        self.assertContains(
            response,
            f'value="{self.group_scope(self.first_group)}" selected',
        )

    def test_a_direct_group_id_link_still_scopes_the_page(self) -> None:
        response = self.client.get(
            reverse('users:statistics'),
            {'group_id': str(self.first_group.pk)},
        )

        self.assertContains(response, 'Связь первой группы')
        self.assertNotContains(response, 'Связь второй группы')
        self.assertEqual(
            response.context['statistics_filter'].group_id,
            str(self.first_group.pk),
        )

    def test_choosing_my_data_clears_the_group(self) -> None:
        response = self.client.get(
            reverse('users:statistics'),
            {'member': 'my', 'group_id': str(self.first_group.pk)},
        )

        self.assertEqual(response.context['statistics_filter'].group_id, '')
        self.assertNotContains(response, 'Связь первой группы')
        self.assertNotContains(response, 'Связь второй группы')

    def test_an_htmx_apply_refreshes_the_whole_view(self) -> None:
        group = self.group_scope(self.first_group)
        self.assertNotContains(
            self.client.get(reverse('users:statistics')),
            'Связь первой группы',
        )

        response = self.client.get(
            reverse('users:statistics'),
            {'member': group, 'period': '12'},
            headers={'HX-Request': 'true'},
        )

        body = response.content.decode()
        self.assertIn('id="statistics-view"', body)
        self.assertIn(f'value="{group}" selected', body)
        self.assertIn(self.first_account.name_account, body)
        self.assertNotIn(self.second_account.name_account, body)

        group_param = quote(group, safe='')
        refresh_url = link_with(body, 'refresh=1')
        export_url = link_with(body, reverse('users:statistics_export'))
        for url in (refresh_url, export_url):
            self.assertIn(group_param, url)

        refreshed = self.client.get(refresh_url, follow=True)
        self.assertContains(refreshed, 'Связь первой группы')
        self.assertNotContains(refreshed, 'Связь второй группы')

        content = self.client.get(export_url).content.decode()
        self.assertIn('Связь первой группы', content)
        self.assertNotIn('Связь второй группы', content)

    def test_a_non_numeric_group_id_is_ignored(self) -> None:
        response = self.client.get(
            reverse('users:statistics'),
            {'group_id': '²'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Связь первой группы')
        self.assertNotContains(response, 'Связь второй группы')


class CsvExportTests(PaymentCalendarTestCase):
    """The CSV export carries the recurring rows of the calendar."""

    def test_export_contains_the_waiting_recurring_date(self) -> None:
        self.make_schedule()

        response = self.client.get(reverse('users:statistics_export'))

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(
            f'Календарь,{TODAY},expense,Интернет,600.00',
            content,
        )


@override_settings(TIME_ZONE='Europe/Moscow')
class LocalDateTests(PaymentCalendarTestCase):
    """Overdue is judged by the local date the recurring screen uses."""

    def test_the_utc_day_is_already_overdue_after_midnight(self) -> None:
        start = LATE_UTC_EVENING.date()
        self.make_schedule(start_date=start)

        with mock.patch(
            'django.utils.timezone.now',
            return_value=LATE_UTC_EVENING,
        ):
            events = self.waiting_dates()

        shown = [event for event in events if event['date'] == start]
        self.assertTrue(shown)
        self.assertTrue(shown[0]['is_overdue'])

import threading
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, ClassVar, cast
from unittest import mock

from django.contrib.auth.models import Group
from django.db import close_old_connections, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationPreference,
)
from hasta_la_vista_money.notifications.services.notification_evaluation_service import (  # noqa: E501
    NotificationEvaluationService,
)
from hasta_la_vista_money.receipts.models import (
    Receipt,
    ReceiptProcessingErrorCode,
    ReceiptProcessingLog,
    ReceiptProcessingStage,
    ReceiptProcessingStatus,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import (
    BankStatementRow,
    BankStatementUpload,
    FamilyGroupMembership,
    User,
)
from hasta_la_vista_money.users.repositories.statement_row_repository import (
    StatementRowRepository,
)
from hasta_la_vista_money.users.tasks import _mark_upload_failed

NOW = datetime(2026, 9, 26, 12, 0, tzinfo=UTC)
TODAY = date(2026, 9, 26)


class MonitoringRulesTestCase(TestCase):
    user: ClassVar[User]
    bank: ClassVar[Bank]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()
        cls.bank = Bank.objects.get(code='SBERBANK')

    def setUp(self) -> None:
        self.container = ApplicationContainer()
        self.service = (
            self.container.notifications.notification_evaluation_service()
        )

    def preference(self, user: 'User | None' = None) -> NotificationPreference:
        preference, _ = NotificationPreference.objects.get_or_create(
            user=user or self.user,
        )
        return preference

    def link_family(self, *users: 'User') -> Group:
        group = Group.objects.create(name=f'Семья-{users[0].pk}-{users[-1].pk}')
        for user in users:
            FamilyGroupMembership.objects.create(
                group=group,
                user=user,
                role=FamilyGroupMembership.Role.OWNER,
            )
        return group

    def evaluate(
        self,
        user: 'User | None' = None,
        now: datetime = NOW,
    ) -> int:
        return cast(
            'int',
            self.service.evaluate_user(user or self.user, now=now),
        )

    def notifications(
        self,
        user: 'User | None' = None,
        kind: str | None = None,
    ) -> list[Notification]:
        queryset = Notification.objects.filter(user=user or self.user)
        if kind:
            queryset = queryset.filter(kind=kind)
        return list(queryset.order_by('pk'))

    def make_account(
        self,
        user: 'User',
        *,
        name: str = 'Карта',
        type_account: str = constants.ACCOUNT_TYPE_DEBIT_CARD,
        balance: str = '1000.00',
        currency: str = 'RUB',
        threshold: str | None = None,
    ) -> Account:
        return Account.objects.create(
            user=user,
            name_account=name,
            type_account=type_account,
            balance=Decimal(balance),
            currency=currency,
            bank=self.bank,
            low_balance_threshold=(
                Decimal(threshold) if threshold is not None else None
            ),
        )

    def make_category(
        self,
        user: 'User | None' = None,
        *,
        name: str = 'Еда',
        type_value: str = TransactionType.EXPENSE,
        parent: Category | None = None,
        system_kind: str = '',
    ) -> Category:
        return Category.objects.create(
            user=user or self.user,
            name=name,
            type=type_value,
            parent_category=parent,
            system_kind=system_kind,
        )

    def make_transaction(
        self,
        user: 'User | None' = None,
        *,
        account: Account | None = None,
        category: Category | None = None,
        amount: str = '100.00',
        moment: datetime | None = None,
        type_value: str = TransactionType.EXPENSE,
    ) -> Transaction:
        owner = user or self.user
        return Transaction.objects.create(
            user=owner,
            account=account or self.make_account(owner),
            category=category or self.make_category(owner),
            type=type_value,
            amount=Decimal(amount),
            date=moment or NOW,
        )


class BudgetLimitRuleTest(MonitoringRulesTestCase):
    def test_multilevel_budget_uses_descendant_fact(self) -> None:
        account = self.make_account(self.user)
        root = self.make_category(name='Food')
        stores = self.make_category(name='Stores', parent=root)
        groceries = self.make_category(name='Groceries', parent=stores)
        Budget.objects.create(
            user=self.user,
            category=stores,
            period=TODAY.replace(day=1),
            amount_limit=Decimal('500.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(account=account, category=root, amount='100.00')
        self.make_transaction(
            account=account,
            category=groceries,
            amount='600.00',
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.BUDGET_LIMIT,
        )
        self.assertEqual(len(notifications), 1)
        self.assertIn('600.00 RUB', notifications[0].message)
        self.assertNotIn('700.00 RUB', notifications[0].message)

    def test_overlapping_groups_use_own_members_for_in_app_alert(
        self,
    ) -> None:
        member_a = UserFactory.create()
        member_b = UserFactory.create()
        group_a = self.link_family(self.user, member_a)
        group_b = self.link_family(self.user, member_b)
        period = date(2026, 9, 1)
        for group in (group_a, group_b):
            Budget.objects.create(
                group=group,
                period=period,
                amount_limit=Decimal('1000.00'),
                currency='RUB',
                alert_threshold=80,
            )
        for owner, amount in (
            (self.user, '100.00'),
            (member_a, '1000.00'),
            (member_b, '500.00'),
        ):
            account = self.make_account(owner)
            self.make_transaction(
                owner,
                account=account,
                category=self.make_category(owner),
                amount=amount,
                moment=NOW,
            )
        NotificationPreference.objects.update_or_create(
            user=self.user,
            defaults={
                'include_family_critical': True,
                'notify_budget': True,
            },
        )

        self.service.evaluate_user(
            self.user,
            now=NOW,
            kinds=[Notification.Kind.BUDGET_LIMIT],
        )

        notifications = list(
            Notification.objects.filter(
                user=self.user,
                kind=Notification.Kind.BUDGET_LIMIT,
                payload__is_family=True,
            ).order_by('pk'),
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertIn('1100.00 RUB', notification.message)
        self.assertNotIn('1600.00 RUB', notification.message)
        self.assertEqual(notification.payload['group_id'], group_a.pk)
        self.assertEqual(
            notification.payload['family_member_ids'],
            sorted([self.user.pk, member_a.pk]),
        )

    def test_subcategory_budget_uses_own_fact(self) -> None:
        account = self.make_account(self.user)
        root = self.make_category(name='Food')
        child = self.make_category(name='Cafe', parent=root)
        Budget.objects.create(
            user=self.user,
            category=child,
            period=TODAY.replace(day=1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(account=account, category=root, amount='500.00')
        self.make_transaction(account=account, category=child, amount='1200.00')

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.BUDGET_LIMIT,
        )
        self.assertEqual(len(notifications), 1)
        self.assertIn('1200.00 RUB', notifications[0].message)
        self.assertEqual(notifications[0].payload['state'], 'exceeded')

    def test_root_budget_includes_subcategory_fact(self) -> None:
        account = self.make_account(self.user)
        root = self.make_category(name='Food')
        child = self.make_category(name='Cafe', parent=root)
        Budget.objects.create(
            user=self.user,
            category=root,
            period=TODAY.replace(day=1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(account=account, category=root, amount='100.00')
        self.make_transaction(account=account, category=child, amount='1100.00')

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.BUDGET_LIMIT,
        )
        self.assertEqual(len(notifications), 1)
        self.assertIn('1200.00 RUB', notifications[0].message)
        self.assertEqual(notifications[0].payload['state'], 'exceeded')

    def test_income_budget_is_ignored(self) -> None:
        account = self.make_account(self.user)
        income_category = self.make_category(
            name='Salary',
            type_value=TransactionType.INCOME,
        )
        Budget.objects.create(
            user=self.user,
            category=income_category,
            period=TODAY.replace(day=1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
        )
        self.make_transaction(
            account=account,
            category=income_category,
            amount='2000.00',
            type_value=TransactionType.INCOME,
        )

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.BUDGET_LIMIT),
            [],
        )

    def test_family_group_overall_limit_used_instead_of_personal(self) -> None:
        member = UserFactory.create()
        group = self.link_family(self.user, member)
        for user in (self.user, member):
            Budget.objects.create(
                user=user,
                period=date(2026, 10, 1),
                amount_limit=Decimal('300.00'),
                currency='RUB',
                alert_threshold=80,
            )
        Budget.objects.create(
            group=group,
            period=date(2026, 10, 1),
            amount_limit=Decimal('2000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        account = self.make_account(self.user)
        self.make_transaction(
            account=account,
            category=self.make_category(self.user),
            amount='1600.00',
            moment=datetime(2026, 10, 15, 12, 0, tzinfo=UTC),
        )
        rule = self.container.notifications.budget_limit_rule()

        results = rule.evaluate(
            [self.user, member],
            self.preference(self.user),
            date(2026, 10, 15),
            now=datetime(2026, 10, 15, 13, 0, tzinfo=UTC),
            is_family=True,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].severity, Notification.Severity.WARNING)
        self.assertIn('2000.00 RUB', results[0].message)
        self.assertIn('1600.00 RUB', results[0].message)

    def test_over_limit_is_danger_and_critical(self) -> None:
        account = self.make_account(self.user)
        category = self.make_category()
        Budget.objects.create(
            user=self.user,
            category=category,
            period=TODAY.replace(day=1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(
            account=account,
            category=category,
            amount='1200.00',
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.BUDGET_LIMIT,
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertEqual(notification.severity, Notification.Severity.DANGER)
        self.assertTrue(notification.payload['is_critical'])
        self.assertEqual(notification.currency, 'RUB')
        self.assertIn('1200.00 RUB', notification.message)
        self.assertIn('1000.00 RUB', notification.message)
        self.assertNotIn('1200', notification.masked_message)
        self.assertNotIn('1000', notification.masked_message)
        self.assertEqual(
            notification.action_url,
            reverse('budget:list'),
        )
        self.assertNotEqual(notification.action_label, '')

    def test_alert_threshold_is_warning(self) -> None:
        account = self.make_account(self.user)
        Budget.objects.create(
            user=self.user,
            period=TODAY.replace(day=1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(account=account, amount='850.00')

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.BUDGET_LIMIT,
        )
        self.assertEqual(len(notifications), 1)
        self.assertEqual(
            notifications[0].severity,
            Notification.Severity.WARNING,
        )
        self.assertFalse(notifications[0].payload['is_critical'])
        self.assertIn('850.00 RUB', notifications[0].message)

    def test_burn_rate_warning_starts_after_day_five(self) -> None:
        account = self.make_account(self.user)
        category = self.make_category()
        Budget.objects.create(
            user=self.user,
            category=category,
            period=date(2026, 9, 1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(
            account=account,
            category=category,
            amount='550.00',
            moment=datetime(2026, 9, 5, 12, 0, tzinfo=UTC),
        )

        self.evaluate(now=datetime(2026, 9, 5, 13, 0, tzinfo=UTC))
        self.assertEqual(
            self.notifications(kind=Notification.Kind.BUDGET_LIMIT),
            [],
        )

        self.evaluate(now=datetime(2026, 9, 6, 13, 0, tzinfo=UTC))

        notifications = self.notifications(
            kind=Notification.Kind.BUDGET_LIMIT,
        )
        self.assertEqual(len(notifications), 1)
        self.assertEqual(
            notifications[0].severity,
            Notification.Severity.INFO,
        )
        self.assertNotIn('550', notifications[0].masked_message)

    def test_mandatory_category_skips_burn_rate_but_keeps_threshold(
        self,
    ) -> None:
        account = self.make_account(self.user)
        category = self.make_category()
        category.is_mandatory = True
        category.save(update_fields=['is_mandatory'])
        Budget.objects.create(
            user=self.user,
            category=category,
            period=date(2026, 9, 1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(
            account=account,
            category=category,
            amount='550.00',
            moment=datetime(2026, 9, 6, 12, 0, tzinfo=UTC),
        )
        now = datetime(2026, 9, 6, 13, 0, tzinfo=UTC)

        self.evaluate(now=now)

        self.assertEqual(
            self.notifications(kind=Notification.Kind.BUDGET_LIMIT),
            [],
        )

        self.make_transaction(
            account=account,
            category=category,
            amount='300.00',
            moment=datetime(2026, 9, 6, 13, 30, tzinfo=UTC),
        )
        self.evaluate(now=now)

        notifications = self.notifications(
            kind=Notification.Kind.BUDGET_LIMIT,
        )
        self.assertEqual(len(notifications), 1)
        self.assertEqual(
            notifications[0].severity,
            Notification.Severity.WARNING,
        )
        self.assertEqual(notifications[0].payload['state'], 'threshold')

    def test_mandatory_category_still_reports_exceeded(self) -> None:
        account = self.make_account(self.user)
        category = self.make_category()
        category.is_mandatory = True
        category.save(update_fields=['is_mandatory'])
        Budget.objects.create(
            user=self.user,
            category=category,
            period=date(2026, 9, 1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(
            account=account,
            category=category,
            amount='1200.00',
            moment=datetime(2026, 9, 6, 12, 0, tzinfo=UTC),
        )

        self.evaluate(now=datetime(2026, 9, 6, 13, 0, tzinfo=UTC))

        notifications = self.notifications(
            kind=Notification.Kind.BUDGET_LIMIT,
        )
        self.assertEqual(len(notifications), 1)
        self.assertEqual(
            notifications[0].severity,
            Notification.Severity.DANGER,
        )
        self.assertEqual(notifications[0].payload['state'], 'exceeded')

    def test_currency_isolation_ignores_other_currency_expenses(self) -> None:
        rub_account = self.make_account(self.user, currency='RUB')
        usd_account = self.make_account(
            self.user,
            name='USD',
            currency='USD',
        )
        category = self.make_category()
        Budget.objects.create(
            user=self.user,
            category=category,
            period=TODAY.replace(day=1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(
            account=rub_account,
            category=category,
            amount='100.00',
        )
        self.make_transaction(
            account=usd_account,
            category=category,
            amount='5000.00',
        )

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.BUDGET_LIMIT),
            [],
        )

    def test_uses_local_calendar_month(self) -> None:
        self.user.timezone_name = 'Europe/Moscow'
        self.user.save(update_fields=['timezone_name'])
        account = self.make_account(self.user)
        category = self.make_category()
        Budget.objects.create(
            user=self.user,
            category=category,
            period=date(2026, 10, 1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(
            account=account,
            category=category,
            amount='1200.00',
            moment=datetime(2026, 9, 30, 22, 30, tzinfo=UTC),
        )

        self.evaluate(now=datetime(2026, 9, 30, 22, 0, tzinfo=UTC))

        self.assertEqual(
            len(self.notifications(kind=Notification.Kind.BUDGET_LIMIT)),
            1,
        )

    def test_family_shared_budget_notifies_all_members(self) -> None:
        member = UserFactory.create()
        self.link_family(self.user, member)
        for user in (self.user, member):
            preference = self.preference(user)
            preference.include_family_critical = True
            preference.save(update_fields=['include_family_critical'])
        account = self.make_account(member)
        category = self.make_category(member)
        Budget.objects.create(
            user=member,
            category=category,
            period=TODAY.replace(day=1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(
            member,
            account=account,
            category=category,
            amount='1200.00',
        )

        self.evaluate(self.user)
        self.evaluate(member)

        for recipient in (self.user, member):
            family = [
                item
                for item in self.notifications(
                    recipient,
                    kind=Notification.Kind.BUDGET_LIMIT,
                )
                if item.payload.get('is_family')
            ]
            self.assertEqual(len(family), 1)
            self.assertEqual(
                family[0].payload['family_member_ids'],
                sorted([self.user.pk, member.pk]),
            )
            self.assertEqual(family[0].payload['owner_id'], member.pk)
            self.assertTrue(family[0].payload['is_critical'])
            self.assertTrue(family[0].dedup_key.startswith('family:'))
            self.assertEqual(
                family[0].action_url,
                f'{reverse("budget:list")}?scope=family',
            )

    def test_family_budget_requires_include_family_critical(self) -> None:
        member = UserFactory.create()
        self.link_family(self.user, member)
        account = self.make_account(member)
        category = self.make_category(member)
        Budget.objects.create(
            user=member,
            category=category,
            period=TODAY.replace(day=1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(
            member,
            account=account,
            category=category,
            amount='1200.00',
        )

        self.evaluate(self.user)
        self.assertEqual(
            self.notifications(
                self.user,
                kind=Notification.Kind.BUDGET_LIMIT,
            ),
            [],
        )

        preference = self.preference(self.user)
        preference.include_family_critical = True
        preference.save(update_fields=['include_family_critical'])
        self.evaluate(self.user)

        family = [
            item
            for item in self.notifications(
                self.user,
                kind=Notification.Kind.BUDGET_LIMIT,
            )
            if item.payload.get('is_family')
        ]
        self.assertEqual(len(family), 1)
        self.assertEqual(family[0].payload['owner_id'], member.pk)

    def test_family_budget_filters_noncritical_limit(self) -> None:
        member = UserFactory.create()
        self.link_family(self.user, member)
        preference = self.preference(self.user)
        preference.include_family_critical = True
        preference.save(update_fields=['include_family_critical'])
        account = self.make_account(member)
        category = self.make_category(member)
        Budget.objects.create(
            user=member,
            category=category,
            period=TODAY.replace(day=1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        self.make_transaction(
            member,
            account=account,
            category=category,
            amount='850.00',
        )

        self.evaluate(self.user)

        self.assertEqual(
            self.notifications(
                self.user,
                kind=Notification.Kind.BUDGET_LIMIT,
            ),
            [],
        )

    def test_category_burn_rate_uses_owner_timezone(self) -> None:
        owner = UserFactory.create()
        owner.timezone_name = 'Europe/Moscow'
        owner.save(update_fields=['timezone_name'])
        member = UserFactory.create()
        member.timezone_name = 'America/Los_Angeles'
        member.save(update_fields=['timezone_name'])
        account = self.make_account(owner)
        category = self.make_category(owner)
        Budget.objects.create(
            user=owner,
            category=category,
            period=date(2026, 10, 1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        now = datetime(2026, 10, 5, 23, 0, tzinfo=UTC)
        self.make_transaction(
            owner,
            account=account,
            category=category,
            amount='550.00',
            moment=datetime(2026, 10, 5, 23, 30, tzinfo=UTC),
        )
        rule = self.container.notifications.budget_limit_rule()

        results = rule.evaluate(
            [owner, member],
            self.preference(owner),
            date(2026, 10, 5),
            now=now,
            is_family=True,
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].payload['state'], 'burn_rate')

    def test_overall_burn_rate_uses_one_family_calendar(self) -> None:
        owner = UserFactory.create()
        owner.timezone_name = 'Europe/Moscow'
        owner.save(update_fields=['timezone_name'])
        member = UserFactory.create()
        member.timezone_name = 'America/Los_Angeles'
        member.save(update_fields=['timezone_name'])
        group = self.link_family(owner, member)
        account = self.make_account(owner)
        Budget.objects.create(
            group=group,
            period=date(2026, 10, 1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
            alert_threshold=80,
        )
        now = datetime(2026, 10, 5, 23, 0, tzinfo=UTC)
        self.make_transaction(
            owner,
            account=account,
            category=self.make_category(owner),
            amount='550.00',
            moment=datetime(2026, 10, 5, 23, 30, tzinfo=UTC),
        )
        rule = self.container.notifications.budget_limit_rule()

        forward = rule.evaluate(
            [owner, member],
            self.preference(owner),
            date(2026, 10, 5),
            now=now,
            is_family=True,
        )
        reverse_order = rule.evaluate(
            [member, owner],
            self.preference(owner),
            date(2026, 10, 5),
            now=now,
            is_family=True,
        )

        self.assertEqual(len(forward), 1)
        self.assertEqual(len(reverse_order), 1)
        self.assertEqual(forward[0].payload['state'], 'burn_rate')
        self.assertEqual(reverse_order[0].payload['state'], 'burn_rate')

    def test_overall_family_limit_uses_unified_calendar_at_boundary(
        self,
    ) -> None:
        owner = UserFactory.create()
        owner.timezone_name = 'Europe/Moscow'
        owner.save(update_fields=['timezone_name'])
        member = UserFactory.create()
        member.timezone_name = 'America/Los_Angeles'
        member.save(update_fields=['timezone_name'])
        owner_account = self.make_account(owner)
        member_account = self.make_account(member)
        owner_category = self.make_category(owner)
        member_category = self.make_category(member)
        group = self.link_family(owner, member)
        now = datetime(2026, 8, 31, 23, 30, tzinfo=UTC)
        for period in (date(2026, 8, 1), date(2026, 9, 1)):
            Budget.objects.create(
                group=group,
                period=period,
                amount_limit=Decimal('1000.00'),
                currency='RUB',
                alert_threshold=80,
            )
        historical = datetime(2026, 8, 15, 12, 0, tzinfo=UTC)
        boundary = datetime(2026, 8, 31, 22, 0, tzinfo=UTC)
        self.make_transaction(
            owner,
            account=owner_account,
            category=owner_category,
            amount='400.00',
            moment=historical,
        )
        self.make_transaction(
            member,
            account=member_account,
            category=member_category,
            amount='400.00',
            moment=historical,
        )
        self.make_transaction(
            owner,
            account=owner_account,
            category=owner_category,
            amount='500.00',
            moment=boundary,
        )
        self.make_transaction(
            member,
            account=member_account,
            category=member_category,
            amount='500.00',
            moment=boundary,
        )
        rule = self.container.notifications.budget_limit_rule()

        for evaluation_now in (
            now,
            datetime(2026, 9, 1, 8, 0, tzinfo=UTC),
        ):
            results = rule.evaluate(
                [owner, member],
                self.preference(owner),
                date(2026, 8, 31),
                now=evaluation_now,
                is_family=True,
            )

            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].payload['period'], '2026-09-01')
            self.assertEqual(results[0].payload['fact'], '1000.00')
            self.assertEqual(results[0].payload['state'], 'exceeded')

    def test_preference_disables_and_resolves_budget_rule(self) -> None:
        account = self.make_account(self.user)
        Budget.objects.create(
            user=self.user,
            period=TODAY.replace(day=1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
        )
        self.make_transaction(account=account, amount='1200.00')
        self.evaluate()
        self.assertEqual(
            len(self.notifications(kind=Notification.Kind.BUDGET_LIMIT)),
            1,
        )

        preference = self.preference()
        preference.notify_budget = False
        preference.save(update_fields=['notify_budget'])
        self.evaluate()

        notification = self.notifications(
            kind=Notification.Kind.BUDGET_LIMIT,
        )[0]
        self.assertEqual(notification.status, Notification.Status.RESOLVED)
        self.assertIsNotNone(notification.resolved_at)

    def test_budget_auto_resolves_when_limit_removed(self) -> None:
        account = self.make_account(self.user)
        budget = Budget.objects.create(
            user=self.user,
            period=TODAY.replace(day=1),
            amount_limit=Decimal('1000.00'),
            currency='RUB',
        )
        self.make_transaction(account=account, amount='1200.00')
        self.evaluate()

        budget.delete()
        self.evaluate()

        notification = self.notifications(
            kind=Notification.Kind.BUDGET_LIMIT,
        )[0]
        self.assertEqual(notification.status, Notification.Status.RESOLVED)


class ExpenseAnomalyRuleTest(MonitoringRulesTestCase):
    def _history(
        self,
        account: Account,
        category: Category,
        *,
        amount: str = '5000.00',
        months: tuple[int, ...] = (6, 7),
    ) -> None:
        for month in months:
            self.make_transaction(
                account=account,
                category=category,
                amount=amount,
                moment=datetime(2026, month, 15, 12, 0, tzinfo=UTC),
            )

    def test_detects_excess_over_average_after_day_ten(self) -> None:
        account = self.make_account(self.user)
        category = self.make_category(name='Кафе')
        self._history(account, category)
        self.make_transaction(
            account=account,
            category=category,
            amount='8000.00',
            moment=datetime(2026, 9, 15, 12, 0, tzinfo=UTC),
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.EXPENSE_ANOMALY,
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertEqual(notification.severity, Notification.Severity.WARNING)
        self.assertFalse(notification.payload['is_critical'])
        self.assertEqual(notification.currency, 'RUB')
        self.assertIn('8000.00 RUB', notification.message)
        self.assertIn('3333.33 RUB', notification.message)
        self.assertNotIn('8000', notification.masked_message)
        self.assertIn(
            f'category=expense-{category.pk}',
            notification.action_url,
        )
        self.assertTrue(
            notification.action_url.startswith(reverse('finances')),
        )
        self.assertEqual(
            notification.payload['month'],
            '2026-09',
        )

    def test_requires_at_least_two_history_months(self) -> None:
        account = self.make_account(self.user)
        category = self.make_category()
        self._history(account, category, months=(7,))
        self.make_transaction(
            account=account,
            category=category,
            amount='8000.00',
            moment=datetime(2026, 9, 15, 12, 0, tzinfo=UTC),
        )

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.EXPENSE_ANOMALY),
            [],
        )

    def test_projection_before_day_ten(self) -> None:
        account = self.make_account(self.user)
        category = self.make_category()
        self._history(account, category)
        self.make_transaction(
            account=account,
            category=category,
            amount='1200.00',
            moment=datetime(2026, 9, 5, 12, 0, tzinfo=UTC),
        )

        self.evaluate(now=datetime(2026, 9, 5, 13, 0, tzinfo=UTC))

        notifications = self.notifications(
            kind=Notification.Kind.EXPENSE_ANOMALY,
        )
        self.assertEqual(len(notifications), 1)
        self.assertIn('7200.00 RUB', notifications[0].message)

    def test_ignores_future_transactions_of_current_month(self) -> None:
        account = self.make_account(self.user)
        category = self.make_category()
        self._history(account, category)
        self.make_transaction(
            account=account,
            category=category,
            amount='8000.00',
            moment=datetime(2026, 9, 20, 12, 0, tzinfo=UTC),
        )

        self.evaluate(now=datetime(2026, 9, 15, 13, 0, tzinfo=UTC))
        self.assertEqual(
            self.notifications(kind=Notification.Kind.EXPENSE_ANOMALY),
            [],
        )

        self.evaluate(now=datetime(2026, 9, 21, 13, 0, tzinfo=UTC))
        self.assertEqual(
            len(
                self.notifications(
                    kind=Notification.Kind.EXPENSE_ANOMALY,
                ),
            ),
            1,
        )

    def test_currency_isolation_for_anomalies(self) -> None:
        rub_account = self.make_account(self.user)
        usd_account = self.make_account(
            self.user,
            name='USD',
            currency='USD',
        )
        category = self.make_category()
        self._history(rub_account, category)
        self.make_transaction(
            account=rub_account,
            category=category,
            amount='2000.00',
            moment=datetime(2026, 9, 15, 12, 0, tzinfo=UTC),
        )
        self.make_transaction(
            account=usd_account,
            category=category,
            amount='90000.00',
            moment=datetime(2026, 9, 15, 12, 0, tzinfo=UTC),
        )

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.EXPENSE_ANOMALY),
            [],
        )

    def test_auto_resolves_when_spending_reverts(self) -> None:
        account = self.make_account(self.user)
        category = self.make_category()
        self._history(account, category)
        current = self.make_transaction(
            account=account,
            category=category,
            amount='8000.00',
            moment=datetime(2026, 9, 15, 12, 0, tzinfo=UTC),
        )
        self.evaluate()
        self.assertEqual(
            len(self.notifications(kind=Notification.Kind.EXPENSE_ANOMALY)),
            1,
        )

        current.amount = Decimal('100.00')
        current.save(update_fields=['amount'])
        self.evaluate()

        notification = self.notifications(
            kind=Notification.Kind.EXPENSE_ANOMALY,
        )[0]
        self.assertEqual(notification.status, Notification.Status.RESOLVED)


class LowBalanceRuleTest(MonitoringRulesTestCase):
    def test_low_balance_is_warning_with_currency(self) -> None:
        account = self.make_account(
            self.user,
            balance='500.00',
            currency='RUB',
            threshold='1000.00',
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.LOW_BALANCE,
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertEqual(notification.severity, Notification.Severity.WARNING)
        self.assertFalse(notification.payload['is_critical'])
        self.assertEqual(notification.currency, 'RUB')
        self.assertIn('500.00 RUB', notification.message)
        self.assertIn('1000.00 RUB', notification.message)
        self.assertNotIn('500', notification.masked_message)
        self.assertEqual(
            notification.action_url,
            reverse('finance_account:list'),
        )
        self.assertEqual(
            notification.dedup_key,
            f'low_balance:{account.pk}',
        )

    def test_ignores_archived_and_deposit_accounts(self) -> None:
        archived = self.make_account(
            self.user,
            name='Архив',
            balance='10.00',
            threshold='1000.00',
        )
        Account.objects.filter(pk=archived.pk).update(
            archived_at=timezone.now(),
        )
        deposit = Account.objects.create_deposit(
            user=self.user,
            name_account='Вклад',
            bank=self.bank,
            currency='RUB',
            balance=Decimal('10.00'),
        )
        Account.objects.filter(pk=deposit.pk).update(
            low_balance_threshold=Decimal('1000.00'),
        )

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.LOW_BALANCE),
            [],
        )

    def test_resolves_after_top_up(self) -> None:
        account = self.make_account(
            self.user,
            balance='500.00',
            threshold='1000.00',
        )
        self.evaluate()

        Account.objects.filter(pk=account.pk).update(
            balance=Decimal('1500.00'),
        )
        self.evaluate()

        notification = self.notifications(
            kind=Notification.Kind.LOW_BALANCE,
        )[0]
        self.assertEqual(notification.status, Notification.Status.RESOLVED)


class ReceiptErrorRuleTest(MonitoringRulesTestCase):
    def _failed_log(self, **overrides: Any) -> ReceiptProcessingLog:
        account_value = overrides.pop('account', None)
        account = (
            account_value
            if isinstance(account_value, Account)
            else self.make_account(self.user)
        )
        values: dict[str, Any] = {
            'user': self.user,
            'account': account,
            'status': ReceiptProcessingStatus.FAILED,
            'fiscal_key': 'fiscal-1',
            'error_code': ReceiptProcessingErrorCode.FNS_UNAVAILABLE,
            'error_stage': ReceiptProcessingStage.FNS,
            'error_message': 'ФНС недоступна',
        }
        values.update(overrides)
        log = ReceiptProcessingLog.objects.create(**values)
        ReceiptProcessingLog.objects.filter(pk=log.pk).update(
            created_at=NOW - timedelta(days=1),
        )
        return log

    def test_recent_failed_receipt_is_danger_and_critical(self) -> None:
        log = self._failed_log()

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.RECEIPT_ERROR,
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertEqual(notification.severity, Notification.Severity.DANGER)
        self.assertTrue(notification.payload['is_critical'])
        self.assertIn('ФНС недоступна', notification.message)
        self.assertNotIn('ФНС недоступна', notification.masked_message)
        self.assertEqual(
            notification.action_url,
            reverse('receipts:list'),
        )
        self.assertEqual(notification.payload['log_id'], log.pk)
        self.assertEqual(notification.currency, 'RUB')

    def test_ignores_failed_log_older_than_seven_days(self) -> None:
        log = self._failed_log()
        ReceiptProcessingLog.objects.filter(pk=log.pk).update(
            created_at=NOW - timedelta(days=8),
        )

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.RECEIPT_ERROR),
            [],
        )

    def test_window_uses_last_failed_transition(self) -> None:
        log = self._failed_log()
        ReceiptProcessingLog.objects.filter(pk=log.pk).update(
            created_at=NOW - timedelta(days=30),
            failed_at=NOW - timedelta(days=1),
        )

        self.evaluate()

        self.assertEqual(
            len(self.notifications(kind=Notification.Kind.RECEIPT_ERROR)),
            1,
        )

    def test_old_failed_transition_ignored_even_for_recent_log(self) -> None:
        log = self._failed_log()
        ReceiptProcessingLog.objects.filter(pk=log.pk).update(
            created_at=NOW - timedelta(days=1),
            failed_at=NOW - timedelta(days=8),
        )

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.RECEIPT_ERROR),
            [],
        )

    def test_resolves_when_same_fiscal_key_receipt_exists(self) -> None:
        log = self._failed_log()
        self.evaluate()

        Receipt.objects.create(
            user=self.user,
            account=log.account,
            receipt_date=NOW,
            total_sum=Decimal('120.00'),
            fiscal_key='fiscal-1',
        )
        self.evaluate()

        notification = self.notifications(
            kind=Notification.Kind.RECEIPT_ERROR,
        )[0]
        self.assertEqual(notification.status, Notification.Status.RESOLVED)

    def test_resolves_when_failed_log_deleted(self) -> None:
        log = self._failed_log()
        self.evaluate()

        log.delete()
        self.evaluate()

        notification = self.notifications(
            kind=Notification.Kind.RECEIPT_ERROR,
        )[0]
        self.assertEqual(notification.status, Notification.Status.RESOLVED)


class StatementIssueRuleTest(MonitoringRulesTestCase):
    def _upload(
        self,
        *,
        account: Account | None = None,
        owner: 'User | None' = None,
        **overrides: Any,
    ) -> BankStatementUpload:
        user = owner or self.user
        values: dict[str, Any] = {
            'user': user,
            'account': account or self.make_account(user),
            'pdf_file': 'statements/statement.pdf',
            'status': BankStatementUpload.Status.AWAITING_CONFIRMATION,
            'total_transactions': 1,
            'expires_at': NOW + timedelta(days=10),
            'statement_period_from': date(2026, 9, 1),
            'statement_period_to': date(2026, 9, 26),
        }
        values.update(overrides)
        return BankStatementUpload.objects.create(**values)

    def _row(
        self,
        upload: BankStatementUpload,
        *,
        decision: str = BankStatementRow.Decision.AWAITING_MARKUP,
        transaction_date: datetime | None = None,
        amount: str = '500.00',
        position: int = 1,
        decided_at: datetime | None = None,
    ) -> BankStatementRow:
        return BankStatementRow.objects.create(
            upload=upload,
            source_row_position=position,
            decision=decision,
            transaction_type=BankStatementRow.TransactionType.EXPENSE,
            transaction_date=transaction_date or NOW,
            amount=Decimal(amount),
            description='Операция',
            decided_at=decided_at,
        )

    def test_expiring_upload_with_open_rows_is_critical(self) -> None:
        account = self.make_account(self.user, name='Карта')
        upload = self._upload(
            account=account,
            expires_at=NOW + timedelta(days=2),
        )
        self._row(upload)

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.STATEMENT_ISSUE,
        )
        self.assertEqual(len(notifications), 1)
        notification = notifications[0]
        self.assertEqual(notification.severity, Notification.Severity.DANGER)
        self.assertTrue(notification.payload['is_critical'])
        self.assertEqual(notification.currency, 'RUB')
        self.assertIn('Карта', notification.message)
        self.assertEqual(
            notification.action_url,
            reverse(
                'finance_account:bank_statement_markup',
                args=[upload.pk],
            ),
        )
        self.assertNotEqual(notification.action_label, '')

    def test_expiring_reconciliation_upload_links_reconciliation(self) -> None:
        upload = self._upload(expires_at=NOW + timedelta(days=1))
        self._row(
            upload,
            decision=BankStatementRow.Decision.PENDING,
        )

        self.evaluate()

        notification = self.notifications(
            kind=Notification.Kind.STATEMENT_ISSUE,
        )[0]
        self.assertEqual(
            notification.action_url,
            reverse(
                'finance_account:bank_statement_reconciliation',
                args=[upload.pk],
            ),
        )

    def test_expiry_resolves_when_rows_resolved_or_cleaned(self) -> None:
        upload = self._upload(expires_at=NOW + timedelta(days=2))
        row = self._row(upload)
        self.evaluate()

        row.decision = BankStatementRow.Decision.LINKED
        row.save(update_fields=['decision'])
        self.evaluate()

        notification = self.notifications(
            kind=Notification.Kind.STATEMENT_ISSUE,
        )[0]
        self.assertEqual(notification.status, Notification.Status.RESOLVED)

    def test_unexplained_balance_discrepancy_is_warning(self) -> None:
        account = self.make_account(self.user, balance='1000.00')
        upload = self._upload(
            account=account,
            status=BankStatementUpload.Status.COMPLETED,
            statement_closing_balance=Decimal('900.00'),
            account_balance_after=Decimal('1000.00'),
            balance_discrepancy=Decimal('-100.00'),
            balance_currency='RUB',
            balance_type=BankStatementUpload.BalanceType.CLOSING_DAY,
            balance_bank_date=TODAY,
            balance_result=BankStatementUpload.BalanceResult.DISCREPANCY,
            balance_is_actual=True,
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.STATEMENT_ISSUE,
        )
        discrepancy = [
            item
            for item in notifications
            if item.payload.get('issue') == 'discrepancy'
        ]
        self.assertEqual(len(discrepancy), 1)
        notification = discrepancy[0]
        self.assertEqual(notification.severity, Notification.Severity.WARNING)
        self.assertFalse(notification.payload['is_critical'])
        self.assertIn('100.00 RUB', notification.message)
        self.assertNotIn('100', notification.masked_message)
        self.assertTrue(
            notification.action_url.startswith(
                reverse('finance_account:accounting_control'),
            ),
        )
        self.assertIn(f'account={account.pk}', notification.action_url)

        BankStatementUpload.objects.filter(pk=upload.pk).update(
            balance_explanation_code=(
                BankStatementUpload.ExplanationCode.BANK_POSTING_DATE_DIFFERENCE
            ),
        )
        self.evaluate()

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.RESOLVED)

    def test_failed_upload_is_critical_with_error_message(self) -> None:
        account = self.make_account(self.user)
        self._upload(
            account=account,
            status=BankStatementUpload.Status.FAILED,
            error_message='Ошибка парсинга: битый PDF',
            failed_count=1,
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.STATEMENT_ISSUE,
        )
        failed = [
            item
            for item in notifications
            if item.payload.get('issue') == 'failed'
        ]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0].severity, Notification.Severity.DANGER)
        self.assertTrue(failed[0].payload['is_critical'])
        self.assertIn('битый PDF', failed[0].message)
        self.assertTrue(
            failed[0].action_url.startswith(
                reverse('finance_account:accounting_control'),
            ),
        )

    def test_old_pending_card_repayment_is_warning(self) -> None:
        card = self.make_account(
            self.user,
            name='Кредитка',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            balance='90000.00',
        )
        upload = self._upload(account=card)
        row = self._row(
            upload,
            decision=BankStatementRow.Decision.NEEDS_TRANSFER,
            transaction_date=NOW - timedelta(days=10),
            amount='700.00',
            decided_at=NOW - timedelta(days=3),
        )

        self.evaluate()

        notifications = self.notifications(
            kind=Notification.Kind.STATEMENT_ISSUE,
        )
        repayments = [
            item
            for item in notifications
            if item.payload.get('issue') == 'repayment'
        ]
        self.assertEqual(len(repayments), 1)
        notification = repayments[0]
        self.assertEqual(notification.severity, Notification.Severity.WARNING)
        self.assertFalse(notification.payload['is_critical'])
        self.assertIn('700.00 RUB', notification.message)
        transition = (NOW - timedelta(days=3)).strftime(
            constants.STATEMENT_DATE_FORMAT,
        )
        old_bank_day = (NOW - timedelta(days=10)).strftime(
            constants.STATEMENT_DATE_FORMAT,
        )
        self.assertIn(transition, notification.message)
        self.assertNotIn(old_bank_day, notification.message)
        self.assertNotIn('700', notification.masked_message)

        row.decision = BankStatementRow.Decision.TRANSFERRED
        row.save(update_fields=['decision'])
        self.evaluate()

        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.RESOLVED)

    def test_recent_pending_card_repayment_not_reported(self) -> None:
        card = self.make_account(
            self.user,
            name='Кредитка',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            balance='90000.00',
        )
        upload = self._upload(account=card)
        self._row(
            upload,
            decision=BankStatementRow.Decision.NEEDS_TRANSFER,
            transaction_date=NOW - timedelta(days=2),
            decided_at=NOW - timedelta(days=2),
        )

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.STATEMENT_ISSUE),
            [],
        )

    def test_fresh_import_of_old_operation_not_reported(self) -> None:
        card = self.make_account(
            self.user,
            name='Кредитка',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            balance='90000.00',
        )
        upload = self._upload(account=card)
        row = self._row(
            upload,
            decision=BankStatementRow.Decision.NEEDS_TRANSFER,
            transaction_date=NOW - timedelta(days=30),
        )
        BankStatementRow.objects.filter(pk=row.pk).update(
            created_at=NOW,
            decided_at=None,
        )

        self.evaluate()

        self.assertEqual(
            self.notifications(kind=Notification.Kind.STATEMENT_ISSUE),
            [],
        )

    def test_reopened_transfer_resets_age(self) -> None:
        card = self.make_account(
            self.user,
            name='Кредитка',
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
            balance='90000.00',
        )
        upload = self._upload(account=card)
        row = self._row(
            upload,
            decision=BankStatementRow.Decision.TRANSFERRED,
            transaction_date=NOW - timedelta(days=30),
            decided_at=NOW - timedelta(days=3),
        )
        BankStatementRow.objects.filter(pk=row.pk).update(
            created_at=NOW - timedelta(days=30),
        )

        with mock.patch(
            'hasta_la_vista_money.users.repositories.'
            'statement_row_repository.timezone.now',
            return_value=NOW,
        ):
            StatementRowRepository.reopen_rows(
                [row.pk],
                BankStatementRow.Decision.NEEDS_TRANSFER,
                clear_canonical=False,
            )

        row.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.NEEDS_TRANSFER,
        )
        self.assertEqual(row.decided_at, NOW)
        self.evaluate()
        self.assertEqual(
            self.notifications(kind=Notification.Kind.STATEMENT_ISSUE),
            [],
        )

        self.evaluate(now=NOW + timedelta(days=3))

        notifications = self.notifications(
            kind=Notification.Kind.STATEMENT_ISSUE,
        )
        repayments = [
            item
            for item in notifications
            if item.payload.get('issue') == 'repayment'
        ]
        self.assertEqual(len(repayments), 1)
        self.assertIn(
            NOW.strftime(constants.STATEMENT_DATE_FORMAT),
            repayments[0].message,
        )


class RuleHookTest(MonitoringRulesTestCase):
    @override_settings(IS_TESTING=False)
    def test_budget_transaction_schedules_rule_after_commit(self) -> None:
        account = self.make_account(self.user)
        category = self.make_category()
        with (
            mock.patch(
                'hasta_la_vista_money.notifications.tasks.'
                'evaluate_rule_for_user.delay',
            ) as delay,
            self.captureOnCommitCallbacks(execute=True),
        ):
            Transaction.objects.create(
                user=self.user,
                account=account,
                category=category,
                type=TransactionType.EXPENSE,
                amount=Decimal('10.00'),
                date=NOW,
            )

        delay.assert_called_once_with(
            self.user.pk,
            Notification.Kind.BUDGET_LIMIT,
        )

    @override_settings(IS_TESTING=False)
    def test_receipt_failure_schedules_rule_after_commit(self) -> None:
        account = self.make_account(self.user)
        log = ReceiptProcessingLog.objects.create(
            user=self.user,
            account=account,
            task_id='task-1',
            status=ReceiptProcessingStatus.PROCESSING,
        )
        service = self.container.receipts.receipt_processing_service()
        with (
            mock.patch(
                'hasta_la_vista_money.notifications.tasks.'
                'evaluate_rule_for_user.delay',
            ) as delay,
            self.captureOnCommitCallbacks(execute=True),
        ):
            changed = service.mark_failed(
                log=log,
                error_code=ReceiptProcessingErrorCode.FNS_UNAVAILABLE,
                error_stage=ReceiptProcessingStage.FNS,
                error_message='ФНС недоступна',
                task_id='task-1',
            )

        self.assertTrue(changed)
        log.refresh_from_db()
        self.assertIsNotNone(log.failed_at)
        delay.assert_called_once_with(
            self.user.pk,
            Notification.Kind.RECEIPT_ERROR,
        )

    @override_settings(IS_TESTING=False)
    def test_budget_broker_failure_isolated_per_recipient(self) -> None:
        member = UserFactory.create()
        self.link_family(self.user, member)
        account = self.make_account(self.user)
        category = self.make_category()
        with (
            mock.patch(
                'hasta_la_vista_money.notifications.tasks.'
                'evaluate_rule_for_user.delay',
                side_effect=ConnectionError('broker down'),
            ) as delay,
            self.captureOnCommitCallbacks(execute=True),
        ):
            Transaction.objects.create(
                user=self.user,
                account=account,
                category=category,
                type=TransactionType.EXPENSE,
                amount=Decimal('10.00'),
                date=NOW,
            )

        self.assertEqual(delay.call_count, 2)

    @override_settings(IS_TESTING=False)
    def test_receipt_broker_failure_does_not_break_failure(self) -> None:
        account = self.make_account(self.user)
        log = ReceiptProcessingLog.objects.create(
            user=self.user,
            account=account,
            task_id='task-1',
            status=ReceiptProcessingStatus.PROCESSING,
        )
        service = self.container.receipts.receipt_processing_service()
        with (
            mock.patch(
                'hasta_la_vista_money.notifications.tasks.'
                'evaluate_rule_for_user.delay',
                side_effect=ConnectionError('broker down'),
            ),
            self.captureOnCommitCallbacks(execute=True),
        ):
            changed = service.mark_failed(
                log=log,
                error_code=ReceiptProcessingErrorCode.FNS_UNAVAILABLE,
                error_stage=ReceiptProcessingStage.FNS,
                error_message='ФНС недоступна',
                task_id='task-1',
            )

        self.assertTrue(changed)

    @override_settings(IS_TESTING=False)
    def test_statement_failure_schedules_rule_after_commit(self) -> None:
        account = self.make_account(self.user)
        upload = BankStatementUpload.objects.create(
            user=self.user,
            account=account,
            pdf_file='statements/statement.pdf',
            status=BankStatementUpload.Status.PROCESSING,
            celery_task_id='run-1',
            expires_at=timezone.now() + timedelta(days=2),
        )
        with (
            mock.patch(
                'hasta_la_vista_money.notifications.tasks.'
                'evaluate_rule_for_user.delay',
            ) as delay,
            self.captureOnCommitCallbacks(execute=True),
            transaction.atomic(),
        ):
            _mark_upload_failed(
                upload.pk,
                'run-1',
                'Ошибка парсинга',
            )

        upload.refresh_from_db()
        self.assertEqual(upload.status, BankStatementUpload.Status.FAILED)
        delay.assert_called_once_with(
            self.user.pk,
            Notification.Kind.STATEMENT_ISSUE,
        )


class EvaluationLockTest(TransactionTestCase):
    def test_same_user_and_kind_evaluate_serially(self) -> None:
        user = UserFactory.create()
        NotificationPreference.objects.create(user=user)
        container = ApplicationContainer()
        entered_first = threading.Event()
        entered_second = threading.Event()
        release_first = threading.Event()
        guard = threading.Lock()
        active = 0
        max_active = 0

        class BlockingRule:
            kind: str = Notification.Kind.LOW_BALANCE
            preference_flag: str = 'notify_low_balance'
            aggregates_owners: bool = False
            family_enabled: bool = False

            def evaluate(
                self,
                owners: Any,
                preference: Any,
                today: date,
                *,
                now: datetime | None = None,
                is_family: bool = False,
            ) -> list[Any]:
                nonlocal active, max_active
                del owners, preference, today, now, is_family
                with guard:
                    active += 1
                    max_active = max(max_active, active)
                if not entered_first.is_set():
                    entered_first.set()
                    release_first.wait(timeout=5)
                else:
                    entered_second.set()
                with guard:
                    active -= 1
                return []

        service = NotificationEvaluationService(
            container.notifications.notification_service(),
            [BlockingRule()],
        )
        errors: list[BaseException] = []

        def run() -> None:
            close_old_connections()
            try:
                service.evaluate_user(
                    user,
                    now=NOW,
                    kinds={Notification.Kind.LOW_BALANCE},
                )
            except BaseException as error:
                errors.append(error)
            finally:
                connection.close()

        first = threading.Thread(target=run)
        second: threading.Thread | None = None
        first.start()
        try:
            self.assertTrue(entered_first.wait(5))
            second = threading.Thread(target=run)
            second.start()
            self.assertFalse(entered_second.wait(0.3))
        finally:
            release_first.set()
            first.join(5)
            if second is not None:
                second.join(5)

        self.assertTrue(entered_second.is_set())
        self.assertEqual(max_active, 1)
        self.assertEqual(errors, [])

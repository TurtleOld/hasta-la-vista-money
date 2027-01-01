"""Statistics plan/fact helpers follow the category tree and unified Budget."""

from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership
from hasta_la_vista_money.users.services.monthly_statistics_service import (
    StatisticsFilters,
    _budgets_data,
    _plan_fact_engagement,
    _plan_fact_summary,
    _plan_fact_top_deviations,
    _suggested_plan_categories,
)
from hasta_la_vista_money.users.services.summary_statistics_service import (
    get_user_detailed_statistics,
)

User = get_user_model()

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User as UserType
else:
    UserType = get_user_model()


class StatisticsBudgetTreeTestCase(TestCase):
    user: ClassVar[UserType]
    account: ClassVar[Account]
    root: ClassVar[Category]
    child: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='stats-tree-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )
        cls.root = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        cls.child = Category.objects.create(
            user=cls.user,
            name='Cafe',
            type=TransactionType.EXPENSE,
            parent_category=cls.root,
        )

    def setUp(self) -> None:
        self.month_start = date(2026, 2, 1)
        self.month_end = date(2026, 2, 28)

    def _transaction(
        self,
        category: Category,
        amount: str,
        *,
        type_value: str = TransactionType.EXPENSE,
        month_start: date | None = None,
        day: int = 10,
    ) -> Transaction:
        moment_date = month_start or self.month_start
        return Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type=type_value,
            amount=Decimal(amount),
            date=datetime.combine(
                moment_date.replace(day=day),
                time(12, 0),
                tzinfo=UTC,
            ),
        )

    def test_budgets_data_root_budget_includes_child_spending(self) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month_start,
            amount_limit=Decimal('1000.00'),
        )
        self._transaction(self.root, '100.00')
        self._transaction(self.child, '300.00')

        rows = _budgets_data(
            [self.user],
            self.month_start,
            self.month_end,
            currency='RUB',
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['actual_expenses'], 400.0)
        self.assertEqual(rows[0]['amount_limit'], 1000.0)
        self.assertEqual(rows[0]['usage_percent'], 40.0)

    def test_budgets_data_child_budget_uses_child_spending(self) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=self.month_start,
            amount_limit=Decimal('500.00'),
        )
        self._transaction(self.root, '100.00')
        self._transaction(self.child, '300.00')

        rows = _budgets_data(
            [self.user],
            self.month_start,
            self.month_end,
            currency='RUB',
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['category_name'], 'Cafe')
        self.assertEqual(rows[0]['actual_expenses'], 300.0)

    def test_plan_fact_summary_avoids_parent_and_child_double_count(
        self,
    ) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month_start,
            amount_limit=Decimal('1000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=self.month_start,
            amount_limit=Decimal('300.00'),
        )
        self._transaction(self.child, '250.00')

        summary = _plan_fact_summary(
            [self.user],
            self.month_start,
            self.month_end,
            currency='RUB',
        )

        self.assertEqual(summary['expense']['plan'], 300.0)
        self.assertEqual(summary['expense']['fact'], 250.0)
        self.assertEqual(summary['expense']['diff'], -50.0)

    def test_top_deviations_root_budget_includes_child_fact(self) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month_start,
            amount_limit=Decimal('1000.00'),
        )
        self._transaction(self.root, '100.00')
        self._transaction(self.child, '500.00')

        deviations = _plan_fact_top_deviations(
            [self.user],
            self.month_start,
            self.month_end,
            currency='RUB',
        )

        self.assertEqual(len(deviations), 1)
        self.assertEqual(deviations[0]['category_id'], self.root.pk)
        self.assertEqual(deviations[0]['fact'], 600.0)
        self.assertEqual(deviations[0]['plan'], 1000.0)
        self.assertEqual(deviations[0]['diff'], -400.0)

    def test_top_deviations_child_budget_includes_child_fact(self) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=self.month_start,
            amount_limit=Decimal('500.00'),
        )
        self._transaction(self.root, '100.00')
        self._transaction(self.child, '700.00')

        deviations = _plan_fact_top_deviations(
            [self.user],
            self.month_start,
            self.month_end,
            currency='RUB',
        )

        self.assertEqual(len(deviations), 1)
        self.assertEqual(deviations[0]['category_id'], self.child.pk)
        self.assertEqual(deviations[0]['fact'], 700.0)
        self.assertEqual(deviations[0]['diff'], 200.0)

    def test_plan_fact_engagement_root_budget_counts_child_spending(
        self,
    ) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month_start,
            amount_limit=Decimal('1000.00'),
        )
        self._transaction(self.child, '1200.00')

        engagement = _plan_fact_engagement(
            [self.user],
            self.month_start,
            self.month_end,
            currency='RUB',
        )

        self.assertEqual(engagement['categories_with_plan'], 1)
        self.assertEqual(engagement['categories_within_plan'], 0)
        self.assertEqual(engagement['diff'], 200.0)

    def test_suggested_plan_skips_subcategories_covered_by_parent_budget(
        self,
    ) -> None:
        today = timezone.localdate()
        recent_month = today.replace(day=1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=recent_month,
            amount_limit=Decimal('1000.00'),
        )
        self._transaction(
            self.child,
            '900.00',
            month_start=recent_month,
            day=1,
        )

        suggestions = _suggested_plan_categories(
            [self.user],
            today,
            recent_month,
            today,
            limit=5,
            currency='RUB',
        )

        self.assertNotIn(
            self.child.pk,
            {item['category_id'] for item in suggestions},
        )

    def test_suggested_plan_skips_zeroed_parent_budget_row(self) -> None:
        today = timezone.localdate()
        recent_month = today.replace(day=1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=recent_month,
            amount_limit=Decimal('0.00'),
        )
        self._transaction(
            self.root,
            '300.00',
            month_start=recent_month,
            day=1,
        )

        suggestions = _suggested_plan_categories(
            [self.user],
            today,
            recent_month,
            today,
            limit=5,
            currency='RUB',
        )

        self.assertIn(
            self.root.pk,
            {item['category_id'] for item in suggestions},
        )

    def test_plan_fact_matches_effective_budget_to_its_own_month(self) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=date(2026, 1, 1),
            amount_limit=Decimal('1000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=date(2026, 2, 1),
            amount_limit=Decimal('500.00'),
        )
        self._transaction(
            self.child,
            '300.00',
            month_start=date(2026, 1, 1),
        )
        self._transaction(
            self.child,
            '400.00',
            month_start=date(2026, 2, 1),
        )
        self._transaction(
            self.root,
            '100.00',
            month_start=date(2026, 2, 1),
        )

        deviations = _plan_fact_top_deviations(
            [self.user],
            date(2026, 1, 1),
            date(2026, 2, 28),
            currency='RUB',
        )
        by_category = {item['category_id']: item for item in deviations}
        self.assertEqual(by_category[self.root.pk]['fact'], 300.0)
        self.assertEqual(by_category[self.root.pk]['plan'], 1000.0)
        self.assertEqual(by_category[self.root.pk]['diff'], -700.0)
        self.assertEqual(by_category[self.child.pk]['fact'], 400.0)
        self.assertEqual(by_category[self.child.pk]['plan'], 500.0)
        self.assertEqual(by_category[self.child.pk]['diff'], -100.0)

        engagement = _plan_fact_engagement(
            [self.user],
            date(2026, 1, 1),
            date(2026, 2, 28),
            currency='RUB',
        )
        self.assertEqual(engagement['categories_with_plan'], 2)
        self.assertEqual(engagement['categories_within_plan'], 2)
        self.assertEqual(engagement['diff'], -800.0)

    def test_suggested_plan_handles_category_cycles(self) -> None:
        today = timezone.localdate()
        recent_month = today.replace(day=1)
        cycle_a = Category.objects.create(
            user=self.user,
            name='Cycle A',
            type=TransactionType.EXPENSE,
        )
        cycle_b = Category.objects.create(
            user=self.user,
            name='Cycle B',
            type=TransactionType.EXPENSE,
        )
        Category.objects.filter(pk=cycle_a.pk).update(parent_category=cycle_b)
        Category.objects.filter(pk=cycle_b.pk).update(parent_category=cycle_a)
        Budget.objects.create(
            user=self.user,
            category=cycle_a,
            period=recent_month,
            amount_limit=Decimal('100.00'),
        )
        uncovered = Category.objects.create(
            user=self.user,
            name='Uncovered',
            type=TransactionType.EXPENSE,
        )
        self._transaction(
            cycle_b,
            '150.00',
            month_start=recent_month,
            day=1,
        )
        self._transaction(
            uncovered,
            '600.00',
            month_start=recent_month,
            day=1,
        )

        suggestions = _suggested_plan_categories(
            [self.user],
            today,
            recent_month,
            today,
            limit=5,
            currency='RUB',
        )

        self.assertEqual(
            {item['category_id'] for item in suggestions},
            {uncovered.pk},
        )


class StatisticsGroupCeilingViewTestCase(TestCase):
    user: ClassVar[UserType]
    member: ClassVar[UserType]
    group: ClassVar[Group]
    month: ClassVar[Any]
    personal_budget: ClassVar[Budget]
    group_budget: ClassVar[Budget]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='stats-group-owner',
            password='pass',  # nosec B106: test-only password
        )
        cls.member = User.objects.create_user(
            username='stats-group-member',
            password='pass',  # nosec B106: test-only password
        )
        cls.group = Group.objects.create(name='Stats family')
        FamilyGroupMembership.objects.create(
            group=cls.group,
            user=cls.user,
        )
        FamilyGroupMembership.objects.create(
            group=cls.group,
            user=cls.member,
        )
        for user in (cls.user, cls.member):
            Account.objects.create(
                user=user,
                name_account=f'{user.username} RUB',
                currency='RUB',
            )
        cls.month = timezone.localdate().replace(day=1)
        cls.personal_budget = Budget.objects.create(
            user=cls.user,
            period=cls.month,
            currency='RUB',
            amount_limit=Decimal('10000.00'),
        )
        cls.group_budget = Budget.objects.create(
            group=cls.group,
            period=cls.month,
            currency='RUB',
            amount_limit=Decimal('50000.00'),
        )

    def setUp(self) -> None:
        cache.clear()
        self.client.force_login(self.user)

    def _overall_limits(self, member: str) -> list[float]:
        response = self.client.get(
            reverse('users:statistics'),
            {
                'period': 'month',
                'member': member,
                'currency': 'RUB',
                'tab': 'budgets',
            },
        )
        self.assertEqual(response.status_code, 200)
        return [
            row['amount_limit']
            for row in response.context['budgets_data']
            if row['category_name'] == 'Общий лимит'
        ]

    def test_selected_group_uses_only_group_ceiling(self) -> None:
        limits = self._overall_limits(f'group:{self.group.pk}')
        self.assertEqual(limits, [50000.0])

    def test_personal_mode_keeps_personal_ceiling(self) -> None:
        limits = self._overall_limits('my')
        self.assertEqual(limits, [10000.0])

    def test_family_mode_without_group_hides_personal_ceiling(self) -> None:
        limits = self._overall_limits('family')
        self.assertEqual(limits, [])

    def test_group_scope_family_with_single_member_hides_ceiling(
        self,
    ) -> None:
        solo = User.objects.create_user(
            username='stats-family-solo',
            password='pass',  # nosec B106: test-only password
        )
        Account.objects.create(
            user=solo,
            name_account='solo RUB',
            currency='RUB',
        )
        Budget.objects.create(
            user=solo,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('7000.00'),
        )
        self.client.force_login(solo)

        response = self.client.get(
            reverse('users:statistics'),
            {
                'period': 'month',
                'group_id': 'family',
                'currency': 'RUB',
                'tab': 'budgets',
            },
        )

        self.assertEqual(response.status_code, 200)
        limits = [
            row['amount_limit']
            for row in response.context['budgets_data']
            if row['category_name'] == 'Общий лимит'
        ]
        self.assertEqual(limits, [])

    def test_family_mode_with_group_uses_only_group_ceiling(self) -> None:
        stats = get_user_detailed_statistics(
            self.user,
            container=ApplicationContainer(),
            stats_filter=StatisticsFilters(
                period='month',
                member='family',
                group_id=str(self.group.pk),
                currency='RUB',
            ),
        )
        limits = [
            row['amount_limit']
            for row in stats['budgets_data']
            if row['category_name'] == 'Общий лимит'
        ]
        self.assertEqual(limits, [50000.0])

    def test_multiple_users_without_group_hide_personal_ceiling(self) -> None:
        rows = _budgets_data(
            [self.user, self.member],
            self.month,
            self.month,
            currency='RUB',
        )
        self.assertEqual(
            [row for row in rows if row['category_name'] == 'Общий лимит'],
            [],
        )

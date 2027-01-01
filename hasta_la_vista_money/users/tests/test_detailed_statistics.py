import pickle
import re
from calendar import monthrange
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar
from unittest import mock

from dateutil.relativedelta import relativedelta
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.paginator import Page
from django.db import connection
from django.db.models import Model, QuerySet
from django.http import QueryDict
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.constants import (
    RECEIPT_OPERATION_PURCHASE,
    RECEIPT_OPERATION_RETURN,
    RECEIPT_OPERATION_SALE_WIN,
)
from hasta_la_vista_money.core.timezones import local_date
from hasta_la_vista_money.deposits.commands import FundDepositCommand
from hasta_la_vista_money.deposits.models import DepositTerm
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.receipts.models import Receipt, Seller
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.services.cache import (
    get_user_detailed_statistics_cache_key,
)
from hasta_la_vista_money.users.services.detailed_statistics import (
    CardMonthDict,
    PaymentItemDict,
    PlanFactEngagementDict,
    StatisticsFilters,
    UserDetailedStatisticsDict,
    _apply_payments_to_months,
    get_user_detailed_statistics,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User as UserType
else:
    UserType = get_user_model()

User = get_user_model()


class GetUserDetailedStatisticsServiceTest(TestCase):
    """Tests for get_user_detailed_statistics service function."""

    fixtures = [
        'users.yaml',
        'finance_account.yaml',
        'receipt_product.yaml',
        'receipt_seller.yaml',
        'receipt_receipt.yaml',
        'categories.yaml',
        'transactions.yaml',
    ]

    def setUp(self) -> None:
        cache.clear()
        user = User.objects.first()
        if user is None:
            msg: str = 'No user found in fixtures'
            raise ValueError(msg)
        self.assertIsInstance(user, User)
        self.user: UserType = user

    def tearDown(self) -> None:
        cache.clear()
        super().tearDown()

    def test_deposit_principal_transfers_keep_income_and_expenses(
        self,
    ) -> None:
        """Moving money between own accounts is not income or expense."""

        container = ApplicationContainer()
        stats_filter = StatisticsFilters()
        cache.clear()
        before = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=stats_filter,
        )
        bank, _ = Bank.objects.get_or_create(
            code='SBERBANK',
            defaults={'name': 'Сбербанк', 'is_system': True},
        )
        source = Account.objects.create(
            user=self.user,
            name_account='Savings',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        container.deposits.deposit_service().create_funded_term_deposit(
            FundDepositCommand(
                user=self.user,
                name='Вклад',
                bank=bank,
                currency='RUB',
                amount=Decimal('400.00'),
                source_account_id=source.pk,
                opened_on=date(2026, 1, 1),
                matures_on=date(2026, 12, 31),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        cache.clear()
        after = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=stats_filter,
        )

        self.assertEqual(
            [
                (month.get('income'), month.get('expenses'))
                for month in after['months_data']
            ],
            [
                (month.get('income'), month.get('expenses'))
                for month in before['months_data']
            ],
        )
        self.assertEqual(
            after['chart_combined']['income_data'],
            before['chart_combined']['income_data'],
        )
        self.assertEqual(
            after['chart_combined']['expense_data'],
            before['chart_combined']['expense_data'],
        )

    def test_get_user_detailed_statistics(self) -> None:
        container = ApplicationContainer()
        stats_filter = StatisticsFilters()
        stats: UserDetailedStatisticsDict = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=stats_filter,
        )
        self.assertIn('months_data', stats)
        self.assertIn('top_expense_categories', stats)
        self.assertIn('top_income_categories', stats)
        self.assertIn('income_expense', stats)
        self.assertIn('transfer_money_log', stats)
        self.assertIn('accounts', stats)
        self.assertIn('balances_by_currency', stats)
        self.assertIn('delta_by_currency', stats)
        self.assertIn('chart_combined', stats)
        self.assertIn('user', stats)
        self.assertIn('credit_cards_data', stats)
        self.assertIn('statistics_filter', stats)
        self.assertIn('statistics_members', stats)

    def test_chart_combined_keeps_shape_for_split_dynamics_charts(
        self,
    ) -> None:
        """chart_combined keeps its existing fields for the split charts.

        The dynamics tab renders a bar chart (income/expense) and a
        separate area chart (balance forecast band) from the same
        aggregate — this test pins the field shapes so the frontend
        split does not require any change to this service function.
        """
        container = ApplicationContainer()
        stats_filter = StatisticsFilters()
        stats: UserDetailedStatisticsDict = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=stats_filter,
        )
        chart_combined = stats['chart_combined']
        for key in (
            'labels',
            'income_data',
            'expense_data',
            'forecast_balance',
            'forecast_lower',
            'forecast_upper',
        ):
            if key not in chart_combined:
                self.fail(f'chart_combined is missing key {key!r}')
            self.assertIsInstance(chart_combined[key], list)

    def test_get_user_detailed_statistics_uses_cached_value(self) -> None:
        container = ApplicationContainer()
        stats_filter = StatisticsFilters()

        first = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=stats_filter,
        )
        cache_key = get_user_detailed_statistics_cache_key(
            self.user.pk,
            stats_filter.cache_suffix,
            local_day=local_date(self.user),
        )
        cached = cache.get(cache_key)
        if cached is None:
            self.fail('Aggregates were not cached')
        cached['months_data'] = []
        cache.set(cache_key, cached, 600)

        second = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=stats_filter,
        )

        self.assertEqual(second['months_data'], [])
        self.assertTrue(first['months_data'])

    def test_cache_suffix_ignores_table_page_sort_and_search(self) -> None:
        base = StatisticsFilters(period='12')
        tables = StatisticsFilters(
            period='12',
            operations_page=3,
            transfers_page=2,
            receipts_page=2,
            operations_sort='amount',
            transfers_sort='-amount',
            receipts_sort='total_sum',
            operations_search='salary',
            transfers_search='sber',
            receipts_search='market',
        )
        other_period = StatisticsFilters(period='3')

        self.assertEqual(base.cache_suffix, tables.cache_suffix)
        self.assertNotEqual(base.cache_suffix, other_period.cache_suffix)
        self.assertNotEqual(base.query_string, tables.query_string)

    def test_cached_value_has_no_querysets_or_pages(self) -> None:
        stats_filter = StatisticsFilters(receipts_page=2)
        get_user_detailed_statistics(
            self.user,
            container=ApplicationContainer(),
            stats_filter=stats_filter,
        )
        cached = cache.get(
            get_user_detailed_statistics_cache_key(
                self.user.pk,
                stats_filter.cache_suffix,
                local_day=local_date(self.user),
            ),
        )
        if cached is None:
            self.fail('Aggregates were not cached')

        pickle.dumps(cached)
        for key in (
            'receipt_page',
            'income_expense_page',
            'transfer_money_log',
            'transfer_money_log_page',
            'accounts',
            'statistics_account_choices',
            'statistics_members',
            'statistics_filter',
            'user',
            'payment_calendar',
        ):
            self.assertNotIn(key, cached)
        self.assertEqual(self._forbidden_types(cached), [])

    def test_table_page_change_does_not_recompute_aggregates(self) -> None:
        container = ApplicationContainer()
        get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=StatisticsFilters(period='12'),
        )

        with (
            mock.patch(
                'hasta_la_vista_money.users.services.'
                'summary_statistics_service._build_statistics_aggregates',
            ) as build_aggregates,
            CaptureQueriesContext(connection) as page_queries,
        ):
            stats = get_user_detailed_statistics(
                self.user,
                container=container,
                stats_filter=StatisticsFilters(
                    period='12',
                    receipts_page=2,
                ),
            )

        build_aggregates.assert_not_called()
        self.assertIn('receipt_page', stats)
        unexpected = [
            query['sql']
            for query in page_queries.captured_queries
            if not self._is_table_or_calendar_query(query['sql'])
        ]
        self.assertEqual(unexpected, [])

    @staticmethod
    def _is_table_or_calendar_query(sql: str) -> bool:
        """Строки таблиц страницы и календарь платежей собираются всегда.

        Агрегаты с прогревом кеша не пересчитываются, а календарь платежей
        (кредиты, кредитные карты и регулярные операции) и варианты групп
        собираются на каждом запросе, поэтому их чтения допустимы.
        """
        normalized = sql.replace('_', '').lower()
        return any(
            table in normalized
            for table in (
                'receiptsreceipt',
                'transfermoneylog',
                'loanpaymentschedule',
                'loanloan',
                'recurringrecurringoperation',
                'recurringplannedoperation',
                'usersfamilygroupmembership',
            )
        )

    def _forbidden_types(self, value: object, path: str = '') -> list[str]:
        if isinstance(value, dict):
            found: list[str] = []
            for key, item in value.items():
                found += self._forbidden_types(item, f'{path}.{key}')
            return found
        if isinstance(value, list | tuple | set):
            found = []
            for index, item in enumerate(value):
                found += self._forbidden_types(item, f'{path}[{index}]')
            return found
        if isinstance(
            value,
            QuerySet | Page | Model | StatisticsFilters,
        ):
            return [f'{path}: {type(value).__name__}']
        return []

    def test_statistics_filters_include_server_side_search_fields(self) -> None:
        query = QueryDict(
            'operations_search=salary&transfers_search=sber'
            '&receipts_search=pyaterochka',
        )
        stats_filter = StatisticsFilters.from_query(query)

        self.assertEqual(stats_filter.operations_search, 'salary')
        self.assertEqual(stats_filter.transfers_search, 'sber')
        self.assertEqual(stats_filter.receipts_search, 'pyaterochka')
        self.assertIn('operations_search=salary', stats_filter.query_string)
        self.assertIn('transfers_search=sber', stats_filter.query_string)
        self.assertIn('receipts_search=pyaterochka', stats_filter.query_string)

    def test_receipts_search_filters_receipt_page(self) -> None:
        container = ApplicationContainer()
        base_filter = StatisticsFilters(
            period='range',
            date_from=date(2000, 1, 1),
            date_to=timezone.localdate(),
        )
        base_stats = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=base_filter,
        )
        base_receipts = list(base_stats['receipt_page'].paginator.object_list)
        self.assertTrue(base_receipts)

        first_receipt = base_receipts[0]
        search_value = first_receipt.account.name_account
        filtered_stats = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=StatisticsFilters(
                period='range',
                date_from=date(2000, 1, 1),
                date_to=timezone.localdate(),
                receipts_search=search_value,
            ),
        )

        filtered_receipts = list(
            filtered_stats['receipt_page'].paginator.object_list,
        )
        self.assertTrue(filtered_receipts)
        for receipt in filtered_receipts:
            self.assertIn(
                search_value.lower(),
                receipt.account.name_account.lower(),
            )

    def test_operations_search_filters_income_expense(self) -> None:
        container = ApplicationContainer()
        base_filter = StatisticsFilters(
            period='range',
            date_from=date(2000, 1, 1),
            date_to=timezone.localdate(),
        )
        base_stats = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=base_filter,
        )
        base_operations = base_stats['income_expense']
        self.assertTrue(base_operations)

        first_operation = base_operations[0]
        search_value = str(first_operation['category__name'])
        filtered_stats = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=StatisticsFilters(
                period='range',
                date_from=date(2000, 1, 1),
                date_to=timezone.localdate(),
                operations_search=search_value,
            ),
        )

        filtered_operations = filtered_stats['income_expense']
        self.assertTrue(filtered_operations)
        for operation in filtered_operations:
            self.assertIn(
                search_value.lower(),
                str(operation['category__name']).lower(),
            )

    def test_plan_fact_summary_and_top_deviations(self) -> None:
        """Plan/Fact summary totals and top-5 deviations match fixtures."""
        account = Account.objects.first()
        if account is None:
            msg = 'No account found in fixtures'
            raise ValueError(msg)

        expense_category = Category.objects.create(
            user=self.user,
            name='Plan/Fact expense category',
            type=TransactionType.EXPENSE,
        )
        income_category = Category.objects.create(
            user=self.user,
            name='Plan/Fact income category',
            type=TransactionType.INCOME,
        )

        Budget.objects.create(
            user=self.user,
            category=expense_category,
            period=date(2026, 1, 1),
            amount_limit=Decimal('1000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=income_category,
            period=date(2026, 1, 1),
            amount_limit=Decimal('500.00'),
        )
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=expense_category,
            type=TransactionType.EXPENSE,
            amount=Decimal('700.00'),
            date=datetime(2026, 1, 10, 12, 0, tzinfo=UTC),
        )
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=income_category,
            type=TransactionType.INCOME,
            amount=Decimal('800.00'),
            date=datetime(2026, 1, 15, 12, 0, tzinfo=UTC),
        )

        container = ApplicationContainer()
        stats_filter = StatisticsFilters(
            currency='RUB',
            period='range',
            date_from=date(2026, 1, 1),
            date_to=date(2026, 1, 31),
        )
        stats = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=stats_filter,
        )

        self.assertIn('plan_fact_summary', stats)
        self.assertIn('plan_fact_top_deviations', stats)

        summary = stats['plan_fact_summary']
        self.assertEqual(summary['expense']['fact'], 700.0)
        self.assertEqual(summary['expense']['plan'], 1000.0)
        self.assertEqual(summary['expense']['diff'], -300.0)
        self.assertEqual(summary['income']['fact'], 800.0)
        self.assertEqual(summary['income']['plan'], 500.0)
        self.assertEqual(summary['income']['diff'], 300.0)

        deviations = stats['plan_fact_top_deviations']
        self.assertEqual(len(deviations), 2)
        category_names = {item['category_name'] for item in deviations}
        self.assertEqual(
            category_names,
            {expense_category.name, income_category.name},
        )
        for item in deviations:
            if item['category_id'] == expense_category.pk:
                self.assertEqual(item['fact'], 700.0)
                self.assertEqual(item['plan'], 1000.0)
                self.assertEqual(item['diff'], -300.0)
                self.assertEqual(item['abs_diff'], 300.0)
            else:
                self.assertEqual(item['category_id'], income_category.pk)
                self.assertEqual(item['fact'], 800.0)
                self.assertEqual(item['plan'], 500.0)
                self.assertEqual(item['diff'], 300.0)
                self.assertEqual(item['abs_diff'], 300.0)

    def _plan_fact_engagement_for_period(
        self,
        account: Account,
        *,
        category_amounts: list[tuple[Decimal, Decimal]],
        period_start: date,
        period_end: date,
    ) -> PlanFactEngagementDict:
        """Create expense categories with the given (plan, fact) pairs."""
        for index, (plan_amount, fact_amount) in enumerate(category_amounts):
            category = Category.objects.create(
                user=self.user,
                name=f'Engagement category {index}',
                type=TransactionType.EXPENSE,
            )
            Budget.objects.create(
                user=self.user,
                category=category,
                period=period_start,
                amount_limit=plan_amount,
            )
            if fact_amount:
                Transaction.objects.create(
                    user=self.user,
                    account=account,
                    category=category,
                    type=TransactionType.EXPENSE,
                    amount=fact_amount,
                    date=datetime.combine(
                        period_start,
                        time(12, 0),
                        tzinfo=UTC,
                    ),
                )

        container = ApplicationContainer()
        stats_filter = StatisticsFilters(
            currency='RUB',
            period='range',
            date_from=period_start,
            date_to=period_end,
        )
        stats = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=stats_filter,
        )
        return stats['plan_fact_engagement']

    def test_plan_fact_engagement_savings(self) -> None:
        """Fact under plan in every category shows up as savings."""
        account = Account.objects.first()
        if account is None:
            msg = 'No account found in fixtures'
            raise ValueError(msg)

        engagement = self._plan_fact_engagement_for_period(
            account,
            category_amounts=[
                (Decimal('1000.00'), Decimal('500.00')),
                (Decimal('1000.00'), Decimal('800.00')),
            ],
            period_start=date(2026, 2, 1),
            period_end=date(2026, 2, 28),
        )

        self.assertEqual(engagement['categories_with_plan'], 2)
        self.assertEqual(engagement['categories_within_plan'], 2)
        self.assertEqual(engagement['diff'], -700.0)
        self.assertEqual(engagement['abs_diff'], 700.0)

    def test_plan_fact_engagement_overspend(self) -> None:
        """Fact over plan in every category shows up as overspend."""
        account = Account.objects.first()
        if account is None:
            msg = 'No account found in fixtures'
            raise ValueError(msg)

        engagement = self._plan_fact_engagement_for_period(
            account,
            category_amounts=[
                (Decimal('500.00'), Decimal('800.00')),
                (Decimal('500.00'), Decimal('900.00')),
            ],
            period_start=date(2026, 3, 1),
            period_end=date(2026, 3, 31),
        )

        self.assertEqual(engagement['categories_with_plan'], 2)
        self.assertEqual(engagement['categories_within_plan'], 0)
        self.assertEqual(engagement['diff'], 700.0)
        self.assertEqual(engagement['abs_diff'], 700.0)

    def test_plan_fact_engagement_exact_plan(self) -> None:
        """Fact exactly matching plan is reported as 'точно по плану'."""
        account = Account.objects.first()
        if account is None:
            msg = 'No account found in fixtures'
            raise ValueError(msg)

        engagement = self._plan_fact_engagement_for_period(
            account,
            category_amounts=[(Decimal('1000.00'), Decimal('1000.00'))],
            period_start=date(2026, 4, 1),
            period_end=date(2026, 4, 30),
        )

        self.assertEqual(engagement['categories_with_plan'], 1)
        self.assertEqual(engagement['categories_within_plan'], 1)
        self.assertEqual(engagement['diff'], 0.0)
        self.assertEqual(engagement['abs_diff'], 0.0)

    def test_suggested_plan_categories(self) -> None:
        """Suggested plan lists only unplanned categories spent in 3mo."""
        account = Account.objects.first()
        if account is None:
            msg = 'No account found in fixtures'
            raise ValueError(msg)

        today = timezone.now().date()
        recent_month = today.replace(day=1) - relativedelta(months=1)
        stale_month = today.replace(day=1) - relativedelta(months=4)

        unplanned_category = Category.objects.create(
            user=self.user,
            name='Unplanned recent spend',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=unplanned_category,
            type=TransactionType.EXPENSE,
            amount=Decimal('900.00'),
            date=datetime.combine(recent_month, time(12, 0), tzinfo=UTC),
        )

        stale_category = Category.objects.create(
            user=self.user,
            name='Unplanned stale spend',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=stale_category,
            type=TransactionType.EXPENSE,
            amount=Decimal('5000.00'),
            date=datetime.combine(stale_month, time(12, 0), tzinfo=UTC),
        )

        planned_category = Category.objects.create(
            user=self.user,
            name='Already planned spend',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=planned_category,
            type=TransactionType.EXPENSE,
            amount=Decimal('700.00'),
            date=datetime.combine(recent_month, time(12, 0), tzinfo=UTC),
        )
        Budget.objects.create(
            user=self.user,
            category=planned_category,
            period=today,
            amount_limit=Decimal('700.00'),
        )

        container = ApplicationContainer()
        stats_filter = StatisticsFilters(
            currency='RUB',
            period='range',
            date_from=today.replace(day=1) - relativedelta(months=6),
            date_to=today,
        )
        stats = get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=stats_filter,
        )

        suggestions = stats['suggested_plan_categories']
        category_ids = {item['category_id'] for item in suggestions}

        self.assertIn(unplanned_category.pk, category_ids)
        self.assertNotIn(stale_category.pk, category_ids)
        self.assertNotIn(planned_category.pk, category_ids)
        self.assertLessEqual(len(suggestions), 5)

        for item in suggestions:
            if item['category_id'] == unplanned_category.pk:
                self.assertAlmostEqual(item['suggested_amount'], 300.0)

    def test_statistics_template_contains_htmx_server_side_controls(
        self,
    ) -> None:
        self.client.force_login(self.user)
        response = self.client.get('/users/statistics/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="statistics-view"')
        self.assertContains(response, 'id="statistics-content"')
        self.assertContains(response, 'id="statistics-results"')
        self.assertContains(
            response,
            'class="statistics-panel statistics-filter-form"',
        )
        # The form and its results are swapped together, so the account
        # list and the links never lag behind the reading scope.
        self.assertContains(response, 'hx-target="#statistics-view"')
        self.assertContains(response, 'hx-select="#statistics-view"')
        # A swap of the whole view has to redraw the charts inside it.
        self.assertContains(
            response,
            "target.id === 'statistics-view'",
        )
        self.assertContains(response, 'name="operations_search"')
        self.assertContains(response, 'name="transfers_search"')
        self.assertContains(response, 'hx-target="#statistics-results"')
        self.assertContains(response, 'id="incomeExpenseChart"')
        self.assertContains(response, 'id="balanceForecastChart"')

    def test_statistics_template_renders_plan_fact_tab(self) -> None:
        """The renamed Plan/Fact tab renders its sections and budget link."""
        self.client.force_login(self.user)
        response = self.client.get('/users/statistics/')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'План/Факт')
        self.assertNotContains(response, '>Бюджеты<')
        self.assertContains(response, 'data-panel="budgets"')
        self.assertContains(response, 'Топ-5 отклонений факт/план')
        self.assertContains(response, 'Лимиты')
        self.assertContains(response, 'Открыть полную таблицу')
        self.assertContains(response, reverse('budget:list'))


class DetailedStatisticsReceiptsCleanupTest(TestCase):
    """Чековая вкладка убрана, но сами чеки из статистики не выпали."""

    fixtures = [
        'users.yaml',
        'finance_account.yaml',
        'receipt_product.yaml',
        'receipt_seller.yaml',
        'receipt_receipt.yaml',
        'categories.yaml',
        'transactions.yaml',
    ]

    def setUp(self) -> None:
        cache.clear()
        user = User.objects.first()
        if user is None:
            msg = 'No user found in fixtures'
            raise ValueError(msg)
        self.user: UserType = user
        self.client.force_login(self.user)

    def tearDown(self) -> None:
        cache.clear()
        super().tearDown()

    def test_receipts_tab_and_kpi_card_are_gone(self) -> None:
        response = self.client.get(reverse('users:statistics'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Статистика по чекам')
        self.assertNotContains(response, 'data-panel="receipts"')
        self.assertNotContains(response, 'id="receiptCategoryChart"')
        self.assertNotContains(response, 'name="receipts_search"')
        self.assertNotContains(response, 'Чеков')

    def test_unknown_tab_opens_monthly(self) -> None:
        response = self.client.get(
            reverse('users:statistics'),
            {'tab': 'receipts'},
        )

        self.assertContains(response, 'data-initial-tab="monthly"')

    def test_known_tab_is_kept(self) -> None:
        response = self.client.get(
            reverse('users:statistics'),
            {'tab': 'categories'},
        )

        self.assertContains(response, 'data-initial-tab="categories"')

    def test_every_tab_button_has_its_pane(self) -> None:
        response = self.client.get(reverse('users:statistics'))
        html = response.content.decode()

        buttons = set(
            re.findall(r'class="statistics-tab-btn" data-tab="([a-z]+)"', html),
        )
        panels = set(re.findall(r'data-panel="([a-z]+)"', html))
        self.assertEqual(buttons, panels)

    def test_dynamics_charts_stay_on_the_page(self) -> None:
        response = self.client.get(reverse('users:statistics'))

        self.assertContains(response, 'data-panel="monthly"')
        self.assertContains(response, 'id="incomeExpenseChart"')

    def test_old_receipt_drilldown_routes_are_gone(self) -> None:
        for name in (
            'users:statistics_receipts_category_products',
            'users:statistics_receipts_product_purchases',
        ):
            with self.subTest(name=name), self.assertRaises(NoReverseMatch):
                reverse(name)

        for path in (
            '/users/statistics/receipts/category-products/',
            '/users/statistics/receipts/product-purchases/',
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)

    def test_receipts_still_reach_the_remaining_statistics(self) -> None:
        stats = get_user_detailed_statistics(
            self.user,
            container=ApplicationContainer(),
            stats_filter=StatisticsFilters(
                period='range',
                date_from=date(2000, 1, 1),
                date_to=timezone.localdate(),
            ),
        )

        self.assertTrue(stats['receipt_page'].paginator.object_list)
        self.assertTrue(stats['months_data'])
        self.assertTrue(stats['chart_combined']['labels'])
        for removed_key in (
            'receipt_info_by_month',
            'receipt_category_shares',
            'receipt_category_chart',
            'top_receipt_products',
            'top_receipt_sellers',
            'top_receipt_frequent_products',
            'average_receipts_by_month',
        ):
            with self.subTest(key=removed_key):
                self.assertNotIn(removed_key, stats)


class ReceiptsInStatisticsTotalsTest(TestCase):
    """Чеки без связанной Transaction попадают в расходы и график."""

    user: ClassVar[UserType]
    account: ClassVar[Account]
    seller: ClassVar[Seller]
    expense_category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='receipt-totals',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Карта',
            balance=Decimal('10000.00'),
            currency='RUB',
        )
        cls.seller = Seller.objects.create(
            user=cls.user,
            name_seller='Магазин',
        )
        cls.expense_category = Category.objects.create(
            user=cls.user,
            name='Продукты',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=cls.user,
            account=cls.account,
            category=cls.expense_category,
            amount=Decimal('200.00'),
            date=timezone.now(),
            type=TransactionType.EXPENSE,
        )
        cls._receipt(RECEIPT_OPERATION_PURCHASE, '300.00')
        cls._receipt(RECEIPT_OPERATION_RETURN, '100.00')
        cls._receipt(RECEIPT_OPERATION_SALE_WIN, '500.00')

    def setUp(self) -> None:
        cache.clear()
        self.today = timezone.localdate()

    def tearDown(self) -> None:
        cache.clear()
        super().tearDown()

    @classmethod
    def _receipt(cls, operation_type: int, total: str) -> Receipt:
        return Receipt.objects.create(
            user=cls.user,
            account=cls.account,
            seller=cls.seller,
            receipt_date=timezone.now(),
            operation_type=operation_type,
            total_sum=Decimal(total),
        )

    def test_monthly_totals_and_chart_include_receipts(self) -> None:
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('users:statistics'),
            {'period': 'month'},
        )

        self.assertEqual(response.status_code, 200)
        chart = response.context['chart_combined']
        self.assertEqual(sum(v for v in chart['expense_data'] if v), 400.0)
        self.assertEqual(sum(v for v in chart['income_data'] if v), 500.0)
        months = response.context['months_data']
        self.assertEqual(months[-1]['expenses'], 400.0)
        self.assertEqual(months[-1]['income'], 500.0)
        summary_cards = {
            card['key']: card for card in response.context['summary_cards']
        }
        self.assertEqual(summary_cards['expenses']['value'], 400.0)
        self.assertEqual(summary_cards['income']['value'], 500.0)

    def test_receipts_search_keeps_totals_and_does_not_poison_cache(
        self,
    ) -> None:
        self.client.force_login(self.user)

        searched = self.client.get(
            reverse('users:statistics'),
            {'period': 'month', 'receipts_search': 'ничего не найдено'},
        )
        plain = self.client.get(
            reverse('users:statistics'),
            {'period': 'month'},
        )

        self.assertFalse(searched.context['receipt_page'].paginator.object_list)
        for label, response in (('searched', searched), ('plain', plain)):
            with self.subTest(request=label):
                chart = response.context['chart_combined']
                self.assertEqual(
                    sum(v for v in chart['expense_data'] if v),
                    400.0,
                )
                self.assertEqual(
                    sum(v for v in chart['income_data'] if v),
                    500.0,
                )
                months = response.context['months_data']
                self.assertEqual(months[-1]['expenses'], 400.0)
                self.assertEqual(months[-1]['income'], 500.0)

    def test_closing_balance_does_not_depend_on_the_range_start(self) -> None:
        previous_month_end = self.today.replace(day=1) - timedelta(days=1)
        Receipt.objects.create(
            user=self.user,
            account=self.account,
            seller=self.seller,
            receipt_date=timezone.make_aware(
                datetime.combine(previous_month_end, time(hour=12)),
            ),
            operation_type=RECEIPT_OPERATION_PURCHASE,
            total_sum=Decimal('700.00'),
        )
        self.client.force_login(self.user)

        single_month = self.client.get(
            reverse('users:statistics'),
            {'period': 'month'},
        )
        two_months = self.client.get(
            reverse('users:statistics'),
            {
                'period': 'range',
                'date_from': previous_month_end.replace(day=1).isoformat(),
                'date_to': self.today.isoformat(),
            },
        )

        closing_balance = single_month.context['months_data'][-1]['balance']
        self.assertEqual(closing_balance, -600.0)
        self.assertEqual(
            two_months.context['months_data'][-1]['balance'],
            closing_balance,
        )


class CreditCardPaymentScheduleTest(TestCase):
    """Tests for credit card payment distribution."""

    def test_payments_after_grace_end_close_earliest_debt(self) -> None:
        grace_end = timezone.make_aware(
            datetime.combine(date(2026, 8, 28), time.max),
        )
        months: list[CardMonthDict] = [
            {
                'month': '05.2026',
                'purchase_start': timezone.now(),
                'purchase_end': timezone.now(),
                'grace_end': grace_end,
                'debt_for_month': Decimal('10000.00'),
                'is_overdue': False,
                'days_until_due': 0,
                'payments_made': Decimal(0),
                'remaining_debt': Decimal(0),
                'is_paid': False,
                'cash_debt': Decimal(0),
            },
        ]
        payments: list[PaymentItemDict] = [
            {
                'amount': Decimal('10000.00'),
                'date': grace_end + timedelta(days=1),
            },
        ]

        _apply_payments_to_months(months, payments)

        self.assertEqual(months[0]['payments_made'], Decimal('10000.00'))
        self.assertEqual(months[0]['remaining_debt'], Decimal(0))
        self.assertTrue(months[0]['is_paid'])


class SummaryCardsAndMovingAverageTest(TestCase):
    """Tests for summary-card deltas and the expense moving average.

    Builds four consecutive months of known expense/income totals (no
    shared fixtures) so the previous-month delta and the 3-month moving
    average can be checked against hand-computed values.
    """

    user: ClassVar[UserType]
    account: ClassVar[Account]
    expense_category: ClassVar[Category]
    income_category: ClassVar[Category]
    today: ClassVar[date]
    monthly_expenses: ClassVar[list[Decimal]]
    monthly_income: ClassVar[Decimal]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='dynamicsuser',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Основной счёт',
            balance=Decimal('0.00'),
            currency='RUB',
        )
        cls.expense_category = Category.objects.create(
            user=cls.user,
            name='Расходы',
            type=TransactionType.EXPENSE,
        )
        cls.income_category = Category.objects.create(
            user=cls.user,
            name='Доходы',
            type=TransactionType.INCOME,
        )
        cls.today = timezone.now().date()
        # Known monthly totals, oldest to newest: -3, -2, -1, 0 (current).
        cls.monthly_expenses = [
            Decimal('1000.00'),
            Decimal('2000.00'),
            Decimal('3000.00'),
            Decimal('4000.00'),
        ]
        cls.monthly_income = Decimal('3000.00')
        for months_ago, expense_amount in zip(
            (3, 2, 1, 0),
            cls.monthly_expenses,
            strict=True,
        ):
            month_date = cls._month_date(months_ago)
            Transaction.objects.create(
                user=cls.user,
                account=cls.account,
                category=cls.expense_category,
                amount=expense_amount,
                date=month_date,
                type=TransactionType.EXPENSE,
            )
            Transaction.objects.create(
                user=cls.user,
                account=cls.account,
                category=cls.income_category,
                amount=cls.monthly_income,
                date=month_date,
                type=TransactionType.INCOME,
            )

    def setUp(self) -> None:
        cache.clear()

    def tearDown(self) -> None:
        cache.clear()
        super().tearDown()

    @classmethod
    def _month_date(cls, months_ago: int, day: int = 1) -> datetime:
        base = cls.today.replace(day=1) - relativedelta(months=months_ago)
        safe_day = min(day, monthrange(base.year, base.month)[1])
        return datetime(base.year, base.month, safe_day, 12, 0, tzinfo=UTC)

    def _get_stats(self) -> UserDetailedStatisticsDict:
        container = ApplicationContainer()
        stats_filter = StatisticsFilters(period='4')
        return get_user_detailed_statistics(
            self.user,
            container=container,
            stats_filter=stats_filter,
        )

    def test_summary_cards_delta_vs_previous_month(self) -> None:
        """Cards compare the last month in the period to the one before."""
        stats = self._get_stats()
        cards_by_key = {card['key']: card for card in stats['summary_cards']}

        expenses_card = cards_by_key['expenses']
        self.assertEqual(expenses_card['value'], 4000.0)
        self.assertEqual(expenses_card['delta'], 1000.0)
        if expenses_card['delta_percent'] is None:
            self.fail('expenses delta_percent should not be None')
        self.assertAlmostEqual(
            expenses_card['delta_percent'],
            1000.0 / 3000.0 * 100,
        )
        self.assertFalse(expenses_card['positive_is_good'])

        income_card = cards_by_key['income']
        self.assertEqual(income_card['value'], 3000.0)
        self.assertEqual(income_card['delta'], 0.0)
        self.assertTrue(income_card['positive_is_good'])

        savings_card = cards_by_key['savings']
        self.assertEqual(savings_card['value'], 3000.0 - 4000.0)
        self.assertEqual(savings_card['delta'], -1000.0)
        self.assertIsNone(savings_card['delta_percent'])
        self.assertTrue(savings_card['positive_is_good'])

    def test_expense_moving_average_over_three_months(self) -> None:
        """The moving average needs a full 3-month trailing window."""
        stats = self._get_stats()
        months_data = stats['months_data']
        self.assertEqual(len(months_data), 4)
        self.assertEqual(
            [month.get('expenses') for month in months_data],
            [float(amount) for amount in self.monthly_expenses],
        )

        chart_combined = stats['chart_combined']
        labels = chart_combined['labels']
        moving_average = chart_combined['expense_moving_average']
        by_date = dict(zip(labels, moving_average, strict=False))

        expected_by_months_ago = {
            3: None,
            2: None,
            1: (1000.0 + 2000.0 + 3000.0) / 3,
            0: (2000.0 + 3000.0 + 4000.0) / 3,
        }
        for months_ago, expected_value in expected_by_months_ago.items():
            transaction_date = self._month_date(months_ago).date().isoformat()
            self.assertIn(transaction_date, by_date)
            self.assertEqual(by_date[transaction_date], expected_value)


class StatisticsFilterControlsTest(TestCase):
    """Multi-select filters keep their selection without Ctrl/Command."""

    user: ClassVar[UserType]
    account: ClassVar[Account]
    other_account: ClassVar[Account]
    category: ClassVar[Category]
    other_category: ClassVar[Category]
    category_key: ClassVar[str]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='statistics-filters',
            password='testpass123',  # nosec B106: test-only password
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Основной счёт',
            currency='RUB',
            balance=Decimal('1000.00'),
        )
        cls.other_account = Account.objects.create(
            user=cls.user,
            name_account='Второй счёт',
            currency='RUB',
            balance=Decimal('0.00'),
        )
        cls.category = Category.objects.create(
            user=cls.user,
            name='Продукты',
            type=TransactionType.EXPENSE,
        )
        cls.other_category = Category.objects.create(
            user=cls.user,
            name='Такси',
            type=TransactionType.EXPENSE,
        )
        cls.category_key = f'{TransactionType.EXPENSE}-{cls.category.pk}'

    def setUp(self) -> None:
        cache.clear()
        self.client.force_login(self.user)

    def tearDown(self) -> None:
        cache.clear()
        super().tearDown()

    def _assert_checked(
        self,
        html: str,
        field: str,
        value: str | int,
    ) -> None:
        match = re.search(
            rf'<input[^>]*name="{field}"[^>]*value="{value}"[^>]*>',
            html,
        )
        if match is None:
            self.fail(f'No {field} checkbox with value {value!r}')
        self.assertIn('checked', match.group(0))

    def test_template_uses_checkboxes_instead_of_native_multiselect(
        self,
    ) -> None:
        response = self.client.get(reverse('users:statistics'))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertNotRegex(
            html,
            r'<select[^>]*name="account"[^>]*multiple',
        )
        self.assertNotRegex(
            html,
            r'<select[^>]*name="category"[^>]*multiple',
        )
        self.assertContains(response, 'name="account"')
        self.assertContains(response, 'name="category"')
        self.assertContains(response, 'data-multiselect-search')
        self.assertContains(response, 'data-multiselect-chip')
        self.assertContains(response, 'data-multiselect-clear')
        self.assertNotContains(
            response,
            'Счета и категории можно выбирать с Ctrl/Command.',
        )

    def test_selected_accounts_and_categories_stay_checked(self) -> None:
        response = self.client.get(
            reverse('users:statistics'),
            {
                'account': [str(self.account.pk)],
                'category': [self.category_key],
            },
        )

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self._assert_checked(html, 'account', self.account.pk)
        self._assert_checked(html, 'category', self.category_key)
        self.assertContains(
            response,
            f'data-multiselect-chip data-value="{self.account.pk}"',
        )
        self.assertContains(
            response,
            f'data-multiselect-chip data-value="{self.category_key}"',
        )
        self.assertContains(response, f'account={self.account.pk}')
        self.assertContains(response, f'category={self.category_key}')

    def test_selected_count_ignores_unavailable_options(self) -> None:
        response = self.client.get(
            reverse('users:statistics'),
            {
                'account': [str(self.account.pk), '999999'],
                'category': [self.category_key, 'expense-999999'],
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['statistics_selected_account_count'],
            1,
        )
        self.assertEqual(
            response.context['statistics_selected_category_count'],
            1,
        )
        self.assertContains(
            response,
            '<strong data-multiselect-count>1</strong>',
            count=2,
        )

    def test_only_unavailable_options_show_empty_state(self) -> None:
        response = self.client.get(
            reverse('users:statistics'),
            {
                'account': ['999999'],
                'category': ['expense-999999'],
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['statistics_selected_account_count'],
            0,
        )
        self.assertEqual(
            response.context['statistics_selected_category_count'],
            0,
        )
        self.assertContains(
            response,
            '<strong data-multiselect-count>0</strong>',
            count=2,
        )
        self.assertContains(
            response,
            '<p class="statistics-multiselect-empty" data-multiselect-empty>',
            count=2,
        )
        self.assertContains(
            response,
            'data-multiselect-clear disabled>',
            count=2,
        )

    def test_header_has_no_back_to_profile_link(self) -> None:
        response = self.client.get(reverse('users:statistics'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Назад к профилю')

    def test_export_csv_keeps_selected_filters(self) -> None:
        now = timezone.now()
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.category,
            type=TransactionType.EXPENSE,
            amount=Decimal('100.00'),
            date=now,
        )
        Transaction.objects.create(
            user=self.user,
            account=self.other_account,
            category=self.other_category,
            type=TransactionType.EXPENSE,
            amount=Decimal('200.00'),
            date=now,
        )

        response = self.client.get(
            reverse('users:statistics_export'),
            {
                'account': str(self.account.pk),
                'category': self.category_key,
            },
        )

        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('Продукты', body)
        self.assertNotIn('Такси', body)
        self.assertNotIn('Второй счёт', body)

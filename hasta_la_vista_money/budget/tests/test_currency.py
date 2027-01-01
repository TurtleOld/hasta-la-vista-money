"""Budget limits and plans are expressed in one currency."""

from datetime import date, datetime
from decimal import Decimal
from http import HTTPStatus
from typing import ClassVar

from django.contrib.sessions.backends.db import SessionStore
from django.db import IntegrityError, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from config.containers import ApplicationContainer
from core.test_helpers import setup_container_for_request
from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.budget.views import (
    ExpenseBudgetAPIView,
    IncomeBudgetAPIView,
)
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User

MONTH = date(2026, 2, 1)


class BudgetCurrencyTest(TestCase):
    user: ClassVar[User]
    category: ClassVar[Category]
    rub: ClassVar[Account]
    usd: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='currency_user',
            password='pass',  # nosec B106: test-only password
        )
        cls.category = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        cls.rub = Account.objects.create(
            user=cls.user,
            name_account='RUB',
            currency='RUB',
        )
        cls.usd = Account.objects.create(
            user=cls.user,
            name_account='USD',
            currency='USD',
        )

    def _expense(self, account: Account, amount: str) -> None:
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=self.category,
            type=TransactionType.EXPENSE,
            amount=Decimal(amount),
            date=datetime(2026, 2, 10, tzinfo=timezone.get_current_timezone()),
        )

    def _limit(self, currency: str, amount: str) -> Budget:
        return Budget.objects.create(
            user=self.user,
            period=MONTH,
            category=self.category,
            currency=currency,
            amount_limit=Decimal(amount),
        )

    def test_usd_expense_not_in_rub_limit_fact(self) -> None:
        self._limit('RUB', '1000')
        self._expense(self.rub, '100')
        self._expense(self.usd, '50')
        Budget.objects.create(
            user=self.user,
            category=self.category,
            period=MONTH,
            currency='USD',
            amount_limit=Decimal(70),
        )

        service = ApplicationContainer().budget.budget_service()
        overview = service.aggregate_budget_limit_overview(
            user=self.user,
            months=[MONTH],
            expense_categories=[self.category],
            currency='RUB',
        )
        table = service.aggregate_expense_table(
            user=self.user,
            months=[MONTH],
            expense_categories=[self.category],
            currency='RUB',
        )

        self.assertEqual(overview['category_limits'][0]['fact'], Decimal(100))
        self.assertEqual(overview['category_limits'][0]['limit'], 1000)
        self.assertEqual(table['expense_data'][0]['fact'], [Decimal(100)])
        self.assertEqual(
            table['expense_data'][0]['plan'],
            [Decimal(1000)],
        )

    def test_rub_and_usd_limits_coexist_same_currency_conflicts(self) -> None:
        self._limit('RUB', '1000')
        self._limit('USD', '10')

        with self.assertRaises(IntegrityError), transaction.atomic():
            self._limit('USD', '20')

    def test_budget_page_shows_only_limits_in_analytics_currency(
        self,
    ) -> None:
        current_month = timezone.localdate().replace(day=1)
        for currency, amount in (('RUB', '1111'), ('USD', '2222')):
            Budget.objects.create(
                user=self.user,
                period=current_month,
                category=self.category,
                currency=currency,
                amount_limit=Decimal(amount),
            )
        self.client.force_login(self.user)

        response = self.client.get(reverse('budget:list'), {'currency': 'USD'})

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        # Cache-busting hashes are random hex and may contain a bare
        # four-digit amount, so match the rendered limit value.
        self.assertContains(response, 'value="2 222.00"')
        self.assertNotContains(response, 'value="1 111.00"')

    def test_category_cards_use_global_currency_switcher(self) -> None:
        self._limit('RUB', '1000')
        self.client.force_login(self.user)

        response = self.client.get(reverse('budget:list'), {'currency': 'USD'})

        self.assertNotContains(response, '<select name="currency"')
        self.assertContains(response, 'analytics-currency-switcher')
        self.assertContains(response, 'name="currency" value="USD"')
        self.assertContains(response, 'currency=RUB')

    def test_new_limit_defaults_to_analytics_currency(self) -> None:
        self.client.force_login(self.user)
        self.client.get(reverse('budget:list'), {'currency': 'USD'})

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'category_id': self.category.pk,
                'month': MONTH.isoformat(),
                'amount_limit': 300,
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            Budget.objects.get(category=self.category).currency,
            'USD',
        )

    def test_unknown_currency_rejected(self) -> None:
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('budget:save_limit'),
            {
                'category_id': self.category.pk,
                'month': MONTH.isoformat(),
                'amount_limit': 300,
                'currency': ['USD'],
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, HTTPStatus.BAD_REQUEST)
        self.assertFalse(Budget.objects.exists())
        self.assertEqual(
            response.json()['currency'],
            ['Неизвестная валюта.'],
        )

    def test_save_planning_defaults_to_analytics_currency(self) -> None:
        self.client.force_login(self.user)
        self.client.get(reverse('budget:list'), {'currency': 'USD'})

        response = self.client.post(
            reverse('budget:save_planning'),
            {
                'category_id': self.category.pk,
                'month': MONTH.isoformat(),
                'type': TransactionType.EXPENSE,
                'amount': 100,
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            Budget.objects.get(category=self.category).currency,
            'USD',
        )

    def test_save_does_not_remember_currency(self) -> None:
        self.client.force_login(self.user)

        self.client.post(
            f'{reverse("budget:save_limit")}?currency=USD',
            {
                'category_id': self.category.pk,
                'month': MONTH.isoformat(),
                'amount_limit': 300,
            },
            content_type='application/json',
        )

        self.assertNotIn(
            constants.ANALYTICS_CURRENCY_SESSION_KEY,
            self.client.session,
        )

    def test_budget_json_reports_currency(self) -> None:
        for view in (ExpenseBudgetAPIView, IncomeBudgetAPIView):
            with self.subTest(view=view.__name__):
                request = APIRequestFactory().get('/', {'currency': 'USD'})
                request.session = SessionStore()
                setup_container_for_request(request)
                force_authenticate(request, user=self.user)

                response = view.as_view()(request)

                self.assertEqual(response.data['currency'], 'USD')


class BudgetCurrencyMigrationTest(TransactionTestCase):
    migrate_from = [('budget', '0004_drop_planning_type_check')]
    migrate_to = [('budget', '0005_budget_planning_currency')]

    def tearDown(self) -> None:
        executor = MigrationExecutor(transaction.get_connection())
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_limit_gets_rub(self) -> None:
        executor = MigrationExecutor(transaction.get_connection())
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from).apps
        user = User.objects.create_user(username='migration_user')
        old_apps.get_model('budget', 'Budget').objects.create(
            user_id=user.pk,
            period=MONTH,
            amount_limit=Decimal(500),
        )

        executor = MigrationExecutor(transaction.get_connection())
        executor.migrate(self.migrate_to)
        new_apps = executor.loader.project_state(self.migrate_to).apps

        budget = new_apps.get_model('budget', 'Budget').objects.get()
        self.assertEqual(budget.currency, 'RUB')

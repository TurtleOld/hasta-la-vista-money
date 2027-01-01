from datetime import UTC, date, datetime
from decimal import Decimal

from dateutil.relativedelta import relativedelta
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from config.containers import ApplicationContainer
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.budget.services.budget import BudgetDataError
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User


class BudgetOptimizationServiceTest(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            username='opt_user',
            password='password123',
        )
        self.other_user = User.objects.create_user(
            username='other_opt_user',
            password='password123',
        )
        self.account = Account.objects.create(
            user=self.user,
            name_account='Main',
            balance=Decimal('100000.00'),
            currency='RUB',
        )
        self.month = date(2026, 6, 1)
        self.container = ApplicationContainer()
        self.service = self.container.budget.budget_service()

        self.flex_cat = Category.objects.create(
            user=self.user,
            name='Restaurants',
            type=TransactionType.EXPENSE,
            is_mandatory=False,
        )
        self.mandatory_cat = Category.objects.create(
            user=self.user,
            name='Rent',
            type=TransactionType.EXPENSE,
            is_mandatory=True,
        )
        self.income_cat = Category.objects.create(
            user=self.user,
            name='Salary',
            type=TransactionType.INCOME,
            is_mandatory=False,
        )
        self.other_cat = Category.objects.create(
            user=self.other_user,
            name='Other flexible',
            type=TransactionType.EXPENSE,
            is_mandatory=False,
        )

        Budget.objects.create(
            user=self.user,
            category=self.flex_cat,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('10000.00'),
            alert_threshold=75,
        )
        Budget.objects.create(
            user=self.user,
            category=self.mandatory_cat,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('30000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.income_cat,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('35000.00'),
        )

    def _add_expense(
        self,
        category: Category,
        month: date,
        amount: str,
    ) -> None:
        dt = datetime(month.year, month.month, 10, 12, 0, tzinfo=UTC)
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal(amount),
            date=dt,
        )

    def test_preview_filters_only_flexible_expenses_and_computes_best_month(
        self,
    ) -> None:
        self._add_expense(
            self.flex_cat,
            self.month - relativedelta(months=1),
            '6000.00',
        )
        self._add_expense(
            self.flex_cat,
            self.month - relativedelta(months=2),
            '4500.00',
        )
        self._add_expense(
            self.flex_cat,
            self.month - relativedelta(months=3),
            '9000.00',
        )

        preview = self.service.get_optimization_preview(
            user=self.user,
            month=self.month,
            currency='RUB',
        )

        self.assertTrue(preview['has_candidates'])
        self.assertEqual(len(preview['candidates']), 1)
        candidate = preview['candidates'][0]
        self.assertEqual(candidate['category_id'], self.flex_cat.pk)
        self.assertEqual(candidate['best_month_fact'], Decimal('4500.00'))
        self.assertEqual(candidate['best_month_target'], Decimal(4500))
        self.assertEqual(candidate['step_minus_10'], Decimal(9000))
        self.assertEqual(candidate['step_minus_20'], Decimal(8000))
        self.assertEqual(preview['default_target'], Decimal('5000.00'))

    def test_best_month_requires_at_least_two_nonzero_months(self) -> None:
        self._add_expense(
            self.flex_cat,
            self.month - relativedelta(months=1),
            '3000.00',
        )
        preview = self.service.get_optimization_preview(
            user=self.user,
            month=self.month,
            currency='RUB',
        )
        candidate = preview['candidates'][0]
        self.assertIsNone(candidate['best_month_fact'])
        self.assertIsNone(candidate['best_month_target'])

    def test_apply_optimization_updates_only_changed_and_preserves_threshold(
        self,
    ) -> None:
        result = self.service.apply_optimization(
            user=self.user,
            month=self.month,
            currency='RUB',
            changes={self.flex_cat.pk: Decimal('8000.00')},
        )
        self.assertEqual(result['updated_count'], 1)
        self.assertEqual(result['saved_total'], Decimal('2000.00'))

        budget = Budget.objects.get(
            user=self.user,
            category=self.flex_cat,
            period=self.month,
            currency='RUB',
        )
        self.assertEqual(budget.amount_limit, Decimal('8000.00'))
        self.assertEqual(budget.alert_threshold, 75)

    def test_apply_optimization_rejects_mandatory_income_and_foreign_categories(
        self,
    ) -> None:
        for bad_cat in (self.mandatory_cat, self.income_cat, self.other_cat):
            with self.assertRaises(BudgetDataError):
                self.service.apply_optimization(
                    user=self.user,
                    month=self.month,
                    currency='RUB',
                    changes={bad_cat.pk: Decimal('1000.00')},
                )


class BudgetOptimizeAPITest(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            username='opt_api_user',
            password='password123',
        )
        self.client.force_login(self.user)
        self.month = date(2026, 6, 1)
        self.flex_cat = Category.objects.create(
            user=self.user,
            name='Entertainment',
            type=TransactionType.EXPENSE,
            is_mandatory=False,
        )
        Budget.objects.create(
            user=self.user,
            category=self.flex_cat,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('10000.00'),
        )

    def test_preview_close_returns_empty_200(self) -> None:
        response = self.client.get(
            reverse('budget:optimize_preview'),
            {'close': '1'},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b'')

    def test_preview_json_and_htmx(self) -> None:
        json_response = self.client.get(
            reverse('budget:optimize_preview'),
            {'month': '2026-06-01', 'currency': 'RUB'},
        )
        self.assertEqual(json_response.status_code, 200)
        self.assertTrue(json_response.json()['has_candidates'])

        htmx_response = self.client.get(
            reverse('budget:optimize_preview'),
            {'month': '2026-06-01', 'currency': 'RUB'},
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(htmx_response.status_code, 200)
        self.assertContains(htmx_response, 'budget-optimize-dialog-content')
        self.assertContains(htmx_response, 'Entertainment')

    def test_apply_htmx_updates_budget_and_closes_dialog(self) -> None:
        response = self.client.post(
            reverse('budget:optimize_apply'),
            {
                'month': '2026-06-01',
                'currency': 'RUB',
                f'plan_{self.flex_cat.pk}': '7500',
            },
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'id="budget-optimize-dialog" hx-swap-oob="true"',
        )
        budget = Budget.objects.get(
            user=self.user,
            category=self.flex_cat,
            period=self.month,
            currency='RUB',
        )
        self.assertEqual(budget.amount_limit, Decimal('7500.00'))

    def test_family_apply_preserves_category_owner_and_tz_history(
        self,
    ) -> None:
        group = Group.objects.create(name='opt_family_group')
        partner = User.objects.create_user(
            username='opt_partner',
            password='password123',
            timezone_name='Asia/Tokyo',
        )
        self.user.timezone_name = 'UTC'
        self.user.save(update_fields=['timezone_name'])
        FamilyGroupMembership.objects.create(group=group, user=self.user)
        FamilyGroupMembership.objects.create(group=group, user=partner)

        partner_account = Account.objects.create(
            user=partner,
            name_account='Partner Main',
            balance=Decimal('50000.00'),
            currency='RUB',
        )
        partner_cat = Category.objects.create(
            user=partner,
            name='Partner Coffee',
            type=TransactionType.EXPENSE,
            is_mandatory=False,
        )
        Budget.objects.create(
            user=partner,
            category=partner_cat,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('6000.00'),
        )
        Transaction.objects.create(
            user=partner,
            account=partner_account,
            category=partner_cat,
            type=TransactionType.EXPENSE,
            amount=Decimal('1500.00'),
            date=datetime(2026, 4, 30, 16, 0, tzinfo=UTC),
        )

        response = self.client.post(
            reverse('budget:optimize_apply'),
            {
                'month': '2026-06-01',
                'currency': 'RUB',
                'scope': 'family',
                'group_id': str(group.pk),
                'owner': str(partner.pk),
                f'plan_{partner_cat.pk}': '4500',
            },
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(response.status_code, 200)
        budget = Budget.objects.get(
            user=partner,
            category=partner_cat,
            period=self.month,
            currency='RUB',
        )
        self.assertEqual(budget.amount_limit, Decimal('4500.00'))

        service = ApplicationContainer().budget.budget_service()
        history = service._monthly_expense_history(
            [self.user, partner],
            {partner_cat.pk},
            date(2026, 1, 1),
            self.month,
            'RUB',
        )
        self.assertEqual(
            history[partner_cat.pk][date(2026, 5, 1)],
            Decimal('1500.00'),
        )

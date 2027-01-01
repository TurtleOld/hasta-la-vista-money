"""Dashboard JSON widgets are shown in the analytics currency."""

from decimal import Decimal
from typing import Any, ClassVar

from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User


class DashboardDataCurrencyTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username='dashboard-currency')
        category = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        for currency, amount in (('RUB', '300.00'), ('USD', '7.00')):
            Transaction.objects.create(
                user=cls.user,
                account=Account.objects.create(
                    user=cls.user,
                    name_account=currency,
                    currency=currency,
                ),
                category=category,
                type=TransactionType.EXPENSE,
                amount=Decimal(amount),
                date=timezone.now(),
            )
            Budget.objects.create(
                user=cls.user,
                category=category,
                period=timezone.localdate().replace(day=1),
                amount_limit=Decimal(amount) * 10,
                currency=currency,
            )

    def setUp(self) -> None:
        cache.clear()
        self.client.force_login(self.user)

    def _data(self, currency: str) -> dict[str, Any]:
        response = self.client.get(
            reverse('users:dashboard_data'),
            {'currency': currency},
        )
        self.assertEqual(response.status_code, 200)
        data: dict[str, Any] = response.json()
        return data

    def _widget_totals(self, data: dict[str, Any]) -> dict[str, float]:
        analytics = data['analytics']
        months = analytics['stats']['months_data']
        return {
            'months': sum(month['expenses'] for month in months),
            'planned': sum(month['planned_expenses'] for month in months),
            'top': sum(
                float(item['total'])
                for item in analytics['stats']['top_expense_categories']
            ),
            'heatmap': sum(day[1] for day in analytics['expense_heatmap']),
            'comparison': data['comparison']['current']['expenses'],
        }

    def test_widgets_use_selected_currency_without_cache_leak(self) -> None:
        usd = self._data('USD')
        rub = self._data('RUB')

        self.assertEqual(usd['currency'], 'USD')
        self.assertEqual(
            self._widget_totals(usd),
            dict.fromkeys(('months', 'top', 'heatmap', 'comparison'), 7.0)
            | {'planned': 70.0},
        )
        self.assertEqual(rub['currency'], 'RUB')
        self.assertEqual(
            self._widget_totals(rub),
            dict.fromkeys(('months', 'top', 'heatmap', 'comparison'), 300.0)
            | {'planned': 3000.0},
        )

    def test_drilldown_uses_selected_currency(self) -> None:
        self._data('USD')
        url = reverse('users:dashboard_drilldown')

        top = self.client.get(url, {'currency': 'USD'}).json()['data']
        category = self.client.get(
            url,
            {'category_id': top[0]['category_id'], 'currency': 'USD'},
        ).json()['data']

        self.assertEqual([item['value'] for item in top], [7.0])
        self.assertEqual([item['value'] for item in category], [7.0])

    def test_comparison_endpoint_uses_selected_currency(self) -> None:
        self._data('USD')

        response = self.client.get(
            reverse('users:dashboard_comparison'),
            {'currency': 'USD'},
        )

        self.assertEqual(response.json()['current']['expenses'], 7.0)


class DashboardDataFamilyCurrencyTest(TestCase):
    def test_widgets_ignore_family_currency_the_user_lacks(self) -> None:
        cache.clear()
        user = User.objects.create_user(username='dashboard-own')
        spouse = User.objects.create_user(username='dashboard-spouse')
        group = Group.objects.create(name='dashboard-family')
        for member in (user, spouse):
            FamilyGroupMembership.objects.create(group=group, user=member)
        Account.objects.create(user=user, name_account='RUB', currency='RUB')
        Account.objects.create(
            user=spouse,
            name_account='USD',
            currency='USD',
        )
        self.client.force_login(user)
        self.client.get(reverse('users:dashboard'), {'currency': 'USD'})

        response = self.client.get(
            reverse('users:dashboard_data'),
            {'group_id': 'my'},
        )

        self.assertEqual(response.json()['currency'], 'RUB')
        self.assertEqual(
            self.client.session[constants.ANALYTICS_CURRENCY_SESSION_KEY],
            'USD',
        )

    def test_widgets_use_family_currency_in_family_scope(self) -> None:
        cache.clear()
        user = User.objects.create_user(username='dashboard-own')
        spouse = User.objects.create_user(username='dashboard-spouse')
        group = Group.objects.create(name='dashboard-family')
        for member in (user, spouse):
            FamilyGroupMembership.objects.create(group=group, user=member)
        Account.objects.create(user=user, name_account='RUB', currency='RUB')
        Account.objects.create(
            user=spouse,
            name_account='USD',
            currency='USD',
        )
        self.client.force_login(user)
        self.client.get(reverse('users:dashboard'), {'currency': 'USD'})

        response = self.client.get(
            reverse('users:dashboard_data'),
            {'group_id': 'family'},
        )

        self.assertEqual(response.json()['currency'], 'USD')


class DashboardDataFamilyScopeTest(TestCase):
    user: ClassVar[User]
    member: ClassVar[User]
    owner_account: ClassVar[Account]
    member_account: ClassVar[Account]
    owner_category: ClassVar[Category]
    member_category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(username='scope-owner')
        cls.member = User.objects.create_user(username='scope-member')
        group = Group.objects.create(name='scope-family')
        for member in (cls.user, cls.member):
            FamilyGroupMembership.objects.create(group=group, user=member)
        cls.owner_account = Account.objects.create(
            user=cls.user,
            name_account='Owner USD',
            currency='USD',
        )
        cls.member_account = Account.objects.create(
            user=cls.member,
            name_account='Member USD',
            currency='USD',
        )
        cls.owner_category = Category.objects.create(
            user=cls.user,
            name='OwnerFood',
            type=TransactionType.EXPENSE,
        )
        cls.member_category = Category.objects.create(
            user=cls.member,
            name='MemberFood',
            type=TransactionType.EXPENSE,
        )
        Transaction.objects.create(
            user=cls.user,
            account=cls.owner_account,
            category=cls.owner_category,
            type=TransactionType.EXPENSE,
            amount=Decimal('2.00'),
            date=timezone.now(),
        )
        Transaction.objects.create(
            user=cls.member,
            account=cls.member_account,
            category=cls.member_category,
            type=TransactionType.EXPENSE,
            amount=Decimal('7.00'),
            date=timezone.now(),
        )
        Budget.objects.create(
            user=cls.member,
            category=cls.member_category,
            period=timezone.localdate().replace(day=1),
            amount_limit=Decimal('5.00'),
            currency='USD',
        )

    def setUp(self) -> None:
        cache.clear()
        self.client.force_login(self.user)

    def _data(self, scope: str | None) -> dict[str, Any]:
        params: dict[str, str] = {'currency': 'USD'}
        if scope is not None:
            params['group_id'] = scope
        response = self.client.get(reverse('users:dashboard_data'), params)
        self.assertEqual(response.status_code, 200)
        data: dict[str, Any] = response.json()
        return data

    def _expense_totals(self, data: dict[str, Any]) -> dict[str, float]:
        analytics = data['analytics']
        stats = analytics['stats']
        return {
            'months': sum(month['expenses'] for month in stats['months_data']),
            'top': sum(
                float(item['total']) for item in stats['top_expense_categories']
            ),
            'heatmap': sum(day[1] for day in analytics['expense_heatmap']),
            'comparison': data['comparison']['current']['expenses'],
        }

    def test_family_scope_uses_family_users_and_currency(self) -> None:
        data = self._data('family')

        self.assertEqual(data['currency'], 'USD')
        self.assertEqual(
            self._expense_totals(data),
            dict.fromkeys(('months', 'top', 'heatmap', 'comparison'), 9.0),
        )
        hot = data['analytics']['hot_budget_categories']
        self.assertEqual(len(hot), 1)
        self.assertEqual(hot[0]['category_id'], self.member_category.pk)
        self.assertEqual(hot[0]['fact'], 7.0)

    def test_my_scope_uses_only_own_users_and_currency(self) -> None:
        data = self._data('my')

        self.assertEqual(data['currency'], 'USD')
        self.assertEqual(
            self._expense_totals(data),
            dict.fromkeys(('months', 'top', 'heatmap', 'comparison'), 2.0),
        )
        self.assertEqual(data['analytics']['hot_budget_categories'], [])

    def test_scope_switch_does_not_reuse_other_scope_cache(self) -> None:
        family = self._data('family')
        own = self._data('my')
        default_family = self._data(None)

        self.assertEqual(self._expense_totals(family)['months'], 9.0)
        self.assertEqual(self._expense_totals(own)['months'], 2.0)
        self.assertEqual(self._expense_totals(default_family)['months'], 9.0)

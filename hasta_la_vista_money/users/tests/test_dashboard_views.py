"""Tests for dashboard views.

This module provides test cases for dashboard views including
authentication requirements, template rendering, and JSON responses.
"""

import json
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.test_helpers import setup_container_for_request
from hasta_la_vista_money import constants
from hasta_la_vista_money.users.models import (
    DashboardWidget,
    DashboardWidgetState,
)
from hasta_la_vista_money.users.views import (
    DashboardComparisonView,
    DashboardDataView,
    DashboardDrillDownView,
)

User = get_user_model()

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User as UserType
else:
    UserType = get_user_model()


class DashboardViewTest(TestCase):
    """Test cases for DashboardView.

    Tests dashboard view authentication, template rendering, and context.
    """

    fixtures = [
        'users.yaml',
        'finance_account.yaml',
        'categories.yaml',
        'transactions.yaml',
    ]

    def setUp(self) -> None:
        user = User.objects.first()
        if user is None:
            msg = 'No user found in fixtures'
            raise ValueError(msg)
        self.assertIsInstance(user, User)
        self.user: UserType = user
        self.client.force_login(self.user)

    def test_dashboard_view_requires_login(self) -> None:
        """Test that dashboard requires authentication."""
        self.client.logout()
        response = self.client.get(reverse('users:dashboard'))
        self.assertEqual(response.status_code, 302)

    def test_dashboard_view_renders_template(self) -> None:
        """Test that dashboard renders correct template."""
        response = self.client.get(reverse('users:dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'users/dashboard.html')

    def test_dashboard_view_has_context(self) -> None:
        """Test that dashboard has correct context."""
        response = self.client.get(reverse('users:dashboard'))
        self.assertIn('available_widgets', response.context)
        self.assertIn('default_period', response.context)
        self.assertIn('kpi_cards', response.context)

    def test_dashboard_view_has_clickable_kpi_cards(self) -> None:
        """Test dashboard KPI strip points to filtered operation lists."""
        response = self.client.get(reverse('users:dashboard'))
        kpi_cards = response.context['kpi_cards']

        finances_url = reverse('finances')
        self.assertEqual(len(kpi_cards), 4)
        for card in kpi_cards:
            self.assertIn('url', card)
            self.assertTrue(card['url'].startswith(finances_url))
            self.assertIn('type=', card['url'])

    def test_dashboard_view_omits_calculation_disclaimer(self) -> None:
        response = self.client.get(reverse('users:dashboard'))
        self.assertNotContains(response, 'Может содержать ошибки подсчётов')

    def test_dashboard_view_offers_restore_default_widgets_button(self) -> None:
        response = self.client.get(reverse('users:dashboard'))
        self.assertContains(response, 'Восстановить стандартные виджеты')

    def test_dashboard_view_passes_restore_widgets_texts(self) -> None:
        response = self.client.get(reverse('users:dashboard'))
        self.assertContains(
            response,
            'data-restore-defaults-label="Восстановить стандартные виджеты"',
        )
        self.assertContains(
            response,
            'data-restore-defaults-error="Ошибка восстановления '
            'стандартных виджетов"',
        )


class DashboardDefaultWidgetsTest(TestCase):
    """Default dashboard widget lifecycle for a new user."""

    fixtures = [
        'users.yaml',
        'finance_account.yaml',
        'categories.yaml',
        'transactions.yaml',
    ]

    def setUp(self) -> None:
        user = User.objects.first()
        if user is None:
            msg = 'No user found in fixtures'
            raise ValueError(msg)
        self.assertIsInstance(user, User)
        self.user: UserType = user
        self.client.force_login(self.user)

    def _data(self) -> dict[str, Any]:
        response = self.client.get(reverse('users:dashboard_data'))
        self.assertEqual(response.status_code, 200)
        data: dict[str, Any] = response.json()
        return data

    def _widget_types(self, data: dict[str, Any]) -> list[str]:
        return [widget['widget_type'] for widget in data['widgets']]

    def test_opening_dashboard_page_initializes_default_widgets(self) -> None:
        response = self.client.get(reverse('users:dashboard'))

        self.assertEqual(response.status_code, 200)
        widgets = list(
            DashboardWidget.objects.filter(user=self.user).order_by(
                'position',
            ),
        )
        self.assertEqual(
            [widget.widget_type for widget in widgets],
            [
                'expenses_chart',
                'hot_budget_categories',
                'comparison',
                'top_categories',
            ],
        )

    def test_first_data_open_creates_default_widgets(self) -> None:
        self.assertFalse(
            DashboardWidgetState.objects.filter(
                user=self.user,
                initialized=True,
            ).exists(),
        )

        data = self._data()

        self.assertEqual(
            self._widget_types(data),
            [
                'expenses_chart',
                'hot_budget_categories',
                'comparison',
                'top_categories',
            ],
        )
        self.assertEqual(
            [widget['position'] for widget in data['widgets']],
            [0, 1, 2, 3],
        )
        self.assertTrue(
            all(
                widget['width'] == constants.DASHBOARD_DEFAULT_WIDGET_WIDTH
                for widget in data['widgets']
            ),
        )
        self.assertIn('stats', data['analytics'])
        self.assertIn('current', data['comparison'])
        self.assertTrue(
            DashboardWidgetState.objects.filter(
                user=self.user,
                initialized=True,
            ).exists(),
        )

    def test_reopen_does_not_duplicate_default_widgets(self) -> None:
        first = self._data()
        second = self._data()

        self.assertEqual(
            [widget['id'] for widget in second['widgets']],
            [widget['id'] for widget in first['widgets']],
        )
        self.assertEqual(
            DashboardWidget.objects.filter(user=self.user).count(),
            4,
        )

    def test_deleted_widgets_are_not_recreated_on_reopen(self) -> None:
        self._data()
        for widget in list(DashboardWidget.objects.filter(user=self.user)):
            response = self.client.post(
                reverse('users:dashboard_widget'),
                data={'widget_id': widget.pk, 'action': 'delete'},
                content_type='application/json',
            )
            self.assertEqual(response.status_code, 200)

        self.assertEqual(self._data()['widgets'], [])
        self.assertEqual(self._data()['widgets'], [])
        self.assertEqual(
            DashboardWidget.objects.filter(user=self.user).count(),
            0,
        )

    def test_restore_defaults_action_restores_widgets(self) -> None:
        self._data()
        DashboardWidget.objects.filter(user=self.user).delete()

        response = self.client.post(
            reverse('users:dashboard_widget'),
            data={'action': 'restore_defaults'},
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self._widget_types(self._data()),
            [
                'expenses_chart',
                'hot_budget_categories',
                'comparison',
                'top_categories',
            ],
        )

    def test_restore_defaults_preserves_existing_visible_widget(self) -> None:
        self._data()
        DashboardWidget.objects.filter(user=self.user).delete()
        added = DashboardWidget.objects.create(
            user=self.user,
            widget_type='balance',
            position=0,
        )

        response = self.client.post(
            reverse('users:dashboard_widget'),
            data={'action': 'restore_defaults'},
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        widgets = list(DashboardWidget.objects.filter(user=self.user))
        self.assertEqual([widget.pk for widget in widgets], [added.pk])
        self.assertEqual(widgets[0].widget_type, 'balance')

    def test_restore_defaults_preserves_existing_hidden_widget(self) -> None:
        hidden = DashboardWidget.objects.create(
            user=self.user,
            widget_type='balance',
            position=0,
            is_visible=False,
        )

        response = self.client.post(
            reverse('users:dashboard_widget'),
            data={'action': 'restore_defaults'},
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        widgets = list(DashboardWidget.objects.filter(user=self.user))
        self.assertEqual([widget.pk for widget in widgets], [hidden.pk])

    def test_existing_widget_is_kept_when_initialization_unset(self) -> None:
        DashboardWidget.objects.create(
            user=self.user,
            widget_type='balance',
            position=0,
            width=12,
        )

        data = self._data()

        self.assertEqual(self._widget_types(data), ['balance'])
        self.assertTrue(
            DashboardWidgetState.objects.filter(
                user=self.user,
                initialized=True,
            ).exists(),
        )


class DashboardDataViewTest(TestCase):
    """Test cases for DashboardDataView.

    Tests dashboard data API endpoint, authentication, and JSON responses.
    """

    fixtures = [
        'users.yaml',
        'finance_account.yaml',
        'categories.yaml',
        'transactions.yaml',
    ]

    def setUp(self) -> None:
        user = User.objects.first()
        if user is None:
            msg = 'No user found in fixtures'
            raise ValueError(msg)
        self.assertIsInstance(user, User)
        self.user: UserType = user
        self.client.force_login(self.user)

    def test_dashboard_data_view_requires_login(self) -> None:
        """Test that dashboard API requires authentication."""
        self.client.logout()
        response = self.client.get(reverse('users:dashboard_data'))
        self.assertEqual(response.status_code, 302)

    def test_dashboard_data_view_returns_json(self) -> None:
        """Test that dashboard API returns JSON."""
        response = self.client.get(reverse('users:dashboard_data'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['content-type'], 'application/json')

    def test_dashboard_data_view_contains_widgets(self) -> None:
        """Test that response contains widgets."""
        response = self.client.get(reverse('users:dashboard_data'))
        data = response.json()
        self.assertIn('widgets', data)
        self.assertIsInstance(data['widgets'], list)

    def test_dashboard_data_view_contains_analytics(self) -> None:
        """Test that response contains analytics."""
        response = self.client.get(reverse('users:dashboard_data'))
        data = response.json()
        self.assertIn('analytics', data)
        self.assertIn('stats', data['analytics'])
        self.assertIn('trends', data['analytics'])
        self.assertIn('expense_heatmap', data['analytics'])
        self.assertIn('hot_budget_categories', data['analytics'])

    def test_dashboard_data_view_contains_recent_transactions(self) -> None:
        """Test that response contains recent transactions."""
        response = self.client.get(reverse('users:dashboard_data'))
        data = response.json()
        self.assertIn('recent_transactions', data)
        self.assertIsInstance(data['recent_transactions'], list)

    def test_dashboard_data_view_contains_click_through_urls(self) -> None:
        """Test dashboard data contains operation list URLs for JS clicks."""
        response = self.client.get(reverse('users:dashboard_data'))
        data = response.json()

        self.assertTrue(
            data['click_through']['expense_list_url'].startswith(
                reverse('finances'),
            ),
        )
        self.assertIn('type=expense', data['click_through']['expense_list_url'])
        self.assertTrue(
            data['click_through']['income_list_url'].startswith(
                reverse('finances'),
            ),
        )
        self.assertIn('type=income', data['click_through']['income_list_url'])

    def test_dashboard_data_view_click_through_preserves_scope(self) -> None:
        for scope in ('family', 'my'):
            with self.subTest(scope=scope):
                response = self.client.get(
                    reverse('users:dashboard_data'),
                    {'group_id': scope},
                )
                data = response.json()
                for key, operation_type in (
                    ('expense_list_url', 'expense'),
                    ('income_list_url', 'income'),
                ):
                    parsed = urlparse(data['click_through'][key])
                    params = parse_qs(parsed.query)
                    self.assertEqual(parsed.path, reverse('finances'))
                    self.assertEqual(params['type'], [operation_type])
                    self.assertEqual(params['group_id'], [scope])

    def test_dashboard_data_view_with_period(self) -> None:
        """Test API with period parameter."""
        response = self.client.get(
            reverse('users:dashboard_data'),
            {'period': 'quarter'},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn('comparison', data)

    def test_dashboard_data_view_requires_authentication(self) -> None:
        request = RequestFactory().get(reverse('users:dashboard_data'))
        request.user = AnonymousUser()
        setup_container_for_request(request)
        response = DashboardDataView().get(request)
        payload = json.loads(response.content.decode())
        self.assertEqual(response.status_code, 401)
        self.assertEqual(payload, {'error': 'User not authenticated'})

    @patch('hasta_la_vista_money.users.views.get_dashboard_summary_statistics')
    def test_dashboard_data_view_handles_error(
        self,
        mock_stats: Any,
    ) -> None:
        mock_stats.side_effect = ValueError('boom')
        request = RequestFactory().get(reverse('users:dashboard_data'))
        request.user = self.user
        request.session = SessionStore()
        setup_container_for_request(request)
        response = DashboardDataView().get(request)
        self.assertEqual(response.status_code, 500)
        payload = json.loads(response.content.decode())
        self.assertIn('error', payload)
        self.assertIn('traceback', payload)

    @patch('hasta_la_vista_money.users.views.get_dashboard_summary_statistics')
    def test_dashboard_data_view_does_not_clear_cached_stats(
        self,
        mock_stats: Any,
    ) -> None:
        mock_stats.return_value = {
            'months_data': [],
            'top_expense_categories': [],
            'top_income_categories': [],
            'receipt_info_by_month': [],
            'income_expense': [],
            'transfer_money_log': [],
            'accounts': [],
            'balances_by_currency': {},
            'delta_by_currency': {},
            'chart_combined': {},
            'user': self.user,
            'credit_cards_data': [],
        }
        request = RequestFactory().get(reverse('users:dashboard_data'))
        request.user = self.user
        request.session = SessionStore()
        setup_container_for_request(request)

        with patch(
            'hasta_la_vista_money.users.views.cache.delete',
        ) as mock_delete:
            response = DashboardDataView().get(request)

        self.assertEqual(response.status_code, 200)
        mock_delete.assert_not_called()

    def test_dashboard_data_view_reuses_cached_summary(self) -> None:
        cache.clear()
        self.client.force_login(self.user)

        with CaptureQueriesContext(connection) as first_request_queries:
            first_response = self.client.get(reverse('users:dashboard_data'))

        with CaptureQueriesContext(connection) as second_request_queries:
            second_response = self.client.get(reverse('users:dashboard_data'))

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        self.assertLess(
            len(second_request_queries),
            len(first_request_queries),
        )


class DashboardWidgetConfigViewTest(TestCase):
    """Test cases for DashboardWidgetConfigView.

    Tests widget creation, update, deletion, and configuration.
    """

    fixtures = [
        'users.yaml',
        'finance_account.yaml',
        'categories.yaml',
        'transactions.yaml',
    ]

    def setUp(self) -> None:
        user = User.objects.first()
        if user is None:
            msg = 'No user found in fixtures'
            raise ValueError(msg)
        self.assertIsInstance(user, User)
        self.user: UserType = user
        self.client.force_login(self.user)

    def test_create_widget(self) -> None:
        """Test widget creation."""
        response = self.client.post(
            reverse('users:dashboard_widget'),
            data={
                'widget_type': 'balance',
                'position': 0,
                'width': 6,
                'height': 300,
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        widget = DashboardWidget.objects.filter(user=self.user).first()
        self.assertIsNotNone(widget)
        widget = cast('DashboardWidget', widget)
        self.assertEqual(widget.widget_type, 'balance')

    def test_update_widget(self) -> None:
        """Test widget update."""
        widget = DashboardWidget.objects.create(
            user=self.user,
            widget_type='balance',
            position=0,
            width=6,
            height=300,
        )

        response = self.client.post(
            reverse('users:dashboard_widget'),
            data={
                'widget_id': widget.pk,
                'position': 1,
                'width': 12,
                'height': 400,
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        widget.refresh_from_db()
        self.assertEqual(widget.position, 1)
        self.assertEqual(widget.width, 12)
        self.assertEqual(widget.height, 400)

    def test_resize_preserves_widget_position(self) -> None:
        widget = DashboardWidget.objects.create(
            user=self.user,
            widget_type='balance',
            position=2,
            width=6,
            height=300,
        )

        response = self.client.post(
            reverse('users:dashboard_widget'),
            data={
                'widget_id': widget.pk,
                'width': 8,
                'height': 400,
                'config': {},
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        widget.refresh_from_db()
        self.assertEqual(widget.position, 2)
        self.assertEqual(widget.width, 8)
        self.assertEqual(widget.height, 400)

    def test_delete_widget(self) -> None:
        """Test widget deletion."""
        widget = DashboardWidget.objects.create(
            user=self.user,
            widget_type='balance',
            position=0,
        )

        response = self.client.post(
            reverse('users:dashboard_widget'),
            data={
                'widget_id': widget.pk,
                'action': 'delete',
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            DashboardWidget.objects.filter(pk=widget.pk).exists(),
        )


class DashboardAnalyticsEndpointsTest(TestCase):
    """Test cases for additional analytics endpoints."""

    fixtures = [
        'users.yaml',
        'finance_account.yaml',
        'categories.yaml',
        'transactions.yaml',
    ]

    def setUp(self) -> None:
        user = User.objects.first()
        if user is None:
            msg = 'No user found in fixtures'
            raise ValueError(msg)
        self.assertIsInstance(user, User)
        self.user: UserType = user
        self.client.force_login(self.user)
        self.factory = RequestFactory()

    @patch('hasta_la_vista_money.users.views.get_drill_down_data')
    def test_dashboard_drilldown_returns_data(self, mock_drill: Any) -> None:
        mock_drill.return_value = {'items': [1, 2]}
        response = self.client.get(
            reverse('users:dashboard_drilldown'),
            {
                'category_id': '5',
                'date': '2025-01-01',
                'type': 'income',
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'items': [1, 2]})
        mock_drill.assert_called_once_with(
            user=self.user,
            category_id='5',
            date_str='2025-01-01',
            data_type='income',
            currency='RUB',
        )

    def test_dashboard_drilldown_requires_authentication(self) -> None:
        request = self.factory.get(reverse('users:dashboard_drilldown'))
        request.user = AnonymousUser()
        setup_container_for_request(request)
        response = DashboardDrillDownView().get(request)
        payload = json.loads(response.content.decode())
        self.assertEqual(response.status_code, 401)
        self.assertEqual(payload, {'error': 'User not authenticated'})

    @patch('hasta_la_vista_money.users.views.get_period_comparison')
    def test_dashboard_comparison_returns_data(
        self,
        mock_comparison: Any,
    ) -> None:
        mock_comparison.return_value = {'result': 'ok'}
        response = self.client.get(
            reverse('users:dashboard_comparison'),
            {'period': 'quarter'},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'result': 'ok'})
        mock_comparison.assert_called_once_with(
            user=self.user,
            period_type='quarter',
            currency='RUB',
        )

    def test_dashboard_comparison_requires_authentication(self) -> None:
        request = self.factory.get(reverse('users:dashboard_comparison'))
        request.user = AnonymousUser()
        setup_container_for_request(request)
        response = DashboardComparisonView().get(request)
        payload = json.loads(response.content.decode())
        self.assertEqual(response.status_code, 401)
        self.assertEqual(payload, {'error': 'User not authenticated'})

from typing import TYPE_CHECKING, Any, ClassVar, cast

from django.test import TestCase, override_settings
from django.urls import reverse

from config.containers import ApplicationContainer
from hasta_la_vista_money.notifications.forms import (
    NotificationPreferencesForm,
)
from hasta_la_vista_money.notifications.models import NotificationPreference
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from django.http import HttpResponseRedirect


def _valid_preferences_data(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        'in_app_enabled': 'on',
        'daily_digest_enabled': 'on',
        'daily_digest_hour': '9',
        'quiet_hours_enabled': 'on',
        'quiet_hours_start': '22',
        'quiet_hours_end': '8',
        'weekly_summary_enabled': 'on',
        'weekly_summary_weekday': '6',
        'weekly_summary_hour': '19',
        'notify_credit_cards': 'on',
        'notify_loans': 'on',
        'notify_deposits': 'on',
        'notify_recurring': 'on',
        'notify_cashflow_gap': 'on',
        'notify_budget': 'on',
        'notify_anomalies': 'on',
        'notify_statements': 'on',
        'notify_low_balance': 'on',
        'notify_receipts': 'on',
        'grace_remind_days': '7',
        'loan_remind_days': '3',
        'deposit_remind_days': '7',
        'recurring_remind_days': '2',
        'cashflow_horizon_days': '14',
    }
    values.update(overrides)
    return values


class NotificationPreferencesFormTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()

    def setUp(self) -> None:
        self.preference = NotificationPreference.objects.create(
            user=self.user,
        )

    def test_form_accepts_defaults(self) -> None:
        form = NotificationPreferencesForm(
            data=_valid_preferences_data(),
            instance=self.preference,
        )

        self.assertTrue(form.is_valid(), form.errors)

    def test_form_rejects_invalid_ranges(self) -> None:
        cases = (
            ('daily_digest_hour', '24'),
            ('weekly_summary_weekday', '7'),
            ('quiet_hours_start', '-1'),
            ('grace_remind_days', '-1'),
            ('cashflow_horizon_days', '0'),
        )
        for field_name, value in cases:
            with self.subTest(field=field_name, value=value):
                form = NotificationPreferencesForm(
                    data=_valid_preferences_data(**{field_name: value}),
                    instance=self.preference,
                )
                self.assertFalse(form.is_valid())
                self.assertIn(field_name, form.errors)


class NotificationPreferencesViewTest(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()

    def setUp(self) -> None:
        self.container = ApplicationContainer()
        self.service = self.container.notifications.notification_service()
        self.profile_url = reverse(
            'users:profile',
            kwargs={'pk': self.user.pk},
        )
        self.preferences_url = reverse('notifications:preferences')
        self.client.force_login(self.user)

    def test_profile_page_has_notifications_tab(self) -> None:
        response = self.client.get(self.profile_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="notifications-tab"')
        self.assertContains(response, 'id="notifications"')
        self.assertContains(response, self.preferences_url)
        self.assertContains(response, 'name="in_app_enabled"')
        self.assertContains(response, 'name="grace_remind_days"')
        self.assertContains(response, self.user.timezone_name)
        self.assertContains(response, 'Почтовый сервер не настроен')

    @override_settings(EMAIL_HOST='smtp.example.com')
    def test_profile_hides_email_hint_when_configured(self) -> None:
        response = self.client.get(self.profile_url)

        self.assertNotContains(response, 'Почтовый сервер не настроен')

    def test_profile_honours_notifications_tab_query(self) -> None:
        response = self.client.get(self.profile_url, {'tab': 'notifications'})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['profile_tab'], 'notifications')

    def test_preferences_requires_login(self) -> None:
        self.client.logout()

        response = self.client.post(
            self.preferences_url,
            _valid_preferences_data(),
        )

        self.assertEqual(response.status_code, 302)
        redirect_response = cast('HttpResponseRedirect', response)
        self.assertIn(reverse('login'), redirect_response.url)

    def test_save_preferences(self) -> None:
        data = _valid_preferences_data(
            email_enabled='on',
            telegram_enabled='on',
            daily_digest_hour='7',
            quiet_hours_start='21',
            quiet_hours_end='7',
            weekly_summary_weekday='0',
            weekly_summary_hour='18',
            notify_loans='on',
            notify_budget='on',
            grace_remind_days='10',
            loan_remind_days='5',
            deposit_remind_days='12',
            recurring_remind_days='4',
            cashflow_horizon_days='30',
            include_family_critical='on',
            hide_amounts_external='on',
        )
        data.pop('notify_loans')
        data.pop('notify_budget')

        response = self.client.post(self.preferences_url, data)

        self.assertEqual(response.status_code, 302)
        redirect_response = cast('HttpResponseRedirect', response)
        self.assertIn('tab=notifications', redirect_response.url)
        preference = NotificationPreference.objects.get(user=self.user)
        self.assertTrue(preference.email_enabled)
        self.assertTrue(preference.telegram_enabled)
        self.assertEqual(preference.daily_digest_hour, 7)
        self.assertEqual(preference.quiet_hours_start, 21)
        self.assertEqual(preference.quiet_hours_end, 7)
        self.assertEqual(preference.weekly_summary_weekday, 0)
        self.assertEqual(preference.weekly_summary_hour, 18)
        self.assertFalse(preference.notify_loans)
        self.assertFalse(preference.notify_budget)
        self.assertTrue(preference.notify_credit_cards)
        self.assertEqual(preference.grace_remind_days, 10)
        self.assertEqual(preference.loan_remind_days, 5)
        self.assertEqual(preference.deposit_remind_days, 12)
        self.assertEqual(preference.recurring_remind_days, 4)
        self.assertEqual(preference.cashflow_horizon_days, 30)
        self.assertTrue(preference.include_family_critical)
        self.assertTrue(preference.hide_amounts_external)

    def test_invalid_preferences_render_profile_with_errors(self) -> None:
        response = self.client.post(
            self.preferences_url,
            _valid_preferences_data(daily_digest_hour='25'),
        )

        self.assertEqual(response.status_code, 200)
        form = response.context['notification_preferences_form']
        self.assertIn('daily_digest_hour', form.errors)
        self.assertEqual(response.context['profile_tab'], 'notifications')
        self.assertContains(
            response,
            'class="profile-tab-content active" id="notifications"',
        )
        preference = NotificationPreference.objects.get(user=self.user)
        self.assertEqual(preference.daily_digest_hour, 9)

    def test_preferences_get_redirects_to_profile_tab(self) -> None:
        response = self.client.get(self.preferences_url)

        self.assertEqual(response.status_code, 302)
        redirect_response = cast('HttpResponseRedirect', response)
        self.assertIn('tab=notifications', redirect_response.url)

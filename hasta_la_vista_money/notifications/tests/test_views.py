import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any, ClassVar, cast

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.notifications.models import Notification
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from django.http import HttpResponseRedirect


def _payload(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        'kind': Notification.Kind.LOW_BALANCE,
        'severity': Notification.Severity.WARNING,
        'dedup_key': 'low-balance:1',
        'title': 'Низкий остаток',
        'message': 'На счёте осталось 100 ₽',
        'masked_message': 'На счёте заканчиваются деньги',
        'action_url': '/finance_account/',
        'action_label': 'Открыть счёт',
        'currency': 'RUB',
        'payload': {'account_id': 1},
    }
    values.update(overrides)
    return values


class NotificationCenterViewTest(TestCase):
    user: ClassVar[User]
    other: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()
        cls.other = UserFactory.create()

    def setUp(self) -> None:
        container = ApplicationContainer()
        self.service = container.notifications.notification_service()
        self.client.force_login(self.user)

    def _create(self, **overrides: Any) -> Notification:
        return cast(
            'Notification',
            self.service.upsert_notification(
                user=self.user,
                **_payload(**overrides),
            ),
        )

    def test_requires_login(self) -> None:
        self.client.logout()

        response = self.client.get(reverse('notifications:list'))

        self.assertEqual(response.status_code, 302)
        redirect_response = cast('HttpResponseRedirect', response)
        self.assertIn(reverse('login'), redirect_response.url)

    def test_header_shows_bell_with_unread_badge(self) -> None:
        first = self._create(dedup_key='k1')
        self._create(dedup_key='k2')
        self.service.mark_read(self.user, first.pk)

        response = self.client.get(reverse('notifications:list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="notification-badge"')
        self.assertEqual(response.context['notification_unread_count'], 1)
        self.assertContains(response, reverse('notifications:dropdown'))
        self.assertEqual(
            response.content.decode().count('id="notification-badge"'),
            1,
        )
        self.assertNotContains(response, 'hx-swap-oob="true"')

    def test_bell_badge_is_hidden_without_unread(self) -> None:
        response = self.client.get(reverse('notifications:list'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['notification_unread_count'], 0)
        self.assertContains(response, 'id="notification-badge"')
        self.assertContains(response, 'notification-badge is-hidden')

    def test_empty_state(self) -> None:
        response = self.client.get(reverse('notifications:list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Всё спокойно — важных напоминаний сейчас нет',
        )

    def test_page_lists_notifications_with_actions(self) -> None:
        self._create()

        response = self.client.get(reverse('notifications:list'))

        self.assertContains(response, 'Низкий остаток')
        self.assertContains(response, 'На счёте осталось 100 ₽')
        self.assertContains(response, 'Открыть счёт')
        self.assertContains(response, '/finance_account/')
        self.assertContains(response, 'hx-history="false"')
        self.assertContains(response, 'Отметить все прочитанными')
        self.assertContains(
            response,
            reverse('notifications:mark_all_read'),
        )

    def test_tab_filters(self) -> None:
        active = self._create(dedup_key='active', title='Активное')
        snoozed = self._create(dedup_key='snoozed', title='Отложенное')
        dismissed = self._create(dedup_key='dismissed', title='Скрытое')
        self.service.snooze(self.user, snoozed.pk, days=1)
        self.service.dismiss(self.user, dismissed.pk)

        actual = self.client.get(
            reverse('notifications:list'),
            {'tab': 'actual'},
        )
        snoozed_tab = self.client.get(
            reverse('notifications:list'),
            {'tab': 'snoozed'},
        )
        history = self.client.get(
            reverse('notifications:list'),
            {'tab': 'history'},
        )

        self.assertContains(actual, active.title)
        self.assertNotContains(actual, 'Отложенное')
        self.assertNotContains(actual, 'Скрытое')
        self.assertContains(snoozed_tab, 'Отложенное')
        self.assertNotContains(snoozed_tab, 'Активное')
        self.assertContains(history, 'Скрытое')
        self.assertNotContains(history, 'Активное')

    def test_htmx_tab_returns_partial(self) -> None:
        self._create(title='Активное')

        response = self.client.get(
            reverse('notifications:list'),
            {'tab': 'actual'},
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="notifications-content"')
        self.assertContains(response, 'id="notifications-list"')
        self.assertContains(response, 'hx-swap-oob="true"')
        self.assertNotContains(response, '<html')
        self.assertContains(response, 'Активное')
        self.assertEqual(
            response.content.decode().count('id="notification-badge"'),
            1,
        )

    def test_htmx_tab_updates_active_tab_and_list(self) -> None:
        self._create(dedup_key='actual', title='Активное')
        snoozed = self._create(dedup_key='snoozed', title='Отложенное')
        self.service.snooze(self.user, snoozed.pk, days=1)

        response = self.client.get(
            reverse('notifications:list'),
            {'tab': 'snoozed'},
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        snoozed_match = re.search(
            r'<a[^>]*id="notifications-tab-snoozed"[^>]*>',
            content,
        )
        if snoozed_match is None:
            self.fail('snoozed tab link is missing')
        self.assertIn('is-active', snoozed_match.group(0))
        self.assertIn('aria-selected="true"', snoozed_match.group(0))
        self.assertEqual(content.count('notifications-tab is-active'), 1)

    def test_tab_switch_then_mark_all_read_keeps_selected_tab(self) -> None:
        active = self._create(dedup_key='active', title='Активное')
        snoozed = self._create(dedup_key='snoozed', title='Отложенное')
        self.service.snooze(self.user, snoozed.pk, days=1)

        tab_response = self.client.get(
            reverse('notifications:list'),
            {'tab': 'snoozed'},
            HTTP_HX_REQUEST='true',
        )
        action_url = f'{reverse("notifications:mark_all_read")}?tab=snoozed'
        self.assertContains(tab_response, f'action="{action_url}"')

        response = self.client.post(action_url, HTTP_HX_REQUEST='true')

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Отложенное')
        self.assertNotContains(response, 'Активное')
        active.refresh_from_db()
        snoozed.refresh_from_db()
        self.assertEqual(active.status, Notification.Status.READ)
        self.assertEqual(snoozed.status, Notification.Status.SNOOZED)

    def test_expired_snooze_is_shown_as_active_with_read_action(self) -> None:
        notification = self._create(dedup_key='expired')
        self.service.snooze(self.user, notification.pk, days=1)
        notification.snoozed_until = timezone.now() - timedelta(minutes=1)
        notification.save(update_fields=['snoozed_until'])

        response = self.client.get(
            reverse('notifications:list'),
            {'tab': 'actual'},
        )

        self.assertContains(response, 'notification-status-active')
        self.assertContains(response, 'Актуально')
        self.assertContains(response, 'is-unread')
        self.assertContains(response, 'Прочитано')

    def test_dropdown_shows_expired_snooze_as_active(self) -> None:
        notification = self._create(dedup_key='expired')
        self.service.snooze(self.user, notification.pk, days=1)
        notification.snoozed_until = timezone.now() - timedelta(minutes=1)
        notification.save(update_fields=['snoozed_until'])

        response = self.client.get(
            reverse('notifications:dropdown'),
            HTTP_HX_REQUEST='true',
        )

        self.assertContains(response, 'is-unread')
        self.assertContains(response, 'aria-label="Отметить прочитанным"')
        self.assertContains(response, 'hx-swap-oob="true"')

    def test_dropdown_returns_latest_actual_notifications(self) -> None:
        for index in range(8):
            self._create(
                dedup_key=f'k{index}',
                title=f'Уведомление {index}',
            )

        response = self.client.get(
            reverse('notifications:dropdown'),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Уведомление 7')
        self.assertContains(response, 'Уведомление 2')
        self.assertNotContains(response, 'Уведомление 0')
        self.assertContains(response, reverse('notifications:list'))
        self.assertContains(response, reverse('notifications:mark_all_read'))
        self.assertContains(response, 'hx-swap-oob="true"')

    def test_dropdown_without_htmx_has_no_oob_badge(self) -> None:
        self._create()

        response = self.client.get(reverse('notifications:dropdown'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'hx-swap-oob="true"')
        self.assertNotContains(response, 'id="notification-badge"')

    def test_mark_read_htmx_returns_list_and_updates_status(self) -> None:
        notification = self._create()

        response = self.client.post(
            reverse('notifications:mark_read', args=[notification.pk]),
            {'tab': 'actual'},
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.READ)
        self.assertContains(response, 'id="notifications-list"')

    def test_mark_read_non_htmx_redirects(self) -> None:
        notification = self._create()

        response = self.client.post(
            reverse('notifications:mark_read', args=[notification.pk]),
        )

        self.assertEqual(response.status_code, 302)
        redirect_response = cast('HttpResponseRedirect', response)
        self.assertEqual(
            redirect_response.url,
            reverse('notifications:list'),
        )

    def test_mark_read_for_foreign_notification_is_404(self) -> None:
        foreign = self.service.upsert_notification(
            user=self.other,
            **_payload(dedup_key='foreign'),
        )

        response = self.client.post(
            reverse('notifications:mark_read', args=[foreign.pk]),
        )

        self.assertEqual(response.status_code, 404)
        foreign.refresh_from_db()
        self.assertEqual(foreign.status, Notification.Status.ACTIVE)

    def test_mark_all_read(self) -> None:
        first = self._create(dedup_key='k1')
        second = self._create(dedup_key='k2')

        response = self.client.post(
            reverse('notifications:mark_all_read'),
            {'tab': 'actual'},
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.status, Notification.Status.READ)
        self.assertEqual(second.status, Notification.Status.READ)
        self.assertContains(response, 'hx-swap-oob="true"')
        self.assertContains(response, 'notification-badge is-hidden')

    def test_snooze_for_one_and_three_days(self) -> None:
        notification = self._create(dedup_key='k1')
        before = timezone.now()

        response = self.client.post(
            reverse('notifications:snooze', args=[notification.pk]),
            {'days': '3', 'tab': 'actual'},
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.SNOOZED)
        if notification.snoozed_until is None:
            self.fail('snoozed_until is not set')
        self.assertGreaterEqual(
            notification.snoozed_until,
            before + timedelta(days=3),
        )

        second = self._create(dedup_key='k2')
        response = self.client.post(
            reverse('notifications:snooze', args=[second.pk]),
            {'days': '1', 'tab': 'actual'},
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        second.refresh_from_db()
        self.assertEqual(second.status, Notification.Status.SNOOZED)

    def test_snooze_rejects_unsupported_days(self) -> None:
        notification = self._create()

        response = self.client.post(
            reverse('notifications:snooze', args=[notification.pk]),
            {'days': '5', 'tab': 'actual'},
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 400)
        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.ACTIVE)

    def test_snooze_foreign_notification_is_404(self) -> None:
        foreign = self.service.upsert_notification(
            user=self.other,
            **_payload(dedup_key='foreign'),
        )

        response = self.client.post(
            reverse('notifications:snooze', args=[foreign.pk]),
            {'days': '1'},
        )

        self.assertEqual(response.status_code, 404)
        foreign.refresh_from_db()
        self.assertEqual(foreign.status, Notification.Status.ACTIVE)

    def test_dismiss_and_foreign_dismiss_is_404(self) -> None:
        notification = self._create(dedup_key='own')
        foreign = self.service.upsert_notification(
            user=self.other,
            **_payload(dedup_key='foreign'),
        )

        own_response = self.client.post(
            reverse('notifications:dismiss', args=[notification.pk]),
            {'tab': 'actual'},
            HTTP_HX_REQUEST='true',
        )
        foreign_response = self.client.post(
            reverse('notifications:dismiss', args=[foreign.pk]),
        )

        self.assertEqual(own_response.status_code, 200)
        self.assertEqual(foreign_response.status_code, 404)
        notification.refresh_from_db()
        foreign.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.DISMISSED)
        self.assertEqual(foreign.status, Notification.Status.ACTIVE)

    def test_dropdown_quick_action_returns_dropdown(self) -> None:
        notification = self._create()

        response = self.client.post(
            reverse('notifications:mark_read', args=[notification.pk]),
            {'source': 'dropdown'},
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'notifications-dropdown-panel')
        self.assertContains(response, 'hx-swap-oob="true"')
        notification.refresh_from_db()
        self.assertEqual(notification.status, Notification.Status.READ)

    def test_actions_are_post_only(self) -> None:
        notification = self._create()

        response = self.client.get(
            reverse('notifications:mark_read', args=[notification.pk]),
        )

        self.assertEqual(response.status_code, 405)

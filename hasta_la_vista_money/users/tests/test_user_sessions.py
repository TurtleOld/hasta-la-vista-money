"""End-to-end tests for active user sessions registry and revocation."""

from __future__ import annotations

import importlib
from datetime import timedelta
from typing import Final
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.db import IntegrityError
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_celery_beat.models import PeriodicTask
from structlog.testing import capture_logs

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.system.models import AuditLog
from hasta_la_vista_money.users.models import FamilyGroupMembership, UserSession
from hasta_la_vista_money.users.services.user_session import (
    _session_seen_cache_key,
)
from hasta_la_vista_money.users.tasks import cleanup_expired_user_sessions
from hasta_la_vista_money.users.utils.user_agent import (
    normalize_client_ip,
    normalize_ip_subnet,
    parse_user_agent,
)

User = get_user_model()

PASSWORD: Final = 'strong-session-pass-123'
CHROME_MAC_UA: Final = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)
FIREFOX_LINUX_UA: Final = (
    'Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0'
)


def _session_exists(session_key: str) -> bool:
    engine = importlib.import_module(settings.SESSION_ENGINE)
    store = engine.SessionStore(session_key=session_key)
    return bool(store.exists(session_key))


class UserAgentAndSubnetHelpersTest(TestCase):
    def test_parse_user_agent_identifies_browser_and_os(self) -> None:
        chrome = parse_user_agent(CHROME_MAC_UA)
        self.assertEqual(chrome.browser, 'Chrome')
        self.assertEqual(chrome.os, 'macOS')
        self.assertEqual(chrome.device_label, 'Chrome · macOS')

        firefox = parse_user_agent(FIREFOX_LINUX_UA)
        self.assertEqual(firefox.browser, 'Firefox')
        self.assertEqual(firefox.os, 'Linux')
        self.assertEqual(firefox.device_label, 'Firefox · Linux')

        unknown = parse_user_agent('')
        self.assertEqual(unknown.device_label, '')

    def test_normalize_ip_subnet_ipv4_and_ipv6(self) -> None:
        self.assertEqual(
            normalize_ip_subnet('192.168.10.42'),
            '192.168.10.0/24',
        )
        self.assertEqual(
            normalize_ip_subnet('2001:db8:abcd:0012::1'),
            '2001:db8:abcd::/48',
        )
        self.assertEqual(normalize_client_ip('unknown'), (None, ''))
        self.assertEqual(normalize_ip_subnet(None), '')
        self.assertEqual(normalize_ip_subnet('not-an-ip'), '')


class UserSessionsEndToEndTest(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = User.objects.create_user(
            username='session-owner',
            password=PASSWORD,
        )
        self.other_user = User.objects.create_user(
            username='family-member',
            password=PASSWORD,
        )
        group = Group.objects.create(name='Family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.other_user,
            role=FamilyGroupMembership.Role.VIEWER,
        )

    def _login(
        self,
        client: Client,
        *,
        username: str = 'session-owner',
        user_agent: str = CHROME_MAC_UA,
        remote_addr: str = '198.51.100.7',
    ) -> UserSession:
        response = client.post(
            reverse('login'),
            {'username': username, 'password': PASSWORD},
            HTTP_USER_AGENT=user_agent,
            REMOTE_ADDR=remote_addr,
        )
        self.assertEqual(response.status_code, 302)
        session_key = client.session.session_key
        if not session_key:
            self.fail('Expected Django session_key after login')
        return UserSession.objects.get(session_key=session_key)

    @override_settings(TRUSTED_PROXY_COUNT=1)
    def test_login_creates_user_session_without_audit_log(self) -> None:
        audit_before = AuditLog.objects.count()
        with capture_logs() as cap_logs:
            response = self.client.post(
                reverse('login'),
                {'username': self.user.username, 'password': PASSWORD},
                HTTP_USER_AGENT=CHROME_MAC_UA,
                REMOTE_ADDR='127.0.0.1',
                HTTP_X_FORWARDED_FOR='203.0.113.99, 198.51.100.24',
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(AuditLog.objects.count(), audit_before)

        session_key = self.client.session.session_key
        session = UserSession.objects.get(session_key=session_key)
        self.assertEqual(session.user, self.user)
        self.assertEqual(session.channel, UserSession.Channel.WEB)
        self.assertEqual(session.browser, 'Chrome')
        self.assertEqual(session.os, 'macOS')
        self.assertEqual(session.ip_address, '198.51.100.24')
        self.assertEqual(session.ip_subnet, '198.51.100.0/24')
        self.assertIsNone(session.revoked_at)
        self.assertTrue(
            any(
                entry.get('event') == 'user_session_created'
                for entry in cap_logs
            ),
        )

    @override_settings(TRUSTED_PROXY_COUNT=1)
    def test_login_with_invalid_proxy_ip_stores_none(self) -> None:
        response = self.client.post(
            reverse('login'),
            {'username': self.user.username, 'password': PASSWORD},
            HTTP_USER_AGENT='',
            REMOTE_ADDR='127.0.0.1',
            HTTP_X_FORWARDED_FOR='unknown',
        )
        self.assertEqual(response.status_code, 302)
        session = UserSession.objects.get(
            session_key=self.client.session.session_key,
        )
        self.assertIsNone(session.ip_address)
        self.assertEqual(session.ip_subnet, '')
        self.assertEqual(session.device_label, '')

        page = self.client.get(reverse('users:sessions'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Неизвестное устройство')

    def test_middleware_lazily_registers_existing_session_and_throttles(
        self,
    ) -> None:
        self.client.force_login(self.user)
        UserSession.objects.filter(user=self.user).delete()
        session_key = self.client.session.session_key
        if not session_key:
            self.fail('Expected Django session_key after force_login')
        cache.delete(_session_seen_cache_key(self.user.pk, session_key))
        self.assertEqual(UserSession.objects.filter(user=self.user).count(), 0)

        response = self.client.get(
            reverse('users:sessions'),
            HTTP_USER_AGENT=FIREFOX_LINUX_UA,
            REMOTE_ADDR='192.0.2.15',
        )
        self.assertEqual(response.status_code, 200)
        session = UserSession.objects.get(user=self.user)
        self.assertEqual(session.browser, 'Firefox')
        self.assertEqual(session.ip_subnet, '192.0.2.0/24')

        recent_seen = timezone.now() - timedelta(seconds=60)
        UserSession.objects.filter(pk=session.pk).update(
            last_seen_at=recent_seen,
        )
        self.client.get(reverse('users:sessions'))
        session.refresh_from_db()
        self.assertEqual(session.last_seen_at, recent_seen)

        stale_seen = timezone.now() - timedelta(
            seconds=constants.USER_SESSION_LAST_SEEN_THROTTLE_SECONDS + 30,
        )
        UserSession.objects.filter(pk=session.pk).update(
            last_seen_at=stale_seen,
        )
        cache.delete(_session_seen_cache_key(self.user.pk, session.session_key))
        after_throttle = self.client.get(reverse('users:sessions'))
        self.assertEqual(after_throttle.status_code, 200)
        session.refresh_from_db()
        self.assertGreater(session.last_seen_at, stale_seen)

    def test_profile_contains_link_to_active_sessions_with_tab_query(
        self,
    ) -> None:
        self._login(self.client)
        response = self.client.get(
            reverse('users:profile', kwargs={'pk': self.user.pk}),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('users:sessions'))
        self.assertContains(response, 'Активные сессии')

        sessions_page = self.client.get(reverse('users:sessions'))
        self.assertContains(
            sessions_page,
            f'{reverse("users:profile", kwargs={"pk": self.user.pk})}'
            '?tab=settings',
        )

    def test_sessions_page_marks_current_and_shows_recent_revoked(
        self,
    ) -> None:
        current = self._login(self.client, user_agent=CHROME_MAC_UA)
        other_client = Client()
        other = self._login(other_client, user_agent=FIREFOX_LINUX_UA)

        recent_revoked = UserSession.objects.create(
            user=self.user,
            channel=UserSession.Channel.WEB,
            session_key='old-recent',
            browser='Safari',
            os='iOS',
            device_label='Safari · iOS',
            ip_address='198.51.100.55',
            ip_subnet='198.51.100.0/24',
            revoked_at=timezone.now() - timedelta(days=5),
            revoked_reason=UserSession.RevokedReason.LOGOUT,
        )
        expired_revoked = UserSession.objects.create(
            user=self.user,
            channel=UserSession.Channel.WEB,
            session_key='old-expired',
            browser='Edge',
            os='Windows',
            device_label='Edge · Windows',
            ip_address='198.51.100.66',
            ip_subnet='198.51.100.0/24',
            revoked_at=timezone.now() - timedelta(days=31),
            revoked_reason=UserSession.RevokedReason.LOGOUT,
        )

        response = self.client.get(reverse('users:sessions'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Текущая')
        self.assertContains(response, 'hx-history="false"')
        self.assertNotContains(
            response,
            reverse('users:session_revoke', kwargs={'sid': current.sid}),
        )
        self.assertContains(
            response,
            reverse('users:session_revoke', kwargs={'sid': other.sid}),
        )
        self.assertContains(response, recent_revoked.device_label)
        self.assertNotContains(response, expired_revoked.device_label)

    def test_revoke_single_other_session_deletes_session_store_entry(
        self,
    ) -> None:
        current_client = self.client
        current = self._login(current_client, user_agent=CHROME_MAC_UA)
        other_client = Client()
        other = self._login(other_client, user_agent=FIREFOX_LINUX_UA)

        self.assertTrue(_session_exists(other.session_key))
        audit_before = AuditLog.objects.count()
        with (
            self.captureOnCommitCallbacks(execute=True),
            capture_logs() as cap_logs,
        ):
            response = current_client.post(
                reverse('users:session_revoke', kwargs={'sid': other.sid}),
            )
        self.assertRedirects(response, reverse('users:sessions'))
        self.assertEqual(AuditLog.objects.count(), audit_before)

        other.refresh_from_db()
        current.refresh_from_db()
        self.assertIsNotNone(other.revoked_at)
        self.assertEqual(
            other.revoked_reason,
            UserSession.RevokedReason.REVOKED_BY_USER,
        )
        self.assertIsNone(current.revoked_at)
        self.assertFalse(_session_exists(other.session_key))
        self.assertTrue(_session_exists(current.session_key))

        other_response = other_client.get(reverse('users:sessions'))
        self.assertEqual(other_response.status_code, 302)
        self.assertTrue(
            any(
                entry.get('event') == 'user_session_revoked'
                for entry in cap_logs
            ),
        )

    def test_revoked_session_blocked_even_if_backend_delete_failed(
        self,
    ) -> None:
        current = self._login(self.client, user_agent=CHROME_MAC_UA)
        other_client = Client()
        other = self._login(other_client, user_agent=FIREFOX_LINUX_UA)

        with (
            patch(
                'hasta_la_vista_money.users.services.user_session.'
                '_delete_django_session_keys',
            ),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.client.post(
                reverse('users:session_revoke', kwargs={'sid': other.sid}),
            )

        self.assertTrue(_session_exists(other.session_key))
        revoked_response = other_client.get(reverse('users:sessions'))
        self.assertRedirects(
            revoked_response,
            reverse('login'),
            fetch_redirect_response=False,
        )
        self.assertFalse(_session_exists(other.session_key))
        self.assertEqual(
            UserSession.objects.filter(session_key=other.session_key).count(),
            1,
        )
        self.assertTrue(_session_exists(current.session_key))

    def test_revoked_session_blocked_even_with_stale_seen_cache(self) -> None:
        self._login(self.client, user_agent=CHROME_MAC_UA)
        other_client = Client()
        other = self._login(other_client, user_agent=FIREFOX_LINUX_UA)
        seen_key = _session_seen_cache_key(self.user.pk, other.session_key)
        cache.set(seen_key, 1, timeout=300)

        with (
            patch(
                'hasta_la_vista_money.users.services.user_session.'
                '_delete_django_session_keys',
            ),
            patch(
                'hasta_la_vista_money.users.services.user_session.'
                '_mark_keys_revoked_in_cache',
            ),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.client.post(
                reverse('users:session_revoke', kwargs={'sid': other.sid}),
            )

        self.assertEqual(cache.get(seen_key), 1)
        revoked_response = other_client.get(reverse('users:sessions'))
        self.assertRedirects(
            revoked_response,
            reverse('login'),
            fetch_redirect_response=False,
        )
        self.assertFalse(_session_exists(other.session_key))

    def test_rotate_web_session_key_does_not_resurrect_revoked_session(
        self,
    ) -> None:
        self._login(self.client, user_agent=CHROME_MAC_UA)
        other_client = Client()
        other = self._login(other_client, user_agent=FIREFOX_LINUX_UA)
        old_key = other.session_key

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse('users:session_revoke', kwargs={'sid': other.sid}),
            )

        request = RequestFactory().post(reverse('users:password'))
        request.session = other_client.session
        new_key = 'rotated-after-revoke-key-123456'
        service = ApplicationContainer().users.user_session_service()
        rotated = service.rotate_web_session_key(
            request,
            self.user,
            old_session_key=old_key,
            new_session_key=new_key,
        )
        self.assertFalse(rotated)
        self.assertFalse(
            UserSession.objects.filter(session_key=new_key).exists(),
        )

    def test_cache_delete_failure_does_not_skip_backend_delete(self) -> None:
        self._login(self.client, user_agent=CHROME_MAC_UA)
        other_client = Client()
        other = self._login(other_client, user_agent=FIREFOX_LINUX_UA)

        real_delete = cache.delete

        def fail_only_seen_key(
            key: str,
            version: int | None = None,
        ) -> bool:
            if key.startswith('user_session_seen:'):
                raise RuntimeError('redis seen key delete failed')
            return bool(real_delete(key, version=version))

        with (
            patch(
                'hasta_la_vista_money.users.services.user_session.cache.delete',
                side_effect=fail_only_seen_key,
            ),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self.client.post(
                reverse('users:session_revoke', kwargs={'sid': other.sid}),
            )
        self.assertRedirects(response, reverse('users:sessions'))
        self.assertFalse(_session_exists(other.session_key))
        other_response = other_client.get(reverse('users:sessions'))
        self.assertEqual(other_response.status_code, 302)
        self.assertTrue(
            other_response['Location'].startswith(reverse('login')),
        )

    def test_ajax_request_with_revoked_session_returns_401(self) -> None:
        self._login(self.client, user_agent=CHROME_MAC_UA)
        other_client = Client()
        other = self._login(other_client, user_agent=FIREFOX_LINUX_UA)

        with (
            patch(
                'hasta_la_vista_money.users.services.user_session.'
                '_delete_django_session_keys',
            ),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.client.post(
                reverse('users:session_revoke', kwargs={'sid': other.sid}),
            )

        ajax_response = other_client.get(
            reverse('users:sessions'),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(ajax_response.status_code, 401)
        self.assertIn('detail', ajax_response.json())

    def test_password_change_after_revoke_all_keeps_current_browser_alive(
        self,
    ) -> None:
        current = self._login(self.client, user_agent=CHROME_MAC_UA)
        old_key = current.session_key
        with self.captureOnCommitCallbacks(execute=True):
            revoke_resp = self.client.post(
                reverse('users:sessions_revoke_others'),
            )
        self.assertRedirects(revoke_resp, reverse('users:sessions'))

        new_password = 'new-strong-password-456!'
        with self.captureOnCommitCallbacks(execute=True):
            change_resp = self.client.post(
                reverse('users:password'),
                {
                    'old_password': PASSWORD,
                    'new_password1': new_password,
                    'new_password2': new_password,
                },
            )
        self.assertEqual(change_resp.status_code, 302)
        new_key = self.client.session.session_key
        self.assertNotEqual(new_key, old_key)
        page = self.client.get(reverse('users:sessions'))
        self.assertEqual(page.status_code, 200)
        self.assertTrue(
            UserSession.objects.filter(
                user=self.user,
                session_key=new_key,
                revoked_at__isnull=True,
            ).exists(),
        )

    def test_expired_db_session_still_in_table_is_marked_expired(self) -> None:
        if settings.SESSION_ENGINE not in {
            'django.contrib.sessions.backends.db',
            'django.contrib.sessions.backends.cached_db',
        }:
            return
        self._login(self.client, user_agent=CHROME_MAC_UA)
        stale_key = 'expired-db-session-key-123456'
        Session.objects.create(
            session_key=stale_key,
            session_data='',
            expire_date=timezone.now() - timedelta(minutes=10),
        )
        stale_session = UserSession.objects.create(
            user=self.user,
            channel=UserSession.Channel.WEB,
            session_key=stale_key,
            browser='Edge',
            os='Windows',
            device_label='Edge · Windows',
            last_seen_at=timezone.now(),
        )

        page = self.client.get(reverse('users:sessions'))
        self.assertEqual(page.status_code, 200)
        stale_session.refresh_from_db()
        self.assertIsNotNone(stale_session.revoked_at)
        self.assertEqual(
            stale_session.revoked_reason,
            UserSession.RevokedReason.EXPIRED,
        )

    def test_unique_web_session_key_constraint(self) -> None:
        current = self._login(self.client)
        with self.assertRaises(IntegrityError):
            UserSession.objects.create(
                user=self.user,
                channel=UserSession.Channel.WEB,
                session_key=current.session_key,
            )

    def test_cannot_revoke_current_session_or_family_member_session(
        self,
    ) -> None:
        current = self._login(self.client, user_agent=CHROME_MAC_UA)
        family_client = Client()
        family_session = self._login(
            family_client,
            username=self.other_user.username,
            user_agent=FIREFOX_LINUX_UA,
        )

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse('users:session_revoke', kwargs={'sid': current.sid}),
            )
            self.client.post(
                reverse(
                    'users:session_revoke',
                    kwargs={'sid': family_session.sid},
                ),
            )

        current.refresh_from_db()
        family_session.refresh_from_db()
        self.assertIsNone(current.revoked_at)
        self.assertIsNone(family_session.revoked_at)
        self.assertTrue(_session_exists(family_session.session_key))

        list_response = self.client.get(reverse('users:sessions'))
        self.assertNotContains(list_response, str(family_session.sid))

    def test_revoke_all_other_sessions_blocks_legacy_unregistered_session(
        self,
    ) -> None:
        current = self._login(self.client, user_agent=CHROME_MAC_UA)
        legacy_client = Client()
        legacy_client.force_login(self.user)
        legacy_key = legacy_client.session.session_key
        if not legacy_key:
            self.fail('Expected Django session_key for legacy session')
        # Simulate a pre-deploy session with no UserSession row.
        UserSession.objects.filter(session_key=legacy_key).delete()
        cache.delete(_session_seen_cache_key(self.user.pk, legacy_key))
        self.assertFalse(
            UserSession.objects.filter(session_key=legacy_key).exists(),
        )

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse('users:sessions_revoke_others'),
            )
        self.assertRedirects(response, reverse('users:sessions'))

        legacy_response = legacy_client.get(reverse('users:sessions'))
        self.assertRedirects(
            legacy_response,
            reverse('login'),
            fetch_redirect_response=False,
        )
        self.assertFalse(
            UserSession.objects.filter(session_key=legacy_key).exists(),
        )
        self.assertFalse(_session_exists(legacy_key))
        current.refresh_from_db()
        self.assertIsNone(current.revoked_at)
        self.assertTrue(_session_exists(current.session_key))

    def test_revoke_all_other_sessions_keeps_current_alive(self) -> None:
        current = self._login(self.client, user_agent=CHROME_MAC_UA)
        other_1_client = Client()
        other_1 = self._login(other_1_client, user_agent=FIREFOX_LINUX_UA)
        other_2_client = Client()
        other_2 = self._login(other_2_client, user_agent=FIREFOX_LINUX_UA)
        family_client = Client()
        family_session = self._login(
            family_client,
            username=self.other_user.username,
        )

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse('users:sessions_revoke_others'),
            )
        self.assertRedirects(response, reverse('users:sessions'))

        current.refresh_from_db()
        other_1.refresh_from_db()
        other_2.refresh_from_db()
        family_session.refresh_from_db()
        self.assertIsNone(current.revoked_at)
        self.assertEqual(
            other_1.revoked_reason,
            UserSession.RevokedReason.REVOKED_ALL,
        )
        self.assertEqual(
            other_2.revoked_reason,
            UserSession.RevokedReason.REVOKED_ALL,
        )
        self.assertIsNone(family_session.revoked_at)
        self.assertTrue(_session_exists(current.session_key))
        self.assertFalse(_session_exists(other_1.session_key))
        self.assertFalse(_session_exists(other_2.session_key))
        self.assertTrue(_session_exists(family_session.session_key))

    def test_get_logout_does_not_revoke_session(self) -> None:
        session = self._login(self.client, user_agent=CHROME_MAC_UA)
        response = self.client.get(reverse('logout'))
        self.assertEqual(response.status_code, 405)
        session.refresh_from_db()
        self.assertIsNone(session.revoked_at)
        self.assertTrue(_session_exists(session.session_key))

    def test_logout_marks_current_session_revoked(self) -> None:
        session = self._login(self.client, user_agent=CHROME_MAC_UA)
        with (
            self.captureOnCommitCallbacks(execute=True),
            capture_logs() as cap_logs,
        ):
            response = self.client.post(reverse('logout'))
        self.assertEqual(response.status_code, 302)

        session.refresh_from_db()
        self.assertIsNotNone(session.revoked_at)
        self.assertEqual(
            session.revoked_reason,
            UserSession.RevokedReason.LOGOUT,
        )
        self.assertTrue(
            any(
                entry.get('event') == 'user_session_logout'
                for entry in cap_logs
            ),
        )

    def test_missing_or_expired_backend_session_marked_expired(self) -> None:
        self._login(self.client, user_agent=CHROME_MAC_UA)
        gone = UserSession.objects.create(
            user=self.user,
            channel=UserSession.Channel.WEB,
            session_key='missing-backend-key',
            browser='Opera',
            os='Windows',
            device_label='Opera · Windows',
        )
        page = self.client.get(reverse('users:sessions'))
        self.assertEqual(page.status_code, 200)
        gone.refresh_from_db()
        self.assertIsNotNone(gone.revoked_at)
        self.assertEqual(
            gone.revoked_reason,
            UserSession.RevokedReason.EXPIRED,
        )

    def test_cleanup_task_deletes_only_revoked_older_than_30_days(
        self,
    ) -> None:
        current = self._login(self.client)
        UserSession.objects.filter(pk=current.pk).update(
            created_at=timezone.now() - timedelta(days=90),
            last_seen_at=timezone.now() - timedelta(days=1),
        )
        fresh_revoked = UserSession.objects.create(
            user=self.user,
            session_key='fresh-revoked-key',
            revoked_at=timezone.now() - timedelta(days=15),
            revoked_reason=UserSession.RevokedReason.LOGOUT,
        )
        old_revoked = UserSession.objects.create(
            user=self.user,
            session_key='old-revoked-key',
            revoked_at=timezone.now() - timedelta(days=31),
            revoked_reason=UserSession.RevokedReason.LOGOUT,
        )

        result = cleanup_expired_user_sessions()
        self.assertEqual(result, {'deleted': 1})
        self.assertTrue(UserSession.objects.filter(pk=current.pk).exists())
        self.assertTrue(
            UserSession.objects.filter(pk=fresh_revoked.pk).exists(),
        )
        self.assertFalse(
            UserSession.objects.filter(pk=old_revoked.pk).exists(),
        )

        periodic = PeriodicTask.objects.get(
            name=constants.USER_SESSION_CLEANUP_TASK_NAME,
        )
        self.assertEqual(
            periodic.task,
            constants.USER_SESSION_CLEANUP_TASK_NAME,
        )
        self.assertTrue(periodic.enabled)


@override_settings(SESSION_ENGINE='django.contrib.sessions.backends.cache')
class UserSessionsCacheBackendTest(UserSessionsEndToEndTest):
    """Run all end-to-end session tests against backends.cache."""

from datetime import timedelta
from typing import Any, Final, cast
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.db import connection
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient, APIRequestFactory
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from config.containers import ApplicationContainer
from hasta_la_vista_money.authentication.authentication import (
    CookieJWTAuthentication,
    RevokedTokenError,
    SessionCheckedJWTAuthentication,
)
from hasta_la_vista_money.authentication.views import (
    SessionTokenObtainView,
)
from hasta_la_vista_money.authentication.views import (
    _issue_session_tokens as real_issue_tokens,
)
from hasta_la_vista_money.constants import (
    JWT_SID_CLAIM,
    USER_SESSION_LAST_SEEN_THROTTLE_SECONDS,
)
from hasta_la_vista_money.users.models import UserSession

User = get_user_model()

PASSWORD: Final = 'strong-test-pass-123'
NEW_PASSWORD: Final = 'strong-new-pass-456'


class JWTSessionRevocationEndToEndTest(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = User.objects.create_user(
            username='jwt-session-user',
            password=PASSWORD,
        )
        self.api_list_url = reverse('finance_account:api_list')
        self.token_url = reverse('authentication:token')
        self.token_refresh_url = reverse('authentication:token_refresh')
        self.session_token_url = reverse('authentication:token_session')
        self.sessions_url = reverse('users:sessions')

    @staticmethod
    def _access_sid(raw_token: str) -> Any:
        return AccessToken(cast('Any', raw_token)).get(JWT_SID_CLAIM)

    @staticmethod
    def _refresh_sid(raw_token: str) -> Any:
        return RefreshToken(cast('Any', raw_token)).get(JWT_SID_CLAIM)

    def _api_login(self, user_agent: str = 'TestAPI/1.0') -> dict[str, Any]:
        api_client = APIClient()
        response = api_client.post(
            self.token_url,
            {'username': self.user.username, 'password': PASSWORD},
            format='json',
            HTTP_USER_AGENT=user_agent,
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return dict(response.data)

    def _bearer_get(self, access_token: str) -> Any:
        api_client = APIClient()
        api_client.credentials(HTTP_AUTHORIZATION=f'Bearer {access_token}')
        return api_client.get(self.api_list_url)

    def _refresh(self, refresh_token: str) -> Any:
        api_client = APIClient()
        return api_client.post(
            self.token_refresh_url,
            {'refresh': refresh_token},
            format='json',
        )

    def test_api_login_creates_api_session_and_shows_in_list(self) -> None:
        tokens = self._api_login(user_agent='curl/8.5.0')
        access = AccessToken(tokens['access'])
        refresh = RefreshToken(tokens['refresh'])

        sid = access.get(JWT_SID_CLAIM)
        self.assertIsNotNone(sid)
        self.assertEqual(refresh.get(JWT_SID_CLAIM), sid)

        session = UserSession.objects.get(sid=sid)
        self.assertEqual(session.user_id, self.user.pk)
        self.assertEqual(session.channel, UserSession.Channel.API)
        self.assertEqual(session.refresh_jti, str(refresh['jti']))
        self.assertEqual(
            OutstandingToken.objects.filter(user=self.user).count(),
            1,
        )

        web_client = Client()
        web_client.force_login(self.user)
        response = web_client.get(self.sessions_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'API')

    def test_web_login_and_session_token_reuse_same_session_sid(self) -> None:
        web_client = Client()
        response = web_client.post(
            reverse('login'),
            {'username': self.user.username, 'password': PASSWORD},
            HTTP_USER_AGENT='Mozilla/5.0 Chrome/120.0',
        )
        self.assertEqual(response.status_code, 302)

        access_cookie = response.cookies[
            str(settings.SIMPLE_JWT['AUTH_COOKIE'])
        ].value
        refresh_cookie = response.cookies[
            str(settings.SIMPLE_JWT['AUTH_COOKIE_REFRESH'])
        ].value
        login_sid = self._access_sid(access_cookie)
        self.assertIsNotNone(login_sid)
        self.assertEqual(
            self._refresh_sid(refresh_cookie),
            login_sid,
        )
        self.assertEqual(UserSession.objects.filter(user=self.user).count(), 1)

        token_response = web_client.post(self.session_token_url)
        self.assertEqual(token_response.status_code, 200)
        session_access = token_response.cookies[
            str(settings.SIMPLE_JWT['AUTH_COOKIE'])
        ].value
        session_refresh = token_response.cookies[
            str(settings.SIMPLE_JWT['AUTH_COOKIE_REFRESH'])
        ].value
        self.assertEqual(
            self._access_sid(session_access),
            login_sid,
        )
        self.assertEqual(
            self._refresh_sid(session_refresh),
            login_sid,
        )
        self.assertEqual(UserSession.objects.filter(user=self.user).count(), 1)

    def test_refresh_preserves_sid_updates_jti_and_throttles_last_seen(
        self,
    ) -> None:
        tokens = self._api_login()
        sid = AccessToken(tokens['access']).get(JWT_SID_CLAIM)
        session = UserSession.objects.get(sid=sid)
        stale_time = timezone.now() - timedelta(
            seconds=USER_SESSION_LAST_SEEN_THROTTLE_SECONDS + 30,
        )
        UserSession.objects.filter(pk=session.pk).update(
            last_seen_at=stale_time,
        )

        response = self._refresh(tokens['refresh'])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        new_access = response.data['access']
        new_refresh = response.data['refresh']
        self.assertEqual(AccessToken(new_access).get(JWT_SID_CLAIM), sid)
        self.assertEqual(RefreshToken(new_refresh).get(JWT_SID_CLAIM), sid)
        self.assertEqual(UserSession.objects.filter(user=self.user).count(), 1)

        session.refresh_from_db()
        self.assertEqual(
            session.refresh_jti,
            str(RefreshToken(new_refresh)['jti']),
        )
        self.assertGreater(session.last_seen_at, stale_time)

    def test_revoke_single_api_session_does_not_affect_other_session(
        self,
    ) -> None:
        first = self._api_login(user_agent='FirstAPI/1.0')
        second = self._api_login(user_agent='SecondAPI/1.0')
        first_sid = AccessToken(first['access']).get(JWT_SID_CLAIM)

        web_client = Client()
        web_client.force_login(self.user)
        with self.captureOnCommitCallbacks(execute=True):
            revoke_response = web_client.post(
                reverse('users:session_revoke', kwargs={'sid': first_sid}),
            )
        self.assertEqual(revoke_response.status_code, 302)

        self.assertEqual(
            self._bearer_get(first['access']).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self._refresh(first['refresh']).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self._bearer_get(second['access']).status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self._refresh(second['refresh']).status_code,
            status.HTTP_200_OK,
        )

    def test_revoke_all_others_kills_other_and_legacy_keeps_current(
        self,
    ) -> None:
        web_client = Client()
        login_response = web_client.post(
            reverse('login'),
            {'username': self.user.username, 'password': PASSWORD},
        )
        self.assertEqual(login_response.status_code, 302)
        current_access = login_response.cookies[
            str(settings.SIMPLE_JWT['AUTH_COOKIE'])
        ].value

        other_api = self._api_login()
        legacy_access = str(RefreshToken.for_user(self.user).access_token)

        with self.captureOnCommitCallbacks(execute=True):
            response = web_client.post(reverse('users:sessions_revoke_others'))
        self.assertEqual(response.status_code, 302)

        self.assertEqual(
            self._bearer_get(current_access).status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self._bearer_get(other_api['access']).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self._bearer_get(legacy_access).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

    def test_password_change_revokes_other_sessions_and_keeps_current(
        self,
    ) -> None:
        web_client = Client()
        login_response = web_client.post(
            reverse('login'),
            {'username': self.user.username, 'password': PASSWORD},
        )
        current_access = login_response.cookies[
            str(settings.SIMPLE_JWT['AUTH_COOKIE'])
        ].value
        current_sid = self._access_sid(current_access)

        other_api = self._api_login()
        other_sid = AccessToken(other_api['access']).get(JWT_SID_CLAIM)
        legacy_access = str(RefreshToken.for_user(self.user).access_token)

        with self.captureOnCommitCallbacks(execute=True):
            change_response = web_client.post(
                reverse('users:password'),
                {
                    'old_password': PASSWORD,
                    'new_password1': NEW_PASSWORD,
                    'new_password2': NEW_PASSWORD,
                },
            )
        self.assertEqual(change_response.status_code, 302)

        other_session = UserSession.objects.get(sid=other_sid)
        self.assertEqual(
            other_session.revoked_reason,
            UserSession.RevokedReason.PASSWORD_CHANGED,
        )
        current_session = UserSession.objects.get(sid=current_sid)
        self.assertIsNone(current_session.revoked_at)

        self.assertEqual(
            self._bearer_get(current_access).status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self._bearer_get(other_api['access']).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self._bearer_get(legacy_access).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

    def test_password_reset_revokes_all_sessions_and_tokens(self) -> None:
        api_tokens = self._api_login()
        api_sid = AccessToken(api_tokens['access']).get(JWT_SID_CLAIM)
        legacy_access = str(RefreshToken.for_user(self.user).access_token)

        web_client = Client()
        web_login = web_client.post(
            reverse('login'),
            {'username': self.user.username, 'password': PASSWORD},
        )
        web_access = web_login.cookies[
            str(settings.SIMPLE_JWT['AUTH_COOKIE'])
        ].value
        web_sid = self._access_sid(web_access)

        self.user.refresh_from_db()
        token = default_token_generator.make_token(self.user)
        service = ApplicationContainer().users.password_reset_service()
        with self.captureOnCommitCallbacks(execute=True):
            updated = service.apply_new_password(
                user_id=self.user.pk,
                token=token,
                new_password=NEW_PASSWORD,
            )
        self.assertIsNotNone(updated)

        for sid in (api_sid, web_sid):
            session = UserSession.objects.get(sid=sid)
            self.assertEqual(
                session.revoked_reason,
                UserSession.RevokedReason.PASSWORD_RESET,
            )

        for access_token in (
            api_tokens['access'],
            web_access,
            legacy_access,
        ):
            self.assertEqual(
                self._bearer_get(access_token).status_code,
                status.HTTP_401_UNAUTHORIZED,
            )

    def test_revocation_survives_cache_write_failure_and_recovery(self) -> None:
        api_tokens = self._api_login(user_agent='CacheFailAPI/1.0')
        api_sid = AccessToken(api_tokens['access']).get(JWT_SID_CLAIM)
        legacy_access = str(RefreshToken.for_user(self.user).access_token)

        web_client = Client()
        web_client.force_login(self.user)
        # mock at cache seam: simulate Redis write failure during revoke
        with (
            patch(
                'hasta_la_vista_money.users.services.user_session.cache.set',
                side_effect=RuntimeError('redis write failed'),
            ),
            patch(
                'hasta_la_vista_money.users.services.user_session.cache.delete',
                side_effect=RuntimeError('redis delete failed'),
            ),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = web_client.post(
                reverse('users:session_revoke', kwargs={'sid': api_sid}),
            )
            self.assertEqual(response.status_code, 302)
            revoke_all = web_client.post(
                reverse('users:sessions_revoke_others'),
            )
            self.assertEqual(revoke_all.status_code, 302)

        for access_token in (api_tokens['access'], legacy_access):
            self.assertEqual(
                self._bearer_get(access_token).status_code,
                status.HTTP_401_UNAUTHORIZED,
            )

    def test_session_token_obtain_rejects_bearer_without_django_session(
        self,
    ) -> None:
        api_tokens = self._api_login()
        api_client = APIClient()
        api_client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {api_tokens["access"]}',
        )
        response = api_client.post(self.session_token_url)
        self.assertIn(
            response.status_code,
            (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN),
        )
        self.assertFalse(
            UserSession.objects.filter(
                user=self.user,
                channel=UserSession.Channel.WEB,
            ).exists(),
        )

    def test_legacy_cookie_browser_can_remint_after_revoke_all_others(
        self,
    ) -> None:
        web_client = Client()
        web_client.force_login(self.user)
        legacy_access = str(RefreshToken.for_user(self.user).access_token)
        web_client.cookies[str(settings.SIMPLE_JWT['AUTH_COOKIE'])] = (
            legacy_access
        )

        with self.captureOnCommitCallbacks(execute=True):
            revoke_response = web_client.post(
                reverse('users:sessions_revoke_others'),
            )
        self.assertEqual(revoke_response.status_code, 302)
        self.assertEqual(
            self._bearer_get(legacy_access).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

        remint_response = web_client.post(self.session_token_url)
        self.assertEqual(remint_response.status_code, status.HTTP_200_OK)
        fresh_access = remint_response.cookies[
            str(settings.SIMPLE_JWT['AUTH_COOKIE'])
        ].value
        self.assertIsNotNone(self._access_sid(fresh_access))
        self.assertEqual(
            self._bearer_get(fresh_access).status_code,
            status.HTTP_200_OK,
        )

    def test_api_login_rejects_when_password_changed_concurrently(
        self,
    ) -> None:
        stale_password_hash = self.user.password
        self.user.set_password(NEW_PASSWORD)
        self.user.save(update_fields=['password'])

        request = RequestFactory().post(self.token_url)
        service = ApplicationContainer().users.user_session_service()
        issued = service.issue_api_session_tokens(
            request,
            self.user.pk,
            stale_password_hash,
        )
        self.assertIsNone(issued)
        self.assertEqual(UserSession.objects.filter(user=self.user).count(), 0)

    def test_legacy_refresh_upgrades_to_session_sid_without_duplicates(
        self,
    ) -> None:
        legacy_refresh = str(RefreshToken.for_user(self.user))
        first = self._refresh(legacy_refresh)
        self.assertEqual(first.status_code, status.HTTP_200_OK)
        first_access = first.data['access']
        first_refresh = first.data['refresh']
        sid = self._access_sid(first_access)
        self.assertIsNotNone(sid)
        self.assertEqual(self._refresh_sid(first_refresh), sid)
        self.assertEqual(UserSession.objects.filter(user=self.user).count(), 1)

        second = self._refresh(first_refresh)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(self._access_sid(second.data['access']), sid)
        self.assertEqual(self._refresh_sid(second.data['refresh']), sid)
        self.assertEqual(UserSession.objects.filter(user=self.user).count(), 1)

        replay = self._refresh(legacy_refresh)
        self.assertEqual(replay.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(UserSession.objects.filter(user=self.user).count(), 1)

    def test_session_token_obtain_enforces_csrf(self) -> None:
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.user)
        no_csrf = client.post(self.session_token_url)
        self.assertEqual(no_csrf.status_code, status.HTTP_403_FORBIDDEN)

        client.get(self.sessions_url)
        csrf_token = client.cookies['csrftoken'].value
        with_csrf = client.post(
            self.session_token_url,
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(with_csrf.status_code, status.HTTP_200_OK)

    def test_legacy_refresh_rejects_jti_blacklisted_before_user_lock(
        self,
    ) -> None:
        legacy_refresh_obj = RefreshToken.for_user(self.user)
        payload = dict(legacy_refresh_obj.payload)
        legacy_refresh_obj.blacklist()

        service = ApplicationContainer().users.user_session_service()
        with self.assertRaises(InvalidToken):
            service.lock_and_validate_refresh(payload)
        self.assertEqual(UserSession.objects.filter(user=self.user).count(), 0)

    def test_revocation_returns_401_when_redis_unavailable(self) -> None:
        active_tokens = self._api_login(user_agent='Active/1.0')
        revoked_tokens = self._api_login(user_agent='Revoked/1.0')
        revoked_sid = AccessToken(revoked_tokens['access']).get(JWT_SID_CLAIM)
        UserSession.objects.filter(sid=revoked_sid).update(
            revoked_at=timezone.now(),
            revoked_reason=UserSession.RevokedReason.REVOKED_BY_USER,
        )

        factory = APIRequestFactory()
        # mock at cache seam: prove JWT check does not depend on Redis
        with (
            patch(
                'django.core.cache.cache.get',
                side_effect=RuntimeError('redis down'),
            ),
            patch(
                'django.core.cache.cache.set',
                side_effect=RuntimeError('redis down'),
            ),
        ):
            for auth_cls in (
                CookieJWTAuthentication,
                SessionCheckedJWTAuthentication,
            ):
                auth = auth_cls()
                revoked_request = factory.get(
                    self.api_list_url,
                    HTTP_AUTHORIZATION=f'Bearer {revoked_tokens["access"]}',
                )
                with self.assertRaises((RevokedTokenError, InvalidToken)):
                    auth.authenticate(revoked_request)

                active_request = factory.get(
                    self.api_list_url,
                    HTTP_AUTHORIZATION=f'Bearer {active_tokens["access"]}',
                )
                result = auth.authenticate(active_request)
                if result is None:
                    self.fail('Expected active session token to authenticate')
                user, _ = result
                self.assertEqual(user.pk, self.user.pk)

    def test_revoke_all_others_keeps_earlier_refresh_for_current_sid(
        self,
    ) -> None:
        web_client = Client()
        login_response = web_client.post(
            reverse('login'),
            {'username': self.user.username, 'password': PASSWORD},
        )
        self.assertEqual(login_response.status_code, 302)

        refresh_cookie_name = str(settings.SIMPLE_JWT['AUTH_COOKIE_REFRESH'])
        first_token_resp = web_client.post(self.session_token_url)
        self.assertEqual(first_token_resp.status_code, status.HTTP_200_OK)
        first_refresh = first_token_resp.cookies[refresh_cookie_name].value

        second_token_resp = web_client.post(self.session_token_url)
        self.assertEqual(second_token_resp.status_code, status.HTTP_200_OK)
        second_refresh = second_token_resp.cookies[refresh_cookie_name].value
        self.assertNotEqual(first_refresh, second_refresh)

        other_api = self._api_login()
        legacy_refresh = str(RefreshToken.for_user(self.user))

        with self.captureOnCommitCallbacks(execute=True):
            revoke_resp = web_client.post(
                reverse('users:sessions_revoke_others'),
            )
        self.assertEqual(revoke_resp.status_code, 302)

        self.assertEqual(
            self._refresh(first_refresh).status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self._refresh(other_api['refresh']).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )
        self.assertEqual(
            self._refresh(legacy_refresh).status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

    def test_legacy_refresh_rejects_inactive_user(self) -> None:
        legacy_refresh = str(RefreshToken.for_user(self.user))
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])

        response = self._refresh(legacy_refresh)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertNotIn('access', response.data)
        self.assertNotIn('refresh', response.data)
        self.assertEqual(
            UserSession.objects.filter(user=self.user).count(),
            0,
        )

    def test_session_token_obtain_issues_atomically_and_rejects_revoked(
        self,
    ) -> None:
        web_client = Client()
        web_client.force_login(self.user)
        observed_in_atomic: list[bool] = []

        def spy_issue_tokens(
            *args: Any,
            **kwargs: Any,
        ) -> tuple[str, str]:
            observed_in_atomic.append(connection.in_atomic_block)
            return real_issue_tokens(*args, **kwargs)

        with patch(
            'hasta_la_vista_money.authentication.views._issue_session_tokens',
            side_effect=spy_issue_tokens,
        ):
            ok_resp = web_client.post(self.session_token_url)
        self.assertEqual(ok_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(observed_in_atomic, [True])

        tokens_before = OutstandingToken.objects.filter(user=self.user).count()
        UserSession.objects.filter(user=self.user).update(
            revoked_at=timezone.now(),
            revoked_reason=UserSession.RevokedReason.REVOKED_BY_USER,
        )
        req = APIRequestFactory().post(self.session_token_url)
        req.user = self.user
        req.session = web_client.session
        revoked_resp = SessionTokenObtainView.as_view()(req)
        self.assertEqual(revoked_resp.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(
            OutstandingToken.objects.filter(user=self.user).count(),
            tokens_before,
        )

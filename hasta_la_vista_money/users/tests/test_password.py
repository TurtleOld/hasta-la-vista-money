from typing import TYPE_CHECKING, ClassVar, cast
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.users.models import UserSession
from hasta_la_vista_money.users.services.password import (
    _create_rotated_session as real_create_rotated_session,
)
from hasta_la_vista_money.users.services.password import set_user_password
from hasta_la_vista_money.users.services.user_session import (
    _is_django_session_alive,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.core.types import RequestWithContainer
    from hasta_la_vista_money.users.models import User as UserType
else:
    UserType = get_user_model()

User = get_user_model()


def _dummy_get_response(_request: HttpRequest) -> HttpResponse:
    return HttpResponse()


class SetUserPasswordServiceTest(TestCase):
    """Tests for set_user_password service function."""

    fixtures: ClassVar[list[str]] = ['users.yaml']  # type: ignore[misc]

    def setUp(self) -> None:
        user = User.objects.first()
        if user is None:
            msg: str = 'No user found in fixtures'
            raise ValueError(msg)
        self.assertIsInstance(user, User)
        self.user: UserType = user
        self.factory: RequestFactory = RequestFactory()

    def get_request(self) -> HttpRequest:
        request: HttpRequest = self.factory.post('/set-password/')
        SessionMiddleware(_dummy_get_response).process_request(request)
        request.session.save()
        MessageMiddleware(_dummy_get_response).process_request(request)
        return request

    def _attach_container(self, request: HttpRequest) -> None:
        cast('RequestWithContainer', request).container = ApplicationContainer()

    def test_set_user_password(self) -> None:
        request: HttpRequest = self.get_request()
        request.user = self.user
        form = SetPasswordForm(
            user=self.user,
            data={
                'new_password1': 'newsecurepassword',
                'new_password2': 'newsecurepassword',
            },
        )
        self.assertTrue(form.is_valid())
        self.assertTrue(set_user_password(form, request))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('newsecurepassword'))

    def test_aborts_when_password_changed_concurrently(self) -> None:
        self.user.set_password('initial-pass-123')
        self.user.save(update_fields=['password'])

        request = self.get_request()
        request.user = self.user
        request.session['_auth_user_id'] = str(self.user.pk)
        request.session.save()
        self._attach_container(request)
        session_service = cast(
            'RequestWithContainer',
            request,
        ).container.users.user_session_service()
        session_service.register_web_session(
            request,
            self.user,
            notify_new_login=False,
        )

        form = SetPasswordForm(
            user=self.user,
            data={
                'new_password1': 'changed-via-form-123',
                'new_password2': 'changed-via-form-123',
            },
        )
        self.assertTrue(form.is_valid())

        # Simulate a concurrent password reset updating the hash in DB.
        db_user = User.objects.get(pk=self.user.pk)
        db_user.set_password('reset-wins-456')
        db_user.save(update_fields=['password'])

        created_keys: list[str] = []

        def _capture_rotated(req: HttpRequest, auth_hash: str) -> str:
            key = real_create_rotated_session(req, auth_hash)
            created_keys.append(key)
            return key

        with patch(
            'hasta_la_vista_money.users.services.password.'
            '_create_rotated_session',
            side_effect=_capture_rotated,
        ):
            self.assertFalse(set_user_password(form, request))

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('reset-wins-456'))
        self.assertFalse(self.user.check_password('changed-via-form-123'))
        self.assertNotIn('_auth_user_id', request.session)
        self.assertEqual(len(created_keys), 1)
        self.assertFalse(_is_django_session_alive(created_keys[0]))

    def test_aborts_when_current_session_was_revoked(self) -> None:
        self.user.set_password('initial-pass-123')
        self.user.save(update_fields=['password'])

        request = self.get_request()
        request.user = self.user
        request.session['_auth_user_id'] = str(self.user.pk)
        request.session.save()
        self._attach_container(request)
        session_service = cast(
            'RequestWithContainer',
            request,
        ).container.users.user_session_service()
        user_session = session_service.register_web_session(
            request,
            self.user,
            notify_new_login=False,
        )
        user_session.revoked_at = timezone.now()
        user_session.revoked_reason = UserSession.RevokedReason.REVOKED_BY_USER
        user_session.save(update_fields=['revoked_at', 'revoked_reason'])

        form = SetPasswordForm(
            user=self.user,
            data={
                'new_password1': 'revoked-session-pass-123',
                'new_password2': 'revoked-session-pass-123',
            },
        )
        self.assertTrue(form.is_valid())

        created_keys: list[str] = []

        def _capture_rotated(req: HttpRequest, auth_hash: str) -> str:
            key = real_create_rotated_session(req, auth_hash)
            created_keys.append(key)
            return key

        with patch(
            'hasta_la_vista_money.users.services.password.'
            '_create_rotated_session',
            side_effect=_capture_rotated,
        ):
            self.assertFalse(set_user_password(form, request))

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('initial-pass-123'))
        self.assertFalse(
            self.user.check_password('revoked-session-pass-123'),
        )
        self.assertNotIn('_auth_user_id', request.session)
        self.assertEqual(len(created_keys), 1)
        self.assertFalse(_is_django_session_alive(created_keys[0]))

    def test_set_password_view_redirects_to_login_when_aborted(self) -> None:
        self.user.set_password('initial-pass-123')
        self.user.save(update_fields=['password'])
        self.client.force_login(self.user)

        with patch(
            'hasta_la_vista_money.users.views.auth.set_user_password',
            return_value=False,
        ):
            response = self.client.post(
                reverse('users:password'),
                {
                    'old_password': 'initial-pass-123',
                    'new_password1': 'brand-new-secure-987!',
                    'new_password2': 'brand-new-secure-987!',
                },
            )
        self.assertRedirects(
            response,
            reverse('users:login'),
            fetch_redirect_response=False,
        )
        messages_list = [
            str(msg) for msg in get_messages(response.wsgi_request)
        ]
        self.assertFalse(
            any('успешно установлен' in msg for msg in messages_list),
        )

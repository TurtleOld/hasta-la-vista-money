from django.contrib import messages
from django.contrib.auth import authenticate, login
from django.contrib.auth.forms import AuthenticationForm
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from typing_extensions import TypedDict

from config.containers import ApplicationContainer
from hasta_la_vista_money.authentication.authentication import set_auth_cookies
from hasta_la_vista_money.constants import JWT_SID_CLAIM
from hasta_la_vista_money.users.models import User


def blacklist_refresh_token(raw_token: str | None) -> None:
    """Revoke refresh token; invalid or already revoked tokens are ignored."""
    if not raw_token:
        return
    try:
        RefreshToken(raw_token).blacklist()  # type: ignore[arg-type]
    except TokenError:
        return


class LoginResult(TypedDict, total=False):
    """User login attempt result.

    Attributes:
        user: Authenticated user instance.
        access: JWT access token.
        refresh: JWT refresh token.
        success: Whether login was successful.
    """

    user: User
    access: str
    refresh: str
    success: bool


def login_user(
    request: HttpRequest,
    form: AuthenticationForm,
    success_message: str,
) -> LoginResult:
    """Authenticate and login user.

    Args:
        request: HTTP request object.
        form: Validated authentication form.
        success_message: Success message to display.

    Returns:
        LoginResult with user, tokens, and success status.
    """
    username = form.cleaned_data['username']
    password = form.cleaned_data['password']

    user = authenticate(
        request,
        username=username,
        password=password,
        backend='django.contrib.auth.backends.ModelBackend',
    )
    if user is not None and isinstance(user, User):
        verified_password = user.password
        container = getattr(request, 'container', None)
        session_service = (
            container.users.user_session_service()
            if container is not None
            else ApplicationContainer().users.user_session_service()
        )
        with transaction.atomic():
            locked_user = session_service.lock_user(user.pk)
            if (
                locked_user is None
                or locked_user.password != verified_password
                or not locked_user.is_active
            ):
                return {'success': False}
            login(
                request,
                locked_user,
                backend=getattr(
                    user,
                    'backend',
                    'django.contrib.auth.backends.ModelBackend',
                ),
            )
            try:
                session = session_service.register_web_session(
                    request,
                    locked_user,
                )
                tokens = RefreshToken.for_user(locked_user)
                tokens[JWT_SID_CLAIM] = str(session.sid)
                session_service.bind_refresh_jti(
                    session.pk,
                    str(tokens['jti']),
                    raw_token=str(tokens),
                )
                jwt_access_token = str(tokens.access_token)
                jwt_refresh_token = str(tokens)
            except (ValueError, TypeError, AttributeError):
                jwt_access_token = ''  # nosec B105 - пустой фолбэк, не пароль
                jwt_refresh_token = ''  # nosec B105 - пустой фолбэк, не пароль

        messages.success(request, success_message)
        return {
            'user': locked_user,
            'access': jwt_access_token,
            'refresh': jwt_refresh_token,
            'success': True,
        }
    return {'success': False}


def set_auth_cookies_in_response(
    response: HttpResponse,
    access_token: str,
    refresh_token: str | None = None,
) -> HttpResponse:
    """Set JWT cookies in HTTP response.

    Args:
        response: HTTP response object.
        access_token: JWT access token.
        refresh_token: Optional JWT refresh token.

    Returns:
        HttpResponse with JWT cookies set.
    """
    return set_auth_cookies(response, access_token, refresh_token)

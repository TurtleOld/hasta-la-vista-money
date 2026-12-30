from typing import Literal, ParamSpec, TypeVar, cast
from uuid import UUID

import structlog
from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.utils.translation import gettext_lazy as _
from rest_framework import exceptions
from rest_framework.request import Request
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import Token

from hasta_la_vista_money.constants import JWT_SID_CLAIM
from hasta_la_vista_money.users.models import User, UserSession

T = TypeVar('T', bound=HttpResponse)
P = ParamSpec('P')
SameSite = Literal['Strict', 'Lax', 'None'] | None


class RevokedTokenError(InvalidToken):
    """Raised when a syntactically valid JWT has been revoked."""


def _check_sid_not_revoked(validated_token: Token, sid_raw: object) -> None:
    try:
        sid = UUID(str(sid_raw))
    except (ValueError, TypeError) as exc:
        raise RevokedTokenError(str(_('Сессия завершена.'))) from exc

    row = (
        UserSession.objects.filter(sid=sid)
        .values('user_id', 'revoked_at')
        .first()
    )
    token_user_id = validated_token.get(api_settings.USER_ID_CLAIM)
    if (
        row is None
        or row['revoked_at'] is not None
        or (
            token_user_id is not None
            and str(row['user_id']) != str(token_user_id)
        )
    ):
        raise RevokedTokenError(str(_('Сессия завершена.')))


def _check_legacy_token_not_revoked(validated_token: Token) -> None:
    user_id = validated_token.get(api_settings.USER_ID_CLAIM)
    if user_id is None:
        return
    try:
        user_pk = int(str(user_id))
        valid_after = (
            User.objects.filter(pk=user_pk)
            .values_list('tokens_valid_after', flat=True)
            .first()
        )
    except (ValueError, TypeError):
        return
    if valid_after is None:
        return
    iat = validated_token.get('iat')
    if iat is None:
        raise RevokedTokenError(str(_('Сессия завершена.')))
    try:
        iat_ts = float(iat)
    except (ValueError, TypeError) as exc:
        raise RevokedTokenError(str(_('Сессия завершена.'))) from exc
    if iat_ts < valid_after.timestamp():
        raise RevokedTokenError(str(_('Сессия завершена.')))


def assert_token_not_revoked(validated_token: Token) -> None:
    """Reject JWTs revoked by session ``sid`` or user ``tokens_valid_after``."""
    sid_raw = validated_token.get(JWT_SID_CLAIM)
    if sid_raw is not None:
        _check_sid_not_revoked(validated_token, sid_raw)
        return
    _check_legacy_token_not_revoked(validated_token)


class SessionCheckedJWTAuthentication(JWTAuthentication):
    """JWT authentication that rejects revoked sessions and legacy tokens."""

    def get_validated_token(self, raw_token: bytes) -> Token:
        validated_token = super().get_validated_token(raw_token)
        assert_token_not_revoked(validated_token)
        return validated_token


class CookieJWTAuthentication(SessionCheckedJWTAuthentication):
    """Custom JWT authentication that uses HttpOnly cookies
    instead of Authorization header"""

    def authenticate(self, request: Request) -> tuple[User, Token] | None:  # type: ignore[override]
        cookie_token = request.COOKIES.get(
            str(settings.SIMPLE_JWT['AUTH_COOKIE']),
        )

        if cookie_token is not None:
            result = self._authenticate_from_cookie(cookie_token, request)
            if result is not None:
                return result

        return self._authenticate_from_header(request)

    def _authenticate_from_cookie(
        self,
        cookie_token: str,
        request: Request,
    ) -> tuple[User, Token] | None:
        logger = structlog.get_logger(__name__)
        try:
            raw_token = cookie_token.encode('utf-8')
            validated_token = self.get_validated_token(raw_token)
            user = self.get_user(validated_token)

            if not isinstance(user, User):
                self._raise_invalid_user_type(user)
                return None
        except (TypeError, RevokedTokenError):
            raise
        except (
            InvalidToken,
            ValueError,
            KeyError,
            AttributeError,
            ImportError,
            RuntimeError,
            OSError,
        ) as e:
            logger.warning(
                ('Cookie token validation failed, trying Authorization header'),
                error=str(e),
                path=request.path,
            )
            return None
        self.enforce_csrf(request)
        return user, validated_token

    def enforce_csrf(self, request: Request) -> None:
        """Run Django's CSRF check for cookie-based authentication."""

        def get_response(_: HttpRequest) -> HttpResponse:
            return HttpResponse()

        check = CsrfViewMiddleware(get_response)
        check.process_request(request)
        reason = check.process_view(request, get_response, (), {})
        if reason:
            message = f'CSRF Failed: {reason}'
            raise exceptions.PermissionDenied(message)

    def _authenticate_from_header(
        self,
        request: Request,
    ) -> tuple[User, Token] | None:
        logger = structlog.get_logger(__name__)
        header = cast('bytes | None', self.get_header(request))
        if header is None:
            auth_header_raw = request.META.get(
                'HTTP_AUTHORIZATION',
            ) or request.META.get('Authorization')
            if auth_header_raw and auth_header_raw.startswith('Bearer '):
                header = auth_header_raw.encode('utf-8')
            else:
                logger.warning(
                    'Authorization header not found by get_header',
                    path=request.path,
                    has_auth_meta_key='HTTP_AUTHORIZATION' in request.META
                    or 'Authorization' in request.META,
                    auth_header_present=auth_header_raw is not None,
                    all_meta_keys_with_auth=[
                        k for k in request.META if 'AUTH' in k.upper()
                    ],
                )
                return None
        raw_token_raw = self.get_raw_token(header)
        if raw_token_raw is None:
            logger.warning(
                'Failed to extract raw token from header',
                path=request.path,
            )
            return None

        try:
            validated_token = self.get_validated_token(raw_token_raw)
            user = self.get_user(validated_token)

            if not isinstance(user, User):
                self._raise_invalid_user_type(user)
                return None
            return user, validated_token
        except (TypeError, RevokedTokenError):
            raise
        except (
            InvalidToken,
            ValueError,
            KeyError,
            AttributeError,
            ImportError,
            RuntimeError,
            OSError,
        ) as e:
            logger.warning(
                'Authorization header token validation failed',
                error=str(e),
                error_type=type(e).__name__,
                path=request.path,
            )
            return None

    def _raise_invalid_user_type(self, user: object) -> None:
        raise TypeError(
            _('Ожидался экземпляр User, получен {type_name}').format(
                type_name=type(user),
            ),
        )

    def authenticate_header(self, request: Request) -> str:
        return 'Bearer realm="api"'


def set_auth_cookies[T: HttpResponse](
    response: T,
    access_token: str,
    refresh_token: str | None = None,
) -> T:
    """Set JWT tokens as HttpOnly cookies in the response"""
    jwt_settings = settings.SIMPLE_JWT
    samesite_value: SameSite = None
    samesite_setting = jwt_settings.get('AUTH_COOKIE_SAMESITE')
    if samesite_setting:
        samesite_str = str(samesite_setting)
        if samesite_str in ('Strict', 'Lax', 'None'):
            samesite_value = cast('SameSite', samesite_str)
        else:
            samesite_value = None

    response.set_cookie(
        str(jwt_settings['AUTH_COOKIE']),
        access_token,
        max_age=(
            cast('int', jwt_settings['AUTH_COOKIE_MAX_AGE'])
            if jwt_settings['AUTH_COOKIE_MAX_AGE'] is not None
            else None
        ),
        domain=str(jwt_settings['AUTH_COOKIE_DOMAIN'])
        if jwt_settings['AUTH_COOKIE_DOMAIN']
        else None,
        secure=bool(jwt_settings['AUTH_COOKIE_SECURE']),
        httponly=bool(jwt_settings['AUTH_COOKIE_HTTP_ONLY']),
        samesite=samesite_value,
        path=str(jwt_settings['AUTH_COOKIE_PATH']),
    )
    if refresh_token:
        response.set_cookie(
            str(jwt_settings['AUTH_COOKIE_REFRESH']),
            refresh_token,
            max_age=(
                cast('int', jwt_settings['AUTH_COOKIE_REFRESH_MAX_AGE'])
                if jwt_settings['AUTH_COOKIE_REFRESH_MAX_AGE'] is not None
                else None
            ),
            domain=str(jwt_settings['AUTH_COOKIE_DOMAIN'])
            if jwt_settings['AUTH_COOKIE_DOMAIN']
            else None,
            secure=bool(jwt_settings['AUTH_COOKIE_SECURE']),
            httponly=bool(jwt_settings['AUTH_COOKIE_HTTP_ONLY']),
            samesite=samesite_value,
            path=str(jwt_settings['AUTH_COOKIE_PATH']),
        )

    return response


def clear_auth_cookies[T: HttpResponse](response: T) -> T:
    """Clear JWT token cookies from the response"""
    jwt_settings = settings.SIMPLE_JWT
    cookie_domain = (
        str(jwt_settings['AUTH_COOKIE_DOMAIN'])
        if jwt_settings['AUTH_COOKIE_DOMAIN']
        else None
    )
    response.delete_cookie(
        str(jwt_settings['AUTH_COOKIE']),
        path=str(jwt_settings['AUTH_COOKIE_PATH']),
        domain=cookie_domain,
    )
    response.delete_cookie(
        str(jwt_settings['AUTH_COOKIE_REFRESH']),
        path=str(jwt_settings['AUTH_COOKIE_PATH']),
        domain=cookie_domain,
    )
    return response


def get_token_from_cookie(request: HttpRequest | Request) -> str | None:
    """Get JWT token from cookie"""
    auth_cookie = str(settings.SIMPLE_JWT['AUTH_COOKIE'])
    return request.COOKIES.get(auth_cookie)


def get_refresh_token_from_cookie(
    request: HttpRequest | Request,
) -> str | None:
    """Get refresh token from cookie"""
    refresh_cookie = str(settings.SIMPLE_JWT['AUTH_COOKIE_REFRESH'])
    return request.COOKIES.get(refresh_cookie)

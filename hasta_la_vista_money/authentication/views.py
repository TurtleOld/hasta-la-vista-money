from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from django.db import transaction
from django.utils.translation import gettext_lazy as _
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.serializers import TokenObtainSerializer
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import (
    TokenObtainPairView,
    TokenRefreshView,
)

from config.containers import ApplicationContainer
from hasta_la_vista_money.api.throttling import LoginRateThrottle
from hasta_la_vista_money.authentication.authentication import (
    clear_auth_cookies,
    get_refresh_token_from_cookie,
    set_auth_cookies,
)
from hasta_la_vista_money.constants import JWT_SID_CLAIM
from hasta_la_vista_money.users.models import User, UserSession

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser
    from django.http import HttpRequest
    from rest_framework.request import Request

    from hasta_la_vista_money.users.protocols.services import (
        UserSessionServiceProtocol,
    )


def _raw_request(request: Request) -> HttpRequest:
    return cast('HttpRequest', getattr(request, '_request', request))


def _get_user_session_service(
    request: Request,
) -> UserSessionServiceProtocol:
    container = getattr(request, 'container', None)
    if container is None:
        container = getattr(_raw_request(request), 'container', None)
    if container is not None:
        return cast(
            'UserSessionServiceProtocol',
            container.users.user_session_service(),
        )
    return cast(
        'UserSessionServiceProtocol',
        ApplicationContainer().users.user_session_service(),
    )


def _issue_session_tokens(
    user: User,
    session: UserSession,
    session_service: UserSessionServiceProtocol,
) -> tuple[str, str]:
    refresh = RefreshToken.for_user(user)
    refresh[JWT_SID_CLAIM] = str(session.sid)
    session_service.bind_refresh_jti(
        session.pk,
        str(refresh['jti']),
        raw_token=str(refresh),
    )
    return str(refresh.access_token), str(refresh)


@extend_schema(
    tags=['authentication'],
    summary=_('Получение JWT токенов из сессии'),
    description=_(
        'Получить JWT токены на основе Django session аутентификации',
    ),
    request=None,
    responses={
        200: OpenApiResponse(
            description=_('Токены успешно получены'),
            response={
                'type': 'object',
                'properties': {
                    'success': {'type': 'boolean'},
                },
            },
        ),
        400: OpenApiResponse(description=_('Ошибка при получении токенов')),
    },
)
class SessionTokenObtainView(APIView):
    """Get JWT tokens based on Django session authentication"""

    schema = AutoSchema()
    authentication_classes = (SessionAuthentication,)
    permission_classes = (IsAuthenticated,)

    def _validate_user(self, user: User | AnonymousUser) -> None:
        if not isinstance(user, User):
            raise TypeError(_('Пользователь не авторизован'))

    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        try:
            self._validate_user(request.user)
            user = cast('User', request.user)
            raw_request = _raw_request(request)
            if not getattr(raw_request.session, 'session_key', None):
                response = Response(
                    {'error': str(_('Сессия завершена.'))},
                    status=status.HTTP_401_UNAUTHORIZED,
                )
                return clear_auth_cookies(response)
            session_service = _get_user_session_service(request)
            with transaction.atomic():
                locked_user = session_service.lock_user(user.pk)
                if locked_user is None or not locked_user.is_active:
                    response = Response(
                        {'error': str(_('Сессия завершена.'))},
                        status=status.HTTP_401_UNAUTHORIZED,
                    )
                    return clear_auth_cookies(response)
                session = session_service.register_web_session(
                    raw_request,
                    locked_user,
                )
                if (
                    session.revoked_at is not None
                    or session.user_id != locked_user.pk
                ):
                    response = Response(
                        {'error': str(_('Сессия завершена.'))},
                        status=status.HTTP_401_UNAUTHORIZED,
                    )
                    return clear_auth_cookies(response)
                access_token, refresh_token = _issue_session_tokens(
                    locked_user,
                    session,
                    session_service,
                )

            response = Response({'success': True})
            return set_auth_cookies(response, access_token, refresh_token)

        except (TypeError, ValueError, KeyError) as e:
            response = Response(
                {'error': str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )
            return clear_auth_cookies(response)


@extend_schema(
    tags=['authentication'],
    summary=_('Получение JWT токенов'),
    description=_(
        'Получить access и refresh JWT токены. '
        'Токены возвращаются в JSON ответе и дополнительно устанавливаются '
        'в HttpOnly cookies для веб-клиентов.',
    ),
    responses={
        200: OpenApiResponse(
            description=_('Токены успешно получены'),
            response={
                'type': 'object',
                'properties': {
                    'success': {'type': 'boolean'},
                    'access': {'type': 'string'},
                    'refresh': {'type': 'string'},
                },
            },
        ),
        400: OpenApiResponse(description=_('Ошибка валидации данных')),
        401: OpenApiResponse(description=_('Неверные учетные данные')),
    },
)
class CookieTokenObtainPairView(TokenObtainPairView):
    """Custom token obtain view that sets HttpOnly cookies and returns JSON"""

    schema = AutoSchema()
    serializer_class = TokenObtainSerializer
    throttle_classes = (LoginRateThrottle,)

    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        try:
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            user = getattr(serializer, 'user', None)
            if not isinstance(user, User):
                raise TypeError(_('Пользователь не авторизован'))

            session_service = _get_user_session_service(request)
            issued = session_service.issue_api_session_tokens(
                _raw_request(request),
                user.pk,
                user.password,
            )
            if issued is None:
                response = Response(
                    {'error': str(_('Сессия завершена.'))},
                    status=status.HTTP_401_UNAUTHORIZED,
                )
                return clear_auth_cookies(response)
            _session, access_token, refresh_token = issued

            response = Response(
                {
                    'success': True,
                    'access': access_token,
                    'refresh': refresh_token,
                },
                status=status.HTTP_200_OK,
            )
            return set_auth_cookies(
                response,
                access_token,
                refresh_token,
            )

        except (TypeError, ValueError, KeyError) as e:
            response = Response(
                {'error': str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )
            return clear_auth_cookies(response)


@extend_schema(
    tags=['authentication'],
    summary=_('Обновление JWT токена'),
    description=_(
        'Обновить access токен используя refresh токен. '
        'Refresh токен может быть передан в JSON body ({"refresh": "<token>"}) '
        'или в HttpOnly cookie. Приоритет: сначала JSON body, затем cookie. '
        'Ответ всегда содержит access и refresh в JSON. '
        'Cookies устанавливаются дополнительно для веб-клиентов.',
    ),
    responses={
        200: OpenApiResponse(
            description=_('Токены успешно обновлены'),
            response={
                'type': 'object',
                'properties': {
                    'success': {'type': 'boolean'},
                    'access': {'type': 'string'},
                    'refresh': {'type': 'string'},
                },
            },
        ),
        400: OpenApiResponse(
            description='Refresh токен не найден (отсутствует в body и cookie)',
        ),
        401: OpenApiResponse(
            description=_('Невалидный или истёкший refresh токен'),
        ),
    },
)
class CookieTokenRefreshView(TokenRefreshView):
    """Custom token refresh view that works with JSON body and cookies"""

    schema = AutoSchema()

    def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        refresh_token = None

        if hasattr(request, 'data') and request.data:
            refresh_token = request.data.get('refresh')

        if not refresh_token:
            refresh_token = get_refresh_token_from_cookie(request)

        if not refresh_token:
            error_msg = (
                'No refresh token found. '
                'Provide refresh in JSON body or cookie.'
            )
            response = Response(
                {'error': error_msg},
                status=status.HTTP_400_BAD_REQUEST,
            )
            return clear_auth_cookies(response)

        try:
            session_service = _get_user_session_service(request)
            raw_request = _raw_request(request)
            with transaction.atomic():
                if not isinstance(refresh_token, str):
                    raise InvalidToken(str(_('Сессия завершена.')))
                old_refresh = RefreshToken(cast('Any', refresh_token))
                locked_user, session = (
                    session_service.lock_and_validate_refresh(
                        dict(old_refresh.payload),
                    )
                )
                if session is None:
                    old_refresh.blacklist()
                    session = (
                        session_service.resolve_session_for_legacy_refresh(
                            raw_request,
                            locked_user,
                        )
                    )
                    new_access, new_refresh = _issue_session_tokens(
                        locked_user,
                        session,
                        session_service,
                    )
                else:
                    serializer = self.get_serializer(
                        data={'refresh': refresh_token},
                    )
                    serializer.is_valid(raise_exception=True)
                    refresh = serializer.validated_data
                    new_access = refresh['access']
                    new_refresh = refresh.get('refresh', refresh_token)
                    if isinstance(new_refresh, str):
                        new_refresh_obj = RefreshToken(cast('Any', new_refresh))
                        session_service.touch_and_bind_refresh_jti(
                            session.pk,
                            str(new_refresh_obj['jti']),
                        )

            response = Response(
                {
                    'success': True,
                    'access': new_access,
                    'refresh': new_refresh,
                },
            )
            return set_auth_cookies(
                response,
                new_access,
                new_refresh,
            )

        except (InvalidToken, TokenError):
            response = Response(
                {'error': 'Invalid refresh token'},
                status=status.HTTP_401_UNAUTHORIZED,
            )
            return clear_auth_cookies(response)
        except (TypeError, ValueError, KeyError) as e:
            response = Response(
                {'error': str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )
            return clear_auth_cookies(response)

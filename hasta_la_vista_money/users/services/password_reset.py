"""Password reset availability, delivery and rate limiting services."""

from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING, Final
from urllib.parse import urljoin, urlsplit

import structlog
from axes import utils as axes_utils
from axes.handlers.proxy import AxesProxyHandler
from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.mail import send_mail
from django.db import close_old_connections, transaction
from django.urls import reverse
from django.utils import translation
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.client_ip import get_client_ip
from hasta_la_vista_money.users.services.password import (
    blacklist_user_refresh_tokens,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from django.http import HttpRequest

    from hasta_la_vista_money.users.models import User
    from hasta_la_vista_money.users.protocols.services import (
        PasswordResetChannelProtocol,
        PasswordResetTaskSchedulerProtocol,
    )
    from hasta_la_vista_money.users.repositories.password_reset_repository import (  # noqa: E501
        PasswordResetRepository,
    )

logger = structlog.get_logger(__name__)

_PASSWORD_RESET_EXECUTOR: Final[ThreadPoolExecutor] = ThreadPoolExecutor(
    max_workers=constants.PASSWORD_RESET_DELIVERY_WORKERS,
    thread_name_prefix='password-reset',
)


def _email_host() -> str:
    return str(getattr(settings, 'EMAIL_HOST', '') or '').strip()


def _valid_base_url() -> str | None:
    base_url = str(getattr(settings, 'BASE_URL', '') or '').strip()
    if not base_url:
        return None
    try:
        parsed = urlsplit(base_url)
        _ = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme.lower() not in constants.PASSWORD_RESET_URL_SCHEMES
        or not parsed.hostname
    ):
        return None
    return base_url


def _email_channel_configured() -> bool:
    return bool(_email_host() and _valid_base_url())


def is_password_reset_available() -> bool:
    """Return whether any password reset delivery channel is configured."""
    telegram_bot_token = str(
        getattr(settings, 'TELEGRAM_BOT_TOKEN', '') or '',
    ).strip()
    return _email_channel_configured() or bool(telegram_bot_token)


def normalize_email(email: str) -> str:
    """Normalize an email for case-insensitive matching."""
    return email.strip().lower()


def build_password_reset_url(*, uidb64: str, token: str) -> str:
    """Build the absolute password reset confirmation URL."""
    path = reverse(
        'users:password_reset_confirm',
        kwargs={'uidb64': uidb64, 'token': token},
    )
    base_url = _valid_base_url()
    if base_url is None:
        return path
    return urljoin(f'{base_url.rstrip("/")}/', path.lstrip('/'))


def is_axes_locked(request: HttpRequest, username: str | None) -> bool:
    """Return whether axes has locked out the client for the username."""
    if not bool(getattr(settings, 'AXES_ENABLED', False)):
        return False
    credentials = {'username': username} if username else None
    return bool(AxesProxyHandler.is_locked(request, credentials))


def reset_axes_lockout(username: str) -> None:
    """Clear axes lockout records for the username."""
    axes_utils.reset(username=username)


def _run_reset_delivery(task: Callable[[], None]) -> None:
    close_old_connections()
    try:
        task()
    except Exception:
        logger.exception('password_reset_delivery_failed')
    finally:
        close_old_connections()


class PasswordResetScheduler:
    """Runs password reset delivery outside the request thread."""

    def submit(self, task: Callable[[], None]) -> None:
        _PASSWORD_RESET_EXECUTOR.submit(_run_reset_delivery, task)


class EmailPasswordResetChannel:
    """Email delivery channel for password reset links."""

    def is_configured(self) -> bool:
        return _email_channel_configured()

    def send_reset_link(self, *, email: str, reset_url: str) -> bool:
        subject = str(constants.PASSWORD_RESET_EMAIL_SUBJECT)
        body = str(constants.PASSWORD_RESET_EMAIL_BODY) % {
            'reset_url': reset_url,
        }
        from_email = (
            str(getattr(settings, 'DEFAULT_FROM_EMAIL', '') or '').strip()
            or str(getattr(settings, 'EMAIL_HOST_USER', '') or '').strip()
            or constants.RESET_LINK_FROM_EMAIL_FALLBACK
        )
        sent = send_mail(
            subject,
            body,
            from_email,
            [email],
            fail_silently=True,
        )
        return bool(sent)


class PasswordResetService:
    """Issues password reset links through configured delivery channels."""

    def __init__(
        self,
        repository: PasswordResetRepository,
        channels: Sequence[PasswordResetChannelProtocol],
        scheduler: PasswordResetTaskSchedulerProtocol,
    ) -> None:
        self._repository = repository
        self._channels = tuple(channels)
        self._scheduler = scheduler

    def is_available(self) -> bool:
        return is_password_reset_available()

    def request_reset(self, email: str) -> None:
        self._scheduler.submit(
            partial(
                self._deliver_reset_request,
                email=normalize_email(email),
                language=translation.get_language(),
            ),
        )

    def _deliver_reset_request(
        self,
        *,
        email: str,
        language: str | None,
    ) -> None:
        if not email:
            return
        with translation.override(language):
            channels = [
                channel for channel in self._channels if channel.is_configured()
            ]
            if not channels:
                return
            for user in self._repository.find_active_by_email(email):
                if not user.has_usable_password():
                    continue
                uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
                token = default_token_generator.make_token(user)
                reset_url = build_password_reset_url(
                    uidb64=uidb64,
                    token=token,
                )
                for channel in channels:
                    channel.send_reset_link(
                        email=user.email,
                        reset_url=reset_url,
                    )

    def apply_new_password(
        self,
        *,
        user_id: int,
        token: str,
        new_password: str,
    ) -> User | None:
        with transaction.atomic():
            user = self._repository.lock_by_id(user_id)
            if user is None or not default_token_generator.check_token(
                user,
                token,
            ):
                return None
            user.set_password(new_password)
            user.save(update_fields=['password'])
            blacklist_user_refresh_tokens(user)
            return user


class PasswordResetRateLimiter:
    """Cache-backed rate limiter for password reset endpoints."""

    def consume_request(self, request: HttpRequest, email: str) -> bool:
        keys = self._cache_keys(
            'request',
            {
                'ip': get_client_ip(request),
                'email': normalize_email(email),
            },
        )
        return self._consume(keys)

    def consume_confirm(self, request: HttpRequest, uidb64: str) -> bool:
        keys = self._cache_keys(
            'confirm',
            {
                'ip': get_client_ip(request),
                'uid': uidb64,
            },
        )
        return self._consume(keys)

    def _cache_keys(
        self,
        scope: str,
        parts: dict[str, str | None],
    ) -> list[str]:
        keys: list[str] = []
        for name, value in parts.items():
            if not value:
                continue
            digest = hashlib.sha256(value.encode('utf-8')).hexdigest()
            keys.append(
                f'{constants.RESET_RATE_LIMIT_CACHE_KEY_PREFIX}:'
                f'{scope}:{name}:{digest}',
            )
        return keys

    def _consume(self, keys: list[str]) -> bool:
        if not keys:
            return True
        limit = self._failure_limit()
        timeout = self._window_seconds()
        return all(self._increment(key, timeout) <= limit for key in keys)

    @staticmethod
    def _increment(key: str, timeout: int) -> int:
        if cache.add(key, 1, timeout=timeout):
            return 1
        try:
            return int(cache.incr(key))
        except ValueError:
            if cache.add(key, 1, timeout=timeout):
                return 1
            return int(cache.incr(key))

    @staticmethod
    def _failure_limit() -> int:
        configured = getattr(
            settings,
            'AXES_FAILURE_LIMIT',
            constants.PASSWORD_RESET_FAILURE_LIMIT,
        )
        if isinstance(configured, int) and configured > 0:
            return configured
        return constants.PASSWORD_RESET_FAILURE_LIMIT

    @staticmethod
    def _window_seconds() -> int:
        configured = getattr(
            settings,
            'AXES_COOLOFF_TIME',
            constants.PASSWORD_RESET_COOLOFF_HOURS,
        )
        if isinstance(configured, timedelta):
            return max(int(configured.total_seconds()), 1)
        if isinstance(configured, (int, float)) and configured > 0:
            return max(int(timedelta(hours=configured).total_seconds()), 1)
        default_window = timedelta(
            hours=constants.PASSWORD_RESET_COOLOFF_HOURS,
        )
        return max(int(default_window.total_seconds()), 1)

"""Service layer for tracking and revoking user sessions."""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import structlog
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework_simplejwt import settings as jwt_settings
from rest_framework_simplejwt.exceptions import InvalidToken
from rest_framework_simplejwt.tokens import RefreshToken

from hasta_la_vista_money.constants import (
    JWT_SID_CLAIM,
    USER_SESSION_LAST_SEEN_THROTTLE_SECONDS,
    USER_SESSION_MAX_UA_LENGTH,
    USER_SESSION_RETENTION_DAYS,
)
from hasta_la_vista_money.core.client_ip import get_client_ip
from hasta_la_vista_money.users.models import User, UserSession
from hasta_la_vista_money.users.utils.user_agent import (
    normalize_client_ip,
    parse_user_agent,
)

if TYPE_CHECKING:
    from django.contrib.sessions.backends.base import SessionBase
    from django.http import HttpRequest

    from hasta_la_vista_money.notifications.models import Notification
    from hasta_la_vista_money.notifications.protocols import (
        NewLoginNotificationServiceProtocol,
    )
    from hasta_la_vista_money.users.repositories.user_session_repository import (  # noqa: E501
        UserSessionRepository,
    )

logger = structlog.get_logger(__name__)


class SessionCheckStatus(StrEnum):
    """Outcome of checking the current web session in middleware."""

    ACTIVE = 'active'
    REVOKED = 'revoked'
    SKIPPED = 'skipped'


@dataclass(frozen=True)
class UserSessionsOverview:
    """Active sessions and 30-day history of revoked sessions."""

    active: list[UserSession]
    recent_revoked: list[UserSession]


def _session_seen_cache_key(user_id: int, session_key: str) -> str:
    return f'user_session_seen:{user_id}:{session_key}'


def _get_session_store(session_key: str) -> SessionBase:
    engine = importlib.import_module(settings.SESSION_ENGINE)
    return cast('SessionBase', engine.SessionStore(session_key=session_key))


def _delete_django_session_keys(session_keys: list[str]) -> None:
    """Delete keys from the configured Django session backend."""
    for session_key in session_keys:
        if not session_key:
            continue
        try:
            store = _get_session_store(session_key)
            store.delete()
        except Exception:
            logger.exception(
                'user_session_backend_delete_failed',
                session_key_prefix=session_key[:8],
            )


def _is_django_session_alive(session_key: str) -> bool:
    if not session_key:
        return False
    store = _get_session_store(session_key)
    return bool(store.exists(session_key))


_DB_SESSION_ENGINES: frozenset[str] = frozenset(
    {
        'django.contrib.sessions.backends.db',
        'django.contrib.sessions.backends.cached_db',
    },
)


def _mark_keys_revoked_in_cache(
    user_id: int,
    session_keys: list[str],
) -> None:
    for key in session_keys:
        if not key:
            continue
        try:
            cache.delete(_session_seen_cache_key(user_id, key))
        except Exception:
            logger.exception(
                'user_session_seen_cache_delete_failed',
                user_id=user_id,
                session_key_prefix=key[:8],
            )


def _extract_request_metadata(
    request: HttpRequest,
) -> tuple[str, str, str, str, str | None, str]:
    raw_ua = request.META.get('HTTP_USER_AGENT', '')[
        :USER_SESSION_MAX_UA_LENGTH
    ]
    parsed = parse_user_agent(raw_ua)
    ip_address, ip_subnet = normalize_client_ip(get_client_ip(request))
    return (
        raw_ua,
        parsed.browser,
        parsed.os,
        parsed.device_label,
        ip_address,
        ip_subnet,
    )


class UserSessionService:
    """Manages active user sessions, lazy registration, and revocation."""

    def __init__(
        self,
        repository: UserSessionRepository,
        *,
        new_login_notification_service: (
            NewLoginNotificationServiceProtocol | None
        ) = None,
    ) -> None:
        self.repository = repository
        self.new_login_notification_service = new_login_notification_service

    def lock_user(self, user_id: int) -> User | None:
        return self.repository.lock_user(user_id)

    def register_web_session(
        self,
        request: HttpRequest,
        user: User,
        *,
        notify_new_login: bool = True,
    ) -> UserSession:
        if not request.session.session_key:
            request.session.save()
        session_key = request.session.session_key or ''
        raw_ua, browser, os_name, device_label, ip_address, ip_subnet = (
            _extract_request_metadata(request)
        )
        session = self.register_login_session(
            user=user,
            channel=UserSession.Channel.WEB,
            session_key=session_key,
            user_agent=raw_ua,
            browser=browser,
            os=os_name,
            device_label=device_label,
            ip_address=ip_address,
            ip_subnet=ip_subnet,
            notify_new_login=notify_new_login,
        )
        if session_key and session.revoked_at is None:
            uid = user.pk
            key = session_key

            def _cache_seen(
                user_id: int = uid,
                sess_key: str = key,
            ) -> None:
                try:
                    cache.set(
                        _session_seen_cache_key(user_id, sess_key),
                        1,
                        timeout=USER_SESSION_LAST_SEEN_THROTTLE_SECONDS,
                    )
                except Exception:
                    logger.exception(
                        'user_session_seen_cache_set_failed',
                        user_id=user_id,
                        session_key_prefix=sess_key[:8],
                    )

            transaction.on_commit(_cache_seen)
        return session

    def register_login_session(
        self,
        *,
        user: User,
        channel: str = UserSession.Channel.WEB,
        session_key: str = '',
        user_agent: str,
        browser: str,
        os: str,
        device_label: str,
        ip_address: str | None,
        ip_subnet: str,
        now: datetime | None = None,
        notify_new_login: bool = True,
    ) -> UserSession:
        current = now or timezone.now()
        with transaction.atomic():
            locked_user = self.repository.lock_user(user.pk) or user
            if channel == UserSession.Channel.WEB:
                session, created = self.repository.get_or_create_web_session(
                    user=locked_user,
                    session_key=session_key,
                    user_agent=user_agent,
                    browser=browser,
                    os=os,
                    device_label=device_label,
                    ip_address=ip_address,
                    ip_subnet=ip_subnet,
                    now=current,
                )
            else:
                session = self.repository.create(
                    user=locked_user,
                    channel=channel,
                    session_key=session_key,
                    user_agent=user_agent,
                    browser=browser,
                    os=os,
                    device_label=device_label,
                    ip_address=ip_address,
                    ip_subnet=ip_subnet,
                    now=current,
                )
                created = True
            if created:
                logger.info(
                    'user_session_created',
                    user_id=locked_user.pk,
                    sid=str(session.sid),
                    channel=session.channel,
                    ip_subnet=session.ip_subnet,
                )
                if notify_new_login:
                    self.notify_if_new_login_under_lock(
                        locked_user,
                        session,
                        now=current,
                    )
        return session

    def notify_if_new_login_under_lock(
        self,
        locked_user: User,
        session: UserSession,
        *,
        now: datetime,
    ) -> Notification | None:
        has_other = self.repository.has_other_sessions(
            locked_user.pk,
            exclude_session_id=session.pk,
        )
        first_login_at = locked_user.first_login_at
        has_login_history = first_login_at is not None or has_other
        if first_login_at is None:
            self.repository.set_user_first_login_at(
                locked_user.pk,
                first_login_at=now,
            )
            locked_user.first_login_at = now
        if not has_login_history:
            return None
        if self.new_login_notification_service is None:
            return None
        if has_other:
            since = now - timedelta(days=USER_SESSION_RETENTION_DAYS)
            has_match = self.repository.has_recent_matching_session(
                locked_user.pk,
                browser=session.browser,
                os=session.os,
                ip_subnet=session.ip_subnet,
                since=since,
                exclude_session_id=session.pk,
            )
            if has_match:
                return None
        try:
            return self.new_login_notification_service.notify_new_login(
                locked_user,
                session,
            )
        except Exception:
            logger.exception(
                'new_login_notification_failed',
                user_id=locked_user.pk,
                sid=str(session.sid),
            )
            return None

    def check_active_web_session(
        self,
        request: HttpRequest,
        user: User,
    ) -> SessionCheckStatus:
        session_key = request.session.session_key
        if not session_key:
            return SessionCheckStatus.SKIPPED

        seen_cache_key = _session_seen_cache_key(user.pk, session_key)
        existing = self.repository.get_web_by_session_key(session_key)
        if existing is None:
            return self._register_if_allowed(request, user)

        if existing.revoked_at is not None or existing.user_id != user.pk:
            return SessionCheckStatus.REVOKED

        self._touch_and_cache(
            existing.pk,
            existing.last_seen_at,
            seen_cache_key,
        )
        return SessionCheckStatus.ACTIVE

    def _register_if_allowed(
        self,
        request: HttpRequest,
        user: User,
    ) -> SessionCheckStatus:
        with transaction.atomic():
            locked_user = self.repository.lock_user(user.pk)
            if locked_user is None or locked_user.sessions_valid_after:
                return SessionCheckStatus.REVOKED
            created = self.register_web_session(
                request,
                locked_user,
                notify_new_login=False,
            )
            if created.revoked_at is not None or created.user_id != user.pk:
                return SessionCheckStatus.REVOKED
            return SessionCheckStatus.ACTIVE

    def rotate_web_session_key(
        self,
        request: HttpRequest,
        user: User,
        *,
        old_session_key: str,
        new_session_key: str,
    ) -> bool:
        if not new_session_key or old_session_key == new_session_key:
            return True
        now = timezone.now()
        with transaction.atomic():
            locked_user = self.repository.lock_user(user.pk)
            if locked_user is None:
                return False
            outcome = self.repository.rotate_web_session_key(
                user_id=locked_user.pk,
                old_session_key=old_session_key,
                new_session_key=new_session_key,
                now=now,
            )
            if outcome == 'revoked':
                return False
            if outcome == 'missing':
                if locked_user.sessions_valid_after is not None:
                    return False
                self.register_web_session(
                    request,
                    locked_user,
                    notify_new_login=False,
                )
                self._schedule_old_session_key_delete(old_session_key)
                return True

            self._schedule_rotated_session_cleanup(
                locked_user.pk,
                old_session_key,
                new_session_key,
            )
        return True

    def _schedule_old_session_key_delete(self, old_session_key: str) -> None:
        if not old_session_key:
            return

        def _delete_old_key(old_key: str = old_session_key) -> None:
            _delete_django_session_keys([old_key])

        transaction.on_commit(_delete_old_key)

    def _schedule_rotated_session_cleanup(
        self,
        user_id: int,
        old_session_key: str,
        new_session_key: str,
    ) -> None:
        def _refresh_seen_cache(
            uid: int = user_id,
            old_key: str = old_session_key,
            new_key: str = new_session_key,
        ) -> None:
            if old_key:
                _delete_django_session_keys([old_key])
                try:
                    cache.delete(_session_seen_cache_key(uid, old_key))
                except Exception:
                    logger.exception(
                        'user_session_seen_cache_delete_failed',
                        user_id=uid,
                        session_key_prefix=old_key[:8],
                    )
            try:
                cache.set(
                    _session_seen_cache_key(uid, new_key),
                    1,
                    timeout=USER_SESSION_LAST_SEEN_THROTTLE_SECONDS,
                )
            except Exception:
                logger.exception(
                    'user_session_seen_cache_set_failed',
                    user_id=uid,
                    session_key_prefix=new_key[:8],
                )

        transaction.on_commit(_refresh_seen_cache)

    def _touch_and_cache(
        self,
        session_id: int,
        last_seen_at: datetime,
        seen_cache_key: str,
    ) -> None:
        try:
            if cache.get(seen_cache_key):
                return
        except Exception:
            logger.exception(
                'user_session_seen_cache_get_failed',
                session_id=session_id,
            )
        now = timezone.now()
        throttle = timedelta(seconds=USER_SESSION_LAST_SEEN_THROTTLE_SECONDS)
        if last_seen_at <= now - throttle:
            self.repository.touch_last_seen(
                session_id,
                now=now,
                threshold=now - throttle,
            )
        try:
            cache.set(
                seen_cache_key,
                1,
                timeout=USER_SESSION_LAST_SEEN_THROTTLE_SECONDS,
            )
        except Exception:
            logger.exception(
                'user_session_seen_cache_set_failed',
                session_id=session_id,
            )

    def _find_stale_web_session_snapshots(
        self,
        *,
        user_id: int | None,
        exclude_session_key: str,
        current_time: datetime,
    ) -> list[tuple[int, str, datetime]]:
        max_age = timedelta(seconds=settings.SESSION_COOKIE_AGE)
        candidates = list(
            self.repository.list_active_web_sessions(user_id=user_id),
        )
        filtered = [
            s
            for s in candidates
            if not (
                exclude_session_key and s.session_key == exclude_session_key
            )
        ]
        if not filtered:
            return []

        use_db_check = settings.SESSION_ENGINE in _DB_SESSION_ENGINES
        alive_db_keys = (
            self.repository.alive_db_session_keys(
                [s.session_key for s in filtered if s.session_key],
                now=current_time,
            )
            if use_db_check
            else set()
        )
        return [
            (s.pk, s.session_key, s.last_seen_at)
            for s in filtered
            if s.last_seen_at < current_time - max_age
            or not s.session_key
            or (
                s.session_key not in alive_db_keys
                if use_db_check
                else not _is_django_session_alive(s.session_key)
            )
        ]

    def expire_stale_web_sessions(
        self,
        *,
        user_id: int | None = None,
        exclude_session_key: str = '',
        now: datetime | None = None,
    ) -> int:
        current_time = now or timezone.now()
        snapshots = self._find_stale_web_session_snapshots(
            user_id=user_id,
            exclude_session_key=exclude_session_key,
            current_time=current_time,
        )
        if not snapshots:
            return 0

        with transaction.atomic():
            locked = self.repository.lock_active_matching_snapshots(snapshots)
            if not locked:
                return 0
            self.repository.bulk_mark_revoked(
                locked,
                now=current_time,
                reason=UserSession.RevokedReason.EXPIRED,
            )
            expired_by_user: dict[int, list[str]] = {}
            for session in locked:
                if session.session_key:
                    expired_by_user.setdefault(session.user_id, []).append(
                        session.session_key,
                    )

            def _evict_expired_cache(
                mapping: dict[int, list[str]] = expired_by_user,
            ) -> None:
                for uid, keys in mapping.items():
                    _mark_keys_revoked_in_cache(uid, keys)

            transaction.on_commit(_evict_expired_cache)

        return len(locked)

    def _find_stale_api_session_snapshots(
        self,
        *,
        user_id: int | None,
        current_time: datetime,
    ) -> list[tuple[int, str, datetime]]:
        candidates = list(
            self.repository.list_active_api_sessions(user_id=user_id),
        )
        if not candidates:
            return []
        access_lifetime = jwt_settings.api_settings.ACCESS_TOKEN_LIFETIME
        refresh_lifetime = jwt_settings.api_settings.REFRESH_TOKEN_LIFETIME
        access_grace = timedelta(
            seconds=USER_SESSION_LAST_SEEN_THROTTLE_SECONDS,
        )
        jtis = [s.refresh_jti for s in candidates if s.refresh_jti]
        token_states = self.repository.get_outstanding_token_states(jtis)

        stale: list[tuple[int, str, datetime]] = []
        for session in candidates:
            if not session.refresh_jti:
                if session.last_seen_at + refresh_lifetime <= current_time:
                    stale.append(
                        (
                            session.pk,
                            session.refresh_jti,
                            session.last_seen_at,
                        ),
                    )
                continue
            access_expired = (
                session.last_seen_at + access_lifetime + access_grace
                <= current_time
            )
            if not access_expired:
                continue
            state = token_states.get(session.refresh_jti)
            if state is None:
                refresh_expired = True
            else:
                expires_at, is_blacklisted = state
                refresh_expired = is_blacklisted or expires_at <= current_time
            if refresh_expired:
                stale.append(
                    (session.pk, session.refresh_jti, session.last_seen_at),
                )
        return stale

    def expire_stale_api_sessions(
        self,
        *,
        user_id: int | None = None,
        now: datetime | None = None,
    ) -> int:
        current_time = now or timezone.now()
        snapshots = self._find_stale_api_session_snapshots(
            user_id=user_id,
            current_time=current_time,
        )
        if not snapshots:
            return 0
        with transaction.atomic():
            locked = self.repository.lock_active_api_matching_snapshots(
                snapshots,
            )
            if not locked:
                return 0
            self.repository.bulk_mark_revoked(
                locked,
                now=current_time,
                reason=UserSession.RevokedReason.EXPIRED,
            )
        return len(locked)

    def list_sessions_for_user(
        self,
        user: User,
        *,
        current_session_key: str = '',
        now: datetime | None = None,
    ) -> UserSessionsOverview:
        current_time = now or timezone.now()
        self.expire_stale_web_sessions(
            user_id=user.pk,
            exclude_session_key=current_session_key,
            now=current_time,
        )
        self.expire_stale_api_sessions(
            user_id=user.pk,
            now=current_time,
        )
        since = current_time - timedelta(days=USER_SESSION_RETENTION_DAYS)
        active = list(self.repository.list_active_for_user(user.pk))
        recent_revoked = list(
            self.repository.list_recent_revoked_for_user(user.pk, since=since),
        )
        return UserSessionsOverview(
            active=active,
            recent_revoked=recent_revoked,
        )

    def issue_api_session_tokens(
        self,
        request: HttpRequest,
        user_id: int,
        verified_password: str,
    ) -> tuple[UserSession, str, str] | None:
        now = timezone.now()
        raw_ua, browser, os_name, device_label, ip_address, ip_subnet = (
            _extract_request_metadata(request)
        )
        with transaction.atomic():
            locked_user = self.repository.lock_user(user_id)
            if locked_user is None or locked_user.password != verified_password:
                return None
            session = self.repository.create(
                user=locked_user,
                channel=UserSession.Channel.API,
                session_key='',
                user_agent=raw_ua,
                browser=browser,
                os=os_name,
                device_label=device_label,
                ip_address=ip_address,
                ip_subnet=ip_subnet,
                now=now,
            )
            refresh = RefreshToken.for_user(locked_user)
            refresh[JWT_SID_CLAIM] = str(session.sid)
            self.repository.bind_refresh_jti(
                session.pk,
                str(refresh['jti']),
                raw_token=str(refresh),
            )
            self.notify_if_new_login_under_lock(
                locked_user,
                session,
                now=now,
            )
        logger.info(
            'user_session_created',
            user_id=locked_user.pk,
            sid=str(session.sid),
            channel=session.channel,
            ip_subnet=ip_subnet,
        )
        return session, str(refresh.access_token), str(refresh)

    @staticmethod
    def _parse_int_claim(value: object) -> int:
        if not value:
            raise InvalidToken(str(_('Сессия завершена.')))
        try:
            return int(str(value))
        except (ValueError, TypeError) as exc:
            raise InvalidToken(str(_('Сессия завершена.'))) from exc

    @staticmethod
    def _check_legacy_refresh_cutoff(
        locked_user: User,
        payload: dict[str, Any],
    ) -> None:
        if locked_user.tokens_valid_after is None:
            return
        iat = payload.get('iat')
        if iat is None:
            raise InvalidToken(str(_('Сессия завершена.')))
        try:
            iat_ts = float(iat)
        except (ValueError, TypeError) as exc:
            raise InvalidToken(str(_('Сессия завершена.'))) from exc
        if iat_ts < locked_user.tokens_valid_after.timestamp():
            raise InvalidToken(str(_('Сессия завершена.')))

    def lock_and_validate_refresh(
        self,
        payload: dict[str, Any],
    ) -> tuple[User, UserSession | None]:
        user_pk = self._parse_int_claim(
            payload.get(jwt_settings.api_settings.USER_ID_CLAIM),
        )
        locked_user = self.repository.lock_user(user_pk)
        if locked_user is None:
            raise InvalidToken(str(_('Сессия завершена.')))

        jti = str(payload.get('jti') or '')
        if self.repository.is_refresh_jti_blacklisted(jti):
            raise InvalidToken(str(_('Сессия завершена.')))

        sid_raw = payload.get(JWT_SID_CLAIM)
        if sid_raw is not None:
            try:
                sid = UUID(str(sid_raw))
            except (ValueError, TypeError) as exc:
                raise InvalidToken(str(_('Сессия завершена.'))) from exc
            session = self.repository.lock_by_sid_for_user(locked_user.pk, sid)
            if session is None or session.revoked_at is not None:
                raise InvalidToken(str(_('Сессия завершена.')))
            return locked_user, session

        if not jwt_settings.api_settings.USER_AUTHENTICATION_RULE(locked_user):
            raise InvalidToken(str(_('Сессия завершена.')))
        self._check_legacy_refresh_cutoff(locked_user, payload)
        return locked_user, None

    def resolve_session_for_legacy_refresh(
        self,
        request: HttpRequest,
        user: User,
    ) -> UserSession:
        django_session = getattr(request, 'session', None)
        session_key = (
            getattr(django_session, 'session_key', None)
            if django_session is not None
            else None
        )
        if session_key:
            web_session = self.repository.get_web_by_session_key(
                str(session_key),
            )
            if (
                web_session is not None
                and web_session.user_id == user.pk
                and web_session.revoked_at is None
            ):
                return web_session
        now = timezone.now()
        raw_ua, browser, os_name, device_label, ip_address, ip_subnet = (
            _extract_request_metadata(request)
        )
        session = self.repository.create(
            user=user,
            channel=UserSession.Channel.API,
            session_key='',
            user_agent=raw_ua,
            browser=browser,
            os=os_name,
            device_label=device_label,
            ip_address=ip_address,
            ip_subnet=ip_subnet,
            now=now,
        )
        logger.info(
            'user_session_created',
            user_id=user.pk,
            sid=str(session.sid),
            channel=session.channel,
            ip_subnet=ip_subnet,
        )
        return session

    def bind_refresh_jti(
        self,
        session_id: int,
        refresh_jti: str,
        *,
        raw_token: str = '',
    ) -> None:
        self.repository.bind_refresh_jti(
            session_id,
            refresh_jti,
            raw_token=raw_token,
        )

    def touch_and_bind_refresh_jti(
        self,
        session_id: int,
        refresh_jti: str,
    ) -> None:
        now = timezone.now()
        throttle = timedelta(seconds=USER_SESSION_LAST_SEEN_THROTTLE_SECONDS)
        self.repository.touch_and_bind_refresh_jti(
            session_id,
            refresh_jti,
            now=now,
            threshold=now - throttle,
        )

    def has_session_by_sid(self, user: User, sid: UUID) -> bool:
        return self.repository.exists_by_sid_for_user(user.pk, sid)

    def revoke_session_by_sid(
        self,
        user: User,
        sid: UUID,
        *,
        current_session_key: str,
    ) -> bool:
        revoked_key = ''
        revoked_sid = str(sid)
        with transaction.atomic():
            session = self.repository.lock_by_sid_for_user(user.pk, sid)
            if session is None or session.revoked_at is not None:
                return False
            if (
                current_session_key
                and session.session_key
                and session.session_key == current_session_key
            ):
                return False
            self.repository.bulk_mark_revoked(
                [session],
                now=timezone.now(),
                reason=UserSession.RevokedReason.REVOKED_BY_USER,
            )
            if session.refresh_jti:
                self.repository.blacklist_refresh_jtis(
                    user.pk,
                    [session.refresh_jti],
                )
            revoked_key = session.session_key
            revoked_sid = str(session.sid)

            def _cleanup_revoked_key(
                key: str = revoked_key,
                uid: int = user.pk,
            ) -> None:
                if key:
                    _delete_django_session_keys([key])
                    _mark_keys_revoked_in_cache(uid, [key])

            transaction.on_commit(_cleanup_revoked_key)

        logger.info(
            'user_session_revoked',
            user_id=user.pk,
            sid=revoked_sid,
            reason=UserSession.RevokedReason.REVOKED_BY_USER,
        )
        return True

    def revoke_all_other_sessions(
        self,
        user: User,
        *,
        current_session_key: str,
        reason: str = UserSession.RevokedReason.REVOKED_ALL,
    ) -> int:
        now = timezone.now()
        with transaction.atomic():
            locked_user = self.repository.lock_user(user.pk)
            if locked_user is None:
                return 0
            locked_user_id = locked_user.pk
            sessions = self.repository.lock_other_active_for_user(
                locked_user_id,
                exclude_session_key=current_session_key,
            )
            keys_to_delete = [s.session_key for s in sessions if s.session_key]
            self.repository.bulk_mark_revoked(
                sessions,
                now=now,
                reason=reason,
            )
            exclude_jti = ''
            exclude_sid = ''
            if current_session_key:
                current_session = self.repository.get_web_by_session_key(
                    current_session_key,
                )
                if (
                    current_session is not None
                    and current_session.user_id == locked_user_id
                    and current_session.revoked_at is None
                ):
                    exclude_jti = current_session.refresh_jti
                    exclude_sid = str(current_session.sid)
            self.repository.blacklist_user_refresh_tokens_except(
                locked_user_id,
                exclude_jti=exclude_jti,
                exclude_sid=exclude_sid,
            )
            if reason == UserSession.RevokedReason.REVOKED_ALL:
                self.repository.set_user_sessions_valid_after(
                    locked_user_id,
                    valid_after=now,
                )
            self.repository.set_user_tokens_valid_after(
                locked_user_id,
                valid_after=now,
            )

            def _cleanup_revoked_keys(
                keys: list[str] = keys_to_delete,
                uid: int = locked_user_id,
            ) -> None:
                _delete_django_session_keys(keys)
                _mark_keys_revoked_in_cache(uid, keys)

            transaction.on_commit(_cleanup_revoked_keys)

        if reason == UserSession.RevokedReason.REVOKED_ALL:
            user.sessions_valid_after = now
        user.tokens_valid_after = now
        logger.info(
            'user_sessions_revoked_all_others',
            user_id=user.pk,
            revoked_count=len(sessions),
            reason=reason,
        )
        return len(sessions)

    def revoke_current_session_on_logout(
        self,
        request: HttpRequest,
    ) -> bool:
        user = getattr(request, 'user', None)
        session_key = getattr(request.session, 'session_key', None)
        if not isinstance(user, User) or not session_key:
            return False

        user_id = user.pk
        session_key_str = str(session_key)
        revoked_sid: str | None = None
        with transaction.atomic():
            session = self.repository.lock_active_by_session_key(
                user_id,
                session_key_str,
            )
            if session is None:
                return False
            self.repository.bulk_mark_revoked(
                [session],
                now=timezone.now(),
                reason=UserSession.RevokedReason.LOGOUT,
            )
            if session.refresh_jti:
                self.repository.blacklist_refresh_jtis(
                    user_id,
                    [session.refresh_jti],
                )
            revoked_sid = str(session.sid)

            def _cleanup_logout_cache(
                key: str = session_key_str,
                uid: int = user_id,
            ) -> None:
                _mark_keys_revoked_in_cache(uid, [key])

            transaction.on_commit(_cleanup_logout_cache)

        logger.info(
            'user_session_logout',
            user_id=user_id,
            sid=revoked_sid,
            reason=UserSession.RevokedReason.LOGOUT,
        )
        return True

    def cleanup_expired_sessions(
        self,
        now: datetime | None = None,
    ) -> int:
        current_time = now or timezone.now()
        self.expire_stale_web_sessions(now=current_time)
        self.expire_stale_api_sessions(now=current_time)
        cutoff = current_time - timedelta(days=USER_SESSION_RETENTION_DAYS)
        deleted = self.repository.delete_revoked_before(cutoff)
        logger.info(
            'user_sessions_cleanup_completed',
            deleted=deleted,
            cutoff=cutoff.isoformat(),
        )
        return deleted

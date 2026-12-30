"""Repository for UserSession ORM queries."""

from __future__ import annotations

from typing import TYPE_CHECKING

import jwt
from django.contrib.sessions.models import Session
from django.db import IntegrityError, transaction
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)

from hasta_la_vista_money.constants import JWT_SID_CLAIM
from hasta_la_vista_money.users.models import User, UserSession

if TYPE_CHECKING:
    from datetime import datetime
    from uuid import UUID

    from django.db.models import QuerySet


def _token_matches_sid(raw_token: str, expected_sid: str) -> bool:
    if not expected_sid or not raw_token:
        return False
    try:
        payload = jwt.decode(raw_token, options={'verify_signature': False})
    except jwt.PyJWTError:
        return False
    return str(payload.get(JWT_SID_CLAIM) or '') == expected_sid


class UserSessionRepository:
    """Database access layer for user sessions."""

    def create(
        self,
        *,
        user: User,
        channel: str,
        session_key: str,
        user_agent: str,
        browser: str,
        os: str,
        device_label: str,
        ip_address: str | None,
        ip_subnet: str,
        now: datetime,
    ) -> UserSession:
        return UserSession.objects.create(
            user=user,
            channel=channel,
            session_key=session_key,
            user_agent=user_agent,
            browser=browser,
            os=os,
            device_label=device_label,
            ip_address=ip_address,
            ip_subnet=ip_subnet,
            created_at=now,
            last_seen_at=now,
        )

    def get_or_create_web_session(
        self,
        *,
        user: User,
        session_key: str,
        user_agent: str,
        browser: str,
        os: str,
        device_label: str,
        ip_address: str | None,
        ip_subnet: str,
        now: datetime,
    ) -> tuple[UserSession, bool]:
        existing = self.get_web_by_session_key(session_key)
        if existing is not None:
            return existing, False
        try:
            with transaction.atomic():
                session = UserSession.objects.create(
                    user=user,
                    channel=UserSession.Channel.WEB,
                    session_key=session_key,
                    user_agent=user_agent,
                    browser=browser,
                    os=os,
                    device_label=device_label,
                    ip_address=ip_address,
                    ip_subnet=ip_subnet,
                    created_at=now,
                    last_seen_at=now,
                )
        except IntegrityError:
            existing = self.get_web_by_session_key(session_key)
            if existing is None:
                raise
            return existing, False
        return session, True

    def get_web_by_session_key(self, session_key: str) -> UserSession | None:
        if not session_key:
            return None
        return (
            UserSession.objects.filter(
                channel=UserSession.Channel.WEB,
                session_key=session_key,
            )
            .order_by('-id')
            .first()
        )

    def list_active_for_user(self, user_id: int) -> QuerySet[UserSession]:
        return UserSession.objects.filter(
            user_id=user_id,
            revoked_at__isnull=True,
        ).order_by('-last_seen_at', '-id')

    def has_other_sessions(
        self,
        user_id: int,
        *,
        exclude_session_id: int,
    ) -> bool:
        return (
            UserSession.objects.filter(user_id=user_id)
            .exclude(pk=exclude_session_id)
            .exists()
        )

    def has_recent_matching_session(
        self,
        user_id: int,
        *,
        browser: str,
        os: str,
        ip_subnet: str,
        since: datetime,
        exclude_session_id: int,
    ) -> bool:
        return (
            UserSession.objects.filter(
                user_id=user_id,
                browser=browser,
                os=os,
                ip_subnet=ip_subnet,
                created_at__gte=since,
                last_seen_at__gte=since,
            )
            .exclude(pk=exclude_session_id)
            .exists()
        )

    def list_active_web_sessions(
        self,
        *,
        user_id: int | None = None,
    ) -> QuerySet[UserSession]:
        queryset = UserSession.objects.filter(
            channel=UserSession.Channel.WEB,
            revoked_at__isnull=True,
        )
        if user_id is not None:
            queryset = queryset.filter(user_id=user_id)
        return queryset.order_by('pk')

    def list_active_api_sessions(
        self,
        *,
        user_id: int | None = None,
    ) -> QuerySet[UserSession]:
        queryset = UserSession.objects.filter(
            channel=UserSession.Channel.API,
            revoked_at__isnull=True,
        )
        if user_id is not None:
            queryset = queryset.filter(user_id=user_id)
        return queryset.order_by('pk')

    def list_recent_revoked_for_user(
        self,
        user_id: int,
        since: datetime,
    ) -> QuerySet[UserSession]:
        return UserSession.objects.filter(
            user_id=user_id,
            revoked_at__isnull=False,
            revoked_at__gte=since,
        ).order_by('-revoked_at', '-id')

    def exists_by_sid_for_user(
        self,
        user_id: int,
        sid: UUID,
    ) -> bool:
        return UserSession.objects.filter(user_id=user_id, sid=sid).exists()

    def lock_by_sid_for_user(
        self,
        user_id: int,
        sid: UUID,
    ) -> UserSession | None:
        return (
            UserSession.objects.select_for_update(of=('self',))
            .filter(user_id=user_id, sid=sid)
            .order_by('pk')
            .first()
        )

    def lock_other_active_for_user(
        self,
        user_id: int,
        *,
        exclude_session_key: str,
    ) -> list[UserSession]:
        queryset = (
            UserSession.objects.select_for_update(of=('self',))
            .filter(user_id=user_id, revoked_at__isnull=True)
            .order_by('pk')
        )
        if exclude_session_key:
            queryset = queryset.exclude(session_key=exclude_session_key)
        return list(queryset)

    def lock_active_by_session_key(
        self,
        user_id: int,
        session_key: str,
    ) -> UserSession | None:
        return (
            UserSession.objects.select_for_update(of=('self',))
            .filter(
                user_id=user_id,
                session_key=session_key,
                revoked_at__isnull=True,
            )
            .order_by('pk')
            .first()
        )

    def lock_active_matching_snapshots(
        self,
        snapshots: list[tuple[int, str, datetime]],
    ) -> list[UserSession]:
        if not snapshots:
            return []
        expected = {
            pk: (session_key, last_seen_at)
            for pk, session_key, last_seen_at in snapshots
        }
        locked = list(
            UserSession.objects.select_for_update(of=('self',))
            .filter(pk__in=expected.keys(), revoked_at__isnull=True)
            .order_by('pk'),
        )
        return [
            session
            for session in locked
            if (session.session_key, session.last_seen_at)
            == expected[session.pk]
        ]

    def lock_active_api_matching_snapshots(
        self,
        snapshots: list[tuple[int, str, datetime]],
    ) -> list[UserSession]:
        if not snapshots:
            return []
        expected = {
            pk: (refresh_jti, last_seen_at)
            for pk, refresh_jti, last_seen_at in snapshots
        }
        locked = list(
            UserSession.objects.select_for_update(of=('self',))
            .filter(
                pk__in=expected.keys(),
                channel=UserSession.Channel.API,
                revoked_at__isnull=True,
            )
            .order_by('pk'),
        )
        return [
            session
            for session in locked
            if (session.refresh_jti, session.last_seen_at)
            == expected[session.pk]
        ]

    def get_outstanding_token_states(
        self,
        jtis: list[str],
    ) -> dict[str, tuple[datetime, bool]]:
        cleaned = [jti for jti in jtis if jti]
        if not cleaned:
            return {}
        rows = OutstandingToken.objects.filter(
            jti__in=cleaned,
        ).values_list('jti', 'expires_at', 'blacklistedtoken__id')
        return {
            jti: (expires_at, blacklisted_id is not None)
            for jti, expires_at, blacklisted_id in rows
        }

    def bulk_mark_revoked(
        self,
        sessions: list[UserSession],
        *,
        now: datetime,
        reason: str,
    ) -> None:
        if not sessions:
            return
        for session in sessions:
            session.revoked_at = now
            session.revoked_reason = reason
        UserSession.objects.bulk_update(
            sessions,
            ['revoked_at', 'revoked_reason'],
        )

    def lock_user(self, user_id: int) -> User | None:
        return (
            User.objects.select_for_update(of=('self',))
            .order_by('pk')
            .filter(pk=user_id)
            .first()
        )

    def alive_db_session_keys(
        self,
        session_keys: list[str],
        *,
        now: datetime,
    ) -> set[str]:
        if not session_keys:
            return set()
        return set(
            Session.objects.filter(
                session_key__in=session_keys,
                expire_date__gt=now,
            ).values_list('session_key', flat=True),
        )

    def set_user_sessions_valid_after(
        self,
        user_id: int,
        *,
        valid_after: datetime,
    ) -> None:
        User.objects.filter(pk=user_id).update(
            sessions_valid_after=valid_after,
        )

    def set_user_tokens_valid_after(
        self,
        user_id: int,
        *,
        valid_after: datetime,
    ) -> None:
        User.objects.filter(pk=user_id).update(
            tokens_valid_after=valid_after,
        )

    def set_user_first_login_at(
        self,
        user_id: int,
        *,
        first_login_at: datetime,
    ) -> None:
        User.objects.filter(pk=user_id).update(
            first_login_at=first_login_at,
        )

    def is_refresh_jti_blacklisted(self, jti: str) -> bool:
        if not jti:
            return True
        return BlacklistedToken.objects.filter(token__jti=jti).exists()

    def bind_refresh_jti(
        self,
        session_id: int,
        refresh_jti: str,
        *,
        raw_token: str = '',
    ) -> None:
        if not refresh_jti:
            return
        UserSession.objects.filter(pk=session_id).update(
            refresh_jti=refresh_jti,
        )
        if raw_token:
            OutstandingToken.objects.filter(jti=refresh_jti).update(
                token=raw_token,
            )

    def touch_and_bind_refresh_jti(
        self,
        session_id: int,
        refresh_jti: str,
        *,
        now: datetime,
        threshold: datetime,
    ) -> None:
        updated = UserSession.objects.filter(
            pk=session_id,
            revoked_at__isnull=True,
            last_seen_at__lte=threshold,
        ).update(
            refresh_jti=refresh_jti,
            last_seen_at=now,
        )
        if not updated and refresh_jti:
            UserSession.objects.filter(
                pk=session_id,
                revoked_at__isnull=True,
            ).update(refresh_jti=refresh_jti)

    def blacklist_refresh_jtis(self, user_id: int, jtis: list[str]) -> None:
        cleaned = [jti for jti in jtis if jti]
        if not cleaned:
            return
        token_ids = list(
            OutstandingToken.objects.filter(
                user_id=user_id,
                jti__in=cleaned,
                blacklistedtoken__isnull=True,
            ).values_list('pk', flat=True),
        )
        if not token_ids:
            return
        BlacklistedToken.objects.bulk_create(
            [BlacklistedToken(token_id=token_id) for token_id in token_ids],
            ignore_conflicts=True,
        )

    def blacklist_user_refresh_tokens_except(
        self,
        user_id: int,
        *,
        exclude_jti: str = '',
        exclude_sid: str = '',
    ) -> None:
        queryset = OutstandingToken.objects.filter(
            user_id=user_id,
            blacklistedtoken__isnull=True,
        )
        if exclude_jti:
            queryset = queryset.exclude(jti=exclude_jti)
        if exclude_sid:
            token_ids = [
                token_id
                for token_id, raw_token in queryset.values_list('pk', 'token')
                if not _token_matches_sid(raw_token, exclude_sid)
            ]
        else:
            token_ids = list(queryset.values_list('pk', flat=True))
        if not token_ids:
            return
        BlacklistedToken.objects.bulk_create(
            [BlacklistedToken(token_id=token_id) for token_id in token_ids],
            ignore_conflicts=True,
        )

    def rotate_web_session_key(
        self,
        *,
        user_id: int,
        old_session_key: str,
        new_session_key: str,
        now: datetime,
    ) -> str:
        if not old_session_key or not new_session_key:
            return 'missing'
        session = (
            UserSession.objects.select_for_update(of=('self',))
            .filter(
                channel=UserSession.Channel.WEB,
                session_key=old_session_key,
            )
            .order_by('pk')
            .first()
        )
        if session is None:
            return 'missing'
        if session.revoked_at is not None or session.user_id != user_id:
            return 'revoked'
        session.session_key = new_session_key
        session.last_seen_at = now
        session.save(update_fields=['session_key', 'last_seen_at'])
        return 'rotated'

    def touch_last_seen(
        self,
        session_id: int,
        *,
        now: datetime,
        threshold: datetime,
    ) -> int:
        return UserSession.objects.filter(
            pk=session_id,
            revoked_at__isnull=True,
            last_seen_at__lte=threshold,
        ).update(last_seen_at=now)

    def delete_revoked_before(self, cutoff: datetime) -> int:
        deleted, _ = UserSession.objects.filter(
            revoked_at__isnull=False,
            revoked_at__lt=cutoff,
        ).delete()
        return deleted

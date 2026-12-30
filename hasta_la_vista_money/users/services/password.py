"""User password service.

This module provides services for managing user passwords.
"""

from typing import Any

from django.contrib.auth import (
    HASH_SESSION_KEY,
    logout,
    update_session_auth_hash,
)
from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)

from hasta_la_vista_money.users.models import User, UserSession
from hasta_la_vista_money.users.services.user_session import (
    _delete_django_session_keys,
)


def blacklist_user_refresh_tokens(user: User) -> None:
    """Revoke all outstanding refresh tokens of the user."""
    token_ids = list(
        OutstandingToken.objects.filter(
            user=user,
            blacklistedtoken__isnull=True,
        ).values_list('pk', flat=True),
    )
    if not token_ids:
        return
    BlacklistedToken.objects.bulk_create(
        [BlacklistedToken(token_id=token_id) for token_id in token_ids],
        ignore_conflicts=True,
    )


def _create_rotated_session(
    request: HttpRequest,
    auth_hash: str,
) -> str:
    """Create a new session with updated auth hash without deleting the old."""
    session = request.session
    session[HASH_SESSION_KEY] = auth_hash
    session.create()
    return session.session_key or ''


def _lock_user(user_id: int) -> User | None:
    return (
        User.objects.select_for_update(of=('self',))
        .order_by('pk')
        .filter(pk=user_id)
        .first()
    )


def _is_web_session_revoked(user_id: int, session_key: str) -> bool:
    session = (
        UserSession.objects.select_for_update(of=('self',))
        .filter(
            channel=UserSession.Channel.WEB,
            session_key=session_key,
        )
        .order_by('pk')
        .first()
    )
    return session is not None and (
        session.revoked_at is not None or session.user_id != user_id
    )


def _apply_password_update(
    form: Any,
    password: str,
    *,
    expected_password: str,
) -> User | None:
    """Lock user, persist password hash if unchanged, and blacklist tokens."""
    user = _lock_user(form.user.pk)
    if user is None or user.password != expected_password:
        return None
    user.password = password
    now = timezone.now()
    user.tokens_valid_after = now
    user.save(update_fields=['password', 'tokens_valid_after'])
    form.user = user
    blacklist_user_refresh_tokens(user)
    return user


def _cleanup_new_session(old_session_key: str, new_session_key: str) -> None:
    if new_session_key and new_session_key != old_session_key:
        _delete_django_session_keys([new_session_key])


def _apply_password_with_session_service(
    form: Any,
    request: HttpRequest,
    session_service: Any,
    *,
    new_password: str,
    original_password: str,
    old_session_key: str,
    new_session_key: str,
) -> tuple[bool, bool]:
    """Run locked password update and session rotation inside a transaction.

    Returns ``(user_missing, should_logout)``.
    """
    locked_user = _lock_user(form.user.pk)
    if locked_user is None:
        return True, False
    if locked_user.password != original_password or _is_web_session_revoked(
        locked_user.pk,
        old_session_key,
    ):
        return False, True

    if new_session_key and new_session_key != old_session_key:
        if not session_service.rotate_web_session_key(
            request,
            locked_user,
            old_session_key=old_session_key,
            new_session_key=new_session_key,
        ):
            return False, True
        active_key = new_session_key
    else:
        active_key = old_session_key

    locked_user.password = new_password
    locked_user.save(update_fields=['password'])
    form.user = locked_user
    session_service.revoke_all_other_sessions(
        locked_user,
        current_session_key=active_key,
        reason=UserSession.RevokedReason.PASSWORD_CHANGED,
    )
    return False, False


def set_user_password(form: Any, request: HttpRequest) -> bool:
    """Set user password, update session and revoke refresh tokens.

    Computes the new auth hash and creates the rotated session before entering
    ``transaction.atomic()`` so password update and ``UserSession`` rotation
    commit atomically with zero session-store calls inside the transaction.

    Args:
        form: Validated password change form.
        request: HTTP request object.

    Returns:
        ``True`` if the password was updated, ``False`` if aborted because the
        user disappeared, the password changed concurrently, or the current
        session was revoked.
    """
    old_session_key = request.session.session_key or ''
    container = getattr(request, 'container', None)
    session_service = (
        container.users.user_session_service()
        if container is not None
        else None
    )

    original_password = str(form.user.password)
    candidate_user: User = form.save(commit=False)
    if session_service is None or not old_session_key:
        with transaction.atomic():
            user = _apply_password_update(
                form,
                candidate_user.password,
                expected_password=original_password,
            )
        if user is None:
            logout(request)
            return False
        update_session_auth_hash(request=request, user=user)
        return True

    new_auth_hash = candidate_user.get_session_auth_hash()
    new_session_key = _create_rotated_session(request, new_auth_hash)

    try:
        with transaction.atomic():
            user_missing, should_logout = _apply_password_with_session_service(
                form,
                request,
                session_service,
                new_password=candidate_user.password,
                original_password=original_password,
                old_session_key=old_session_key,
                new_session_key=new_session_key,
            )
    except Exception:
        _cleanup_new_session(old_session_key, new_session_key)
        raise

    if user_missing or should_logout:
        _cleanup_new_session(old_session_key, new_session_key)
        logout(request)
        return False

    return True

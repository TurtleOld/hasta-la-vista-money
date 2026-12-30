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


def _apply_password_update(
    form: Any,
    password: str,
    *,
    blacklist_all: bool = True,
) -> User | None:
    """Lock user, persist password hash, and optionally blacklist tokens."""
    user = (
        User.objects.select_for_update(of=('self',))
        .order_by('pk')
        .filter(pk=form.user.pk)
        .first()
    )
    if user is None:
        return None
    user.password = password
    update_fields = ['password']
    if blacklist_all:
        now = timezone.now()
        user.tokens_valid_after = now
        update_fields.append('tokens_valid_after')
    user.save(update_fields=update_fields)
    form.user = user
    if blacklist_all:
        blacklist_user_refresh_tokens(user)
    return user


def _cleanup_new_session(old_session_key: str, new_session_key: str) -> None:
    if new_session_key and new_session_key != old_session_key:
        _delete_django_session_keys([new_session_key])


def set_user_password(form: Any, request: HttpRequest) -> None:
    """Set user password, update session and revoke refresh tokens.

    Computes the new auth hash and creates the rotated session before entering
    ``transaction.atomic()`` so password update and ``UserSession`` rotation
    commit atomically with zero session-store calls inside the transaction.

    Args:
        form: Validated password change form.
        request: HTTP request object.
    """
    old_session_key = request.session.session_key or ''
    container = getattr(request, 'container', None)
    session_service = (
        container.users.user_session_service()
        if container is not None
        else None
    )

    candidate_user: User = form.save(commit=False)
    if session_service is None or not old_session_key:
        with transaction.atomic():
            user = _apply_password_update(form, candidate_user.password)
        if user is not None:
            update_session_auth_hash(request=request, user=user)
        return

    new_auth_hash = candidate_user.get_session_auth_hash()
    new_session_key = _create_rotated_session(request, new_auth_hash)
    should_logout = False
    user_missing = False

    try:
        with transaction.atomic():
            user = _apply_password_update(
                form,
                candidate_user.password,
                blacklist_all=False,
            )
            if user is None:
                user_missing = True
            else:
                if new_session_key and new_session_key != old_session_key:
                    should_logout = not session_service.rotate_web_session_key(
                        request,
                        user,
                        old_session_key=old_session_key,
                        new_session_key=new_session_key,
                    )
                    active_key = '' if should_logout else new_session_key
                else:
                    active_key = old_session_key
                session_service.revoke_all_other_sessions(
                    user,
                    current_session_key=active_key,
                    reason=UserSession.RevokedReason.PASSWORD_CHANGED,
                )
    except Exception:
        _cleanup_new_session(old_session_key, new_session_key)
        raise

    if user_missing:
        _cleanup_new_session(old_session_key, new_session_key)
        return

    if should_logout:
        logout(request)

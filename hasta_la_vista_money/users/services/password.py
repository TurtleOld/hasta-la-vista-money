"""User password service.

This module provides services for managing user passwords.
"""

from typing import Any

from django.contrib.auth import update_session_auth_hash
from django.db import transaction
from django.http import HttpRequest
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)

from hasta_la_vista_money.users.models import User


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


def set_user_password(form: Any, request: HttpRequest) -> None:
    """Set user password, update session and revoke refresh tokens.

    Args:
        form: Validated password change form.
        request: HTTP request object.
    """
    with transaction.atomic():
        user = (
            User.objects.select_for_update(of=('self',))
            .order_by('pk')
            .filter(pk=form.user.pk)
            .first()
        )
        if user is None:
            return
        form.user = user
        form.save()
        blacklist_user_refresh_tokens(user)
    update_session_auth_hash(request=request, user=user)

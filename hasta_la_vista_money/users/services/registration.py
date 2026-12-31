"""User registration service.

This module provides services for user registration.
"""

from hasta_la_vista_money.users.forms import (
    RegisterByInviteForm,
    RegisterUserForm,
)
from hasta_la_vista_money.users.models import User


def register_user(form: RegisterUserForm) -> User:
    """Register new user.

    Args:
        form: Validated registration form.

    Returns:
        Created User instance with superuser and staff flags set.
    """
    user = form.save(commit=False)
    user.is_superuser = True
    user.is_staff = True
    user.save()
    form.save_m2m()
    return user


def register_invited_user(form: RegisterByInviteForm) -> User:
    """Register a new regular user who arrived via an invite link.

    Args:
        form: Validated invite registration form.

    Returns:
        Created User instance (non-superuser).
    """
    user = form.save(commit=False)
    user.is_superuser = False
    user.is_staff = False
    user.save()
    form.save_m2m()
    return user

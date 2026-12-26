"""Repository for password reset user lookups."""

from django.db.models import Q

from hasta_la_vista_money.users.models import User


class PasswordResetRepository:
    """Repository for locating users eligible for password reset."""

    def find_active_by_email(self, email: str) -> tuple[User, ...]:
        return tuple(
            User.objects.filter(
                email__iexact=email,
                is_active=True,
            ).order_by('pk'),
        )

    def find_active_by_identifier(self, identifier: str) -> tuple[User, ...]:
        return tuple(
            User.objects.filter(
                Q(email__iexact=identifier) | Q(username__iexact=identifier),
                is_active=True,
            )
            .distinct()
            .order_by('pk'),
        )

    def lock_by_id(self, user_id: int) -> User | None:
        return (
            User.objects.select_for_update(of=('self',))
            .order_by('pk')
            .filter(pk=user_id)
            .first()
        )

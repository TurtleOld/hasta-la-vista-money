"""ORM access for dashboard widgets."""

from django.db.models import QuerySet

from hasta_la_vista_money.users.models import (
    DashboardWidget,
    DashboardWidgetState,
    User,
)


class DashboardWidgetRepository:
    """Read and maintain dashboard widget rows for a user."""

    @staticmethod
    def visible_for_user(user: User) -> QuerySet[DashboardWidget]:
        return DashboardWidget.objects.filter(
            user=user,
            is_visible=True,
        ).order_by('position', 'created_at', 'pk')

    @staticmethod
    def for_user(user: User) -> QuerySet[DashboardWidget]:
        return DashboardWidget.objects.filter(user=user).order_by(
            'position',
            'created_at',
            'pk',
        )

    @staticmethod
    def lock_user(user_id: int) -> User:
        return (
            User.objects.select_for_update(of=('self',))
            .order_by('pk')
            .get(pk=user_id)
        )

    @staticmethod
    def is_initialized(user: User) -> bool:
        return DashboardWidgetState.objects.filter(
            user=user,
            initialized=True,
        ).exists()

    @staticmethod
    def mark_initialized(user: User) -> None:
        DashboardWidgetState.objects.update_or_create(
            user=user,
            defaults={'initialized': True},
        )

    @staticmethod
    def create_widgets(
        widgets: list[DashboardWidget],
    ) -> list[DashboardWidget]:
        return DashboardWidget.objects.bulk_create(widgets)

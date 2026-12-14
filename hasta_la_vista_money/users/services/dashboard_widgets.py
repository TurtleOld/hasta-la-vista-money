"""Default widget lifecycle for the dashboard."""

from django.db import transaction
from django.db.models import QuerySet

from hasta_la_vista_money import constants
from hasta_la_vista_money.users.models import DashboardWidget, User
from hasta_la_vista_money.users.repositories.dashboard_widget_repository import (  # noqa: E501
    DashboardWidgetRepository,
)


class DashboardWidgetService:
    """Create default dashboard widgets once and restore them on request."""

    def __init__(
        self,
        widget_repository: DashboardWidgetRepository,
    ) -> None:
        self._widget_repository = widget_repository

    def visible_widgets(self, user: User) -> QuerySet[DashboardWidget]:
        return self._widget_repository.visible_for_user(user)

    def ensure_default_widgets(self, user: User) -> None:
        with transaction.atomic():
            locked_user = self._widget_repository.lock_user(user.pk)
            if self._widget_repository.is_initialized(locked_user):
                return
            if not self._widget_repository.for_user(locked_user).exists():
                self._create_default_widgets(locked_user)
            self._widget_repository.mark_initialized(locked_user)

    def restore_default_widgets(self, user: User) -> list[DashboardWidget]:
        with transaction.atomic():
            locked_user = self._widget_repository.lock_user(user.pk)
            existing = list(self._widget_repository.for_user(locked_user))
            if existing:
                self._widget_repository.mark_initialized(locked_user)
                return existing
            widgets = self._create_default_widgets(locked_user)
            self._widget_repository.mark_initialized(locked_user)
            return widgets

    def _create_default_widgets(self, user: User) -> list[DashboardWidget]:
        widgets = [
            DashboardWidget(
                user=user,
                widget_type=widget_type,
                position=position,
                width=constants.DASHBOARD_DEFAULT_WIDGET_WIDTH,
                height=constants.DASHBOARD_DEFAULT_WIDGET_HEIGHT,
            )
            for position, widget_type in enumerate(
                constants.DEFAULT_DASHBOARD_WIDGET_TYPES,
            )
        ]
        return self._widget_repository.create_widgets(widgets)

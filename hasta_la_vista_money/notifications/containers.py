from dependency_injector import containers, providers

from hasta_la_vista_money.notifications.protocols import (
    NotificationServiceProtocol,
)
from hasta_la_vista_money.notifications.repositories import (
    NotificationPreferenceRepository,
    NotificationRepository,
)
from hasta_la_vista_money.notifications.services import NotificationService


class NotificationsContainer(containers.DeclarativeContainer):
    notification_repository = providers.Singleton(NotificationRepository)
    preference_repository = providers.Singleton(
        NotificationPreferenceRepository,
    )
    notification_service: providers.Factory[NotificationServiceProtocol] = (
        providers.Factory(
            NotificationService,
            notification_repository=notification_repository,
            preference_repository=preference_repository,
        )
    )

from typing import TYPE_CHECKING, cast

from django.http import HttpRequest

if TYPE_CHECKING:
    from hasta_la_vista_money.core.types import RequestWithContainer
    from hasta_la_vista_money.users.models import User


def unread_notifications(request: HttpRequest) -> dict[str, int]:
    user = getattr(request, 'user', None)
    container = getattr(request, 'container', None)
    if not getattr(user, 'is_authenticated', False) or container is None:
        return {'notification_unread_count': 0}
    request_with_container = cast('RequestWithContainer', request)
    service = (
        request_with_container.container.notifications.notification_service()
    )
    return {
        'notification_unread_count': service.unread_count(
            cast('User', user),
        ),
    }

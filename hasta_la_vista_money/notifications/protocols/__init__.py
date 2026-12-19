"""Protocol interfaces of the notifications domain."""

from hasta_la_vista_money.notifications.protocols.delivery import (
    NotificationChannelProtocol,
    NotificationDispatchServiceProtocol,
)
from hasta_la_vista_money.notifications.protocols.rules import (
    NotificationEvaluationServiceProtocol,
    ObligationRuleProtocol,
)
from hasta_la_vista_money.notifications.protocols.services import (
    NotificationServiceProtocol,
)

__all__ = [
    'NotificationChannelProtocol',
    'NotificationDispatchServiceProtocol',
    'NotificationEvaluationServiceProtocol',
    'NotificationServiceProtocol',
    'ObligationRuleProtocol',
]

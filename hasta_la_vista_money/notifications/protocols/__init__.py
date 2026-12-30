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
    NewLoginNotificationServiceProtocol,
    NotificationServiceProtocol,
)
from hasta_la_vista_money.notifications.protocols.telegram import (
    FamilyTelegramChatServiceProtocol,
    TelegramBotClientProtocol,
    TelegramCommandServiceProtocol,
    TelegramLinkServiceProtocol,
    TelegramQuickEntryServiceProtocol,
    TelegramReceiptServiceProtocol,
    TelegramWebhookAdminServiceProtocol,
    TelegramWebhookServiceProtocol,
)

__all__ = [
    'FamilyTelegramChatServiceProtocol',
    'NewLoginNotificationServiceProtocol',
    'NotificationChannelProtocol',
    'NotificationDispatchServiceProtocol',
    'NotificationEvaluationServiceProtocol',
    'NotificationServiceProtocol',
    'ObligationRuleProtocol',
    'TelegramBotClientProtocol',
    'TelegramCommandServiceProtocol',
    'TelegramLinkServiceProtocol',
    'TelegramQuickEntryServiceProtocol',
    'TelegramReceiptServiceProtocol',
    'TelegramWebhookAdminServiceProtocol',
    'TelegramWebhookServiceProtocol',
]

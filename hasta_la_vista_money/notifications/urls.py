from django.urls import path

from hasta_la_vista_money.notifications.apis import TelegramWebhookView
from hasta_la_vista_money.notifications.views import (
    NotificationCenterView,
    NotificationDismissView,
    NotificationDropdownView,
    NotificationMarkAllReadView,
    NotificationMarkReadView,
    NotificationPreferencesView,
    NotificationSnoozeView,
    TelegramDefaultAccountView,
    TelegramDisconnectView,
    TelegramLinkGenerateView,
    TelegramTestNotificationView,
    TelegramWebhookDeleteView,
    TelegramWebhookRegisterView,
    TelegramWebhookStatusView,
)

app_name = 'notifications'

urlpatterns = [
    path('', NotificationCenterView.as_view(), name='list'),
    path('dropdown/', NotificationDropdownView.as_view(), name='dropdown'),
    path(
        'mark-all-read/',
        NotificationMarkAllReadView.as_view(),
        name='mark_all_read',
    ),
    path(
        'preferences/',
        NotificationPreferencesView.as_view(),
        name='preferences',
    ),
    path(
        '<int:pk>/read/',
        NotificationMarkReadView.as_view(),
        name='mark_read',
    ),
    path(
        '<int:pk>/snooze/',
        NotificationSnoozeView.as_view(),
        name='snooze',
    ),
    path(
        '<int:pk>/dismiss/',
        NotificationDismissView.as_view(),
        name='dismiss',
    ),
    path(
        'telegram/webhook/',
        TelegramWebhookView.as_view(),
        name='telegram_webhook',
    ),
    path(
        'telegram/link/',
        TelegramLinkGenerateView.as_view(),
        name='telegram_link',
    ),
    path(
        'telegram/disconnect/',
        TelegramDisconnectView.as_view(),
        name='telegram_disconnect',
    ),
    path(
        'telegram/test/',
        TelegramTestNotificationView.as_view(),
        name='telegram_test',
    ),
    path(
        'telegram/default-account/',
        TelegramDefaultAccountView.as_view(),
        name='telegram_default_account',
    ),
    path(
        'telegram/webhook/status/',
        TelegramWebhookStatusView.as_view(),
        name='telegram_webhook_status',
    ),
    path(
        'telegram/webhook/register/',
        TelegramWebhookRegisterView.as_view(),
        name='telegram_webhook_register',
    ),
    path(
        'telegram/webhook/delete/',
        TelegramWebhookDeleteView.as_view(),
        name='telegram_webhook_delete',
    ),
]

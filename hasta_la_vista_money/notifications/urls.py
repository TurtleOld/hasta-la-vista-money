from django.urls import path

from hasta_la_vista_money.notifications.views import (
    NotificationCenterView,
    NotificationDismissView,
    NotificationDropdownView,
    NotificationMarkAllReadView,
    NotificationMarkReadView,
    NotificationPreferencesView,
    NotificationSnoozeView,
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
]

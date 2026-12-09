from django.urls import path

from hasta_la_vista_money.recurring.views import (
    RecurringCompleteView,
    RecurringCreateView,
    RecurringEditView,
    RecurringListView,
    RecurringPauseView,
    RecurringResumeView,
    RecurringSchedulePreviewView,
)

app_name = 'recurring'

urlpatterns = [
    path('', RecurringListView.as_view(), name='list'),
    path('create/', RecurringCreateView.as_view(), name='create'),
    path('preview/', RecurringSchedulePreviewView.as_view(), name='preview'),
    path(
        '<int:pk>/edit/',
        RecurringEditView.as_view(),
        name='edit',
    ),
    path(
        '<int:pk>/pause/',
        RecurringPauseView.as_view(),
        name='pause',
    ),
    path(
        '<int:pk>/resume/',
        RecurringResumeView.as_view(),
        name='resume',
    ),
    path(
        '<int:pk>/complete/',
        RecurringCompleteView.as_view(),
        name='complete',
    ),
]

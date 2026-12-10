from django.urls import path

from hasta_la_vista_money.recurring.apis import PlannedMatchAPIView
from hasta_la_vista_money.recurring.views import (
    PlannedMatchDismissView,
    PlannedOperationConfirmView,
    PlannedOperationLinkCandidatesView,
    PlannedOperationLinkView,
    PlannedOperationRestoreView,
    PlannedOperationSkipView,
    PlannedOperationUnlinkView,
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
    path('matches/', PlannedMatchAPIView.as_view(), name='matches'),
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
    path(
        'planned/<int:pk>/confirm/',
        PlannedOperationConfirmView.as_view(),
        name='planned_confirm',
    ),
    path(
        'planned/<int:pk>/link/',
        PlannedOperationLinkView.as_view(),
        name='planned_link',
    ),
    path(
        'planned/<int:pk>/link/candidates/',
        PlannedOperationLinkCandidatesView.as_view(),
        name='planned_link_candidates',
    ),
    path(
        'planned/<int:pk>/skip/',
        PlannedOperationSkipView.as_view(),
        name='planned_skip',
    ),
    path(
        'planned/<int:pk>/restore/',
        PlannedOperationRestoreView.as_view(),
        name='planned_restore',
    ),
    path(
        'planned/<int:pk>/unlink/',
        PlannedOperationUnlinkView.as_view(),
        name='planned_unlink',
    ),
    path(
        'planned/<int:pk>/match/dismiss/',
        PlannedMatchDismissView.as_view(),
        name='planned_match_dismiss',
    ),
]

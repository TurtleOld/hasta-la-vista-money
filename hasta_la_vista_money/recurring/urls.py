from django.urls import path

from hasta_la_vista_money.recurring.views import (
    PlannedOperationConfirmView,
    PlannedOperationLinkCandidatesView,
    PlannedOperationLinkView,
    PlannedOperationRestoreView,
    PlannedOperationSkipView,
    PlannedOperationUnlinkView,
    RecurringCreateView,
    RecurringListView,
    RecurringSchedulePreviewView,
)

app_name = 'recurring'

urlpatterns = [
    path('', RecurringListView.as_view(), name='list'),
    path('create/', RecurringCreateView.as_view(), name='create'),
    path('preview/', RecurringSchedulePreviewView.as_view(), name='preview'),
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
]

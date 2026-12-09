from django.urls import path

from hasta_la_vista_money.recurring.views import (
    RecurringCreateView,
    RecurringListView,
    RecurringSchedulePreviewView,
)

app_name = 'recurring'

urlpatterns = [
    path('', RecurringListView.as_view(), name='list'),
    path('create/', RecurringCreateView.as_view(), name='create'),
    path('preview/', RecurringSchedulePreviewView.as_view(), name='preview'),
]

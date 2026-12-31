from django.urls import path

from hasta_la_vista_money.budget.apis import (
    SaveBudgetLimitAPIView,
    SavePlanningAPIView,
)
from hasta_la_vista_money.budget.views import BudgetView

app_name = 'budget'
urlpatterns = [
    path('', BudgetView.as_view(), name='list'),
    path(
        'save-planning/',
        SavePlanningAPIView.as_view(),
        name='save_planning',
    ),
    path(
        'save-limit/',
        SaveBudgetLimitAPIView.as_view(),
        name='save_limit',
    ),
    path(
        'save-budget/',
        SaveBudgetLimitAPIView.as_view(),
        name='save_budget',
    ),
]

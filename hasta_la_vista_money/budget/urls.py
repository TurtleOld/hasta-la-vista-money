from django.urls import path

from hasta_la_vista_money.budget.apis import (
    AutofillApplyAPIView,
    AutofillPreviewAPIView,
    SaveBudgetLimitAPIView,
    SaveDebtPlanAPIView,
    SavePlanningAPIView,
    ToggleMandatoryAPIView,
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
    path(
        'autofill/preview/',
        AutofillPreviewAPIView.as_view(),
        name='autofill_preview',
    ),
    path(
        'autofill/',
        AutofillApplyAPIView.as_view(),
        name='autofill',
    ),
    path(
        'toggle-mandatory/',
        ToggleMandatoryAPIView.as_view(),
        name='toggle_mandatory',
    ),
    path(
        'save-debt-plan/',
        SaveDebtPlanAPIView.as_view(),
        name='save_debt_plan',
    ),
]

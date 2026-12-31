from django.urls import path

from hasta_la_vista_money.budget.apis import (
    SaveBudgetLimitAPIView,
    SavePlanningAPIView,
)
from hasta_la_vista_money.budget.views import (
    BudgetView,
    ExpenseTableView,
    IncomeTableView,
)

app_name = 'budget'
urlpatterns = [
    path('', BudgetView.as_view(), name='list'),
    path('expenses/', ExpenseTableView.as_view(), name='expense_table'),
    path('incomes/', IncomeTableView.as_view(), name='income_table'),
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

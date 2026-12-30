"""User app URL configuration."""

from django.urls import include, path
from django.views.generic import RedirectView

from hasta_la_vista_money.users.views import (
    CreateUser,
    DashboardComparisonView,
    DashboardDataView,
    DashboardDrillDownView,
    DashboardView,
    DashboardWidgetConfigView,
    ExportUserDataView,
    ListUsers,
    LoginUser,
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetRequestView,
    SetPasswordUserView,
    SwitchThemeView,
    UpdateUserView,
    UserSessionRevokeAllOthersView,
    UserSessionRevokeView,
    UserSessionsView,
    UserStatisticsExportView,
    UserStatisticsView,
)

app_name = 'users'

urlpatterns = [
    path('registration/', CreateUser.as_view(), name='registration'),
    path('profile/<int:pk>/', ListUsers.as_view(), name='profile'),
    path('profile/password/', SetPasswordUserView.as_view(), name='password'),
    path('profile/sessions/', UserSessionsView.as_view(), name='sessions'),
    path(
        'profile/sessions/revoke-others/',
        UserSessionRevokeAllOthersView.as_view(),
        name='sessions_revoke_others',
    ),
    path(
        'profile/sessions/<uuid:sid>/revoke/',
        UserSessionRevokeView.as_view(),
        name='session_revoke',
    ),
    path('login/', LoginUser.as_view(), name='login'),
    path(
        'password-reset/',
        PasswordResetRequestView.as_view(),
        name='password_reset',
    ),
    path(
        'password-reset/sent/',
        PasswordResetDoneView.as_view(),
        name='password_reset_done',
    ),
    path(
        'password-reset/confirm/<uidb64>/<token>/',
        PasswordResetConfirmView.as_view(),
        name='password_reset_confirm',
    ),
    path(
        'password-reset/complete/',
        PasswordResetCompleteView.as_view(),
        name='password_reset_complete',
    ),
    path('update-user/<int:pk>/', UpdateUserView.as_view(), name='update_user'),
    path('list/users/', ListUsers.as_view(), name='list_users'),
    path('statistics/', UserStatisticsView.as_view(), name='statistics'),
    path(
        'statistics/export/',
        UserStatisticsExportView.as_view(),
        name='statistics_export',
    ),
    path('export-data/', ExportUserDataView.as_view(), name='export_data'),
    path('set-theme/', SwitchThemeView.as_view(), name='set_theme'),
    path(
        'groups/',
        include('hasta_la_vista_money.users.groups_urls', namespace='groups'),
    ),
    path(
        'ajax/',
        include('hasta_la_vista_money.users.ajax_urls', namespace='ajax'),
    ),
    path('dashboard/', DashboardView.as_view(), name='dashboard'),
    path(
        'dashboard/data/',
        DashboardDataView.as_view(),
        name='dashboard_data',
    ),
    path(
        'dashboard/widget/',
        DashboardWidgetConfigView.as_view(),
        name='dashboard_widget',
    ),
    path(
        'dashboard/drilldown/',
        DashboardDrillDownView.as_view(),
        name='dashboard_drilldown',
    ),
    path(
        'dashboard/comparison/',
        DashboardComparisonView.as_view(),
        name='dashboard_comparison',
    ),
    # Страница переехала в finance_account; старые закладки ведут туда.
    path(
        'bank-statement-upload/',
        RedirectView.as_view(
            pattern_name='finance_account:bank_statement_upload',
            permanent=True,
        ),
    ),
]

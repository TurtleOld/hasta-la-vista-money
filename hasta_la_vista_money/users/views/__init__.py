from django.core.cache import cache

from hasta_la_vista_money.core.types import RequestWithContainer as AuthRequest
from hasta_la_vista_money.users.services.dashboard_analytics import (
    get_drill_down_data,
    get_period_comparison,
)
from hasta_la_vista_money.users.services.detailed_statistics import (
    get_dashboard_summary_statistics,
)
from hasta_la_vista_money.users.views.auth import (
    CreateUser,
    LoginUser,
    LogoutUser,
    RegisterByInviteView,
    SetPasswordUserView,
)
from hasta_la_vista_money.users.views.base import IndexView
from hasta_la_vista_money.users.views.dashboard import (
    DashboardComparisonView,
    DashboardDataView,
    DashboardDrillDownView,
    DashboardView,
    DashboardWidgetConfigView,
)
from hasta_la_vista_money.users.views.groups import (
    DeleteUserFromGroupView,
    GroupCreateView,
    GroupDeleteView,
    GroupRenameView,
    JoinFamilyGroupView,
)
from hasta_la_vista_money.users.views.password_reset import (
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetRequestView,
)
from hasta_la_vista_money.users.views.profile import (
    ExportUserDataView,
    ListUsers,
    SwitchThemeView,
    UpdateUserView,
    UserStatisticsExportView,
    UserStatisticsView,
)
from hasta_la_vista_money.users.views.sessions import (
    UserSessionRevokeAllOthersView,
    UserSessionRevokeView,
    UserSessionsView,
)

__all__ = [
    'AuthRequest',
    'CreateUser',
    'DashboardComparisonView',
    'DashboardDataView',
    'DashboardDrillDownView',
    'DashboardView',
    'DashboardWidgetConfigView',
    'DeleteUserFromGroupView',
    'ExportUserDataView',
    'GroupCreateView',
    'GroupDeleteView',
    'GroupRenameView',
    'IndexView',
    'JoinFamilyGroupView',
    'ListUsers',
    'LoginUser',
    'LogoutUser',
    'PasswordResetCompleteView',
    'PasswordResetConfirmView',
    'PasswordResetDoneView',
    'PasswordResetRequestView',
    'RegisterByInviteView',
    'SetPasswordUserView',
    'SwitchThemeView',
    'UpdateUserView',
    'UserSessionRevokeAllOthersView',
    'UserSessionRevokeView',
    'UserSessionsView',
    'UserStatisticsExportView',
    'UserStatisticsView',
    'cache',
    'get_dashboard_summary_statistics',
    'get_drill_down_data',
    'get_period_comparison',
]

"""Group-related URL configuration for users app."""

from django.urls import path

from hasta_la_vista_money.users.views import (
    DeleteUserFromGroupView,
    GroupCreateView,
    GroupDeleteView,
    GroupRenameView,
    JoinFamilyGroupView,
    RegisterByInviteView,
)

app_name = 'groups'

urlpatterns = [
    path('create/', GroupCreateView.as_view(), name='create'),
    path('rename/', GroupRenameView.as_view(), name='rename'),
    path('delete/', GroupDeleteView.as_view(), name='delete'),
    path('delete-user/', DeleteUserFromGroupView.as_view(), name='delete_user'),
    path('join/<str:token>/', JoinFamilyGroupView.as_view(), name='join'),
    path(
        'register/<str:token>/',
        RegisterByInviteView.as_view(),
        name='register_by_invite',
    ),
]

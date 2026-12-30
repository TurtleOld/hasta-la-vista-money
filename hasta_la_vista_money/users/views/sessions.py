"""Views for viewing and revoking active user sessions."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _
from django.views import View

if TYPE_CHECKING:
    from uuid import UUID

    from django.http import HttpRequest, HttpResponse

    from hasta_la_vista_money.core.types import RequestWithContainer
    from hasta_la_vista_money.users.models import User


class UserSessionsView(LoginRequiredMixin, View):
    """Display active sessions and 30-day history of revoked sessions."""

    template_name = 'users/sessions.html'

    def get(self, request: HttpRequest) -> HttpResponse:
        typed_request = cast('RequestWithContainer', request)
        user = cast('User', request.user)
        service = typed_request.container.users.user_session_service()
        current_session_key = request.session.session_key or ''
        overview = service.list_sessions_for_user(
            user,
            current_session_key=current_session_key,
        )

        active_sessions: list[dict[str, Any]] = [
            {
                'session': session,
                'is_current': bool(
                    current_session_key
                    and session.session_key == current_session_key,
                ),
            }
            for session in overview.active
        ]
        other_active_count = sum(
            1 for item in active_sessions if not item['is_current']
        )

        return render(
            request,
            self.template_name,
            {
                'active_sessions': active_sessions,
                'other_active_count': other_active_count,
                'recent_revoked': overview.recent_revoked,
            },
        )


class UserSessionRevokeView(LoginRequiredMixin, View):
    """Revoke a single session owned by the current user."""

    def post(self, request: HttpRequest, sid: UUID) -> HttpResponse:
        typed_request = cast('RequestWithContainer', request)
        user = cast('User', request.user)
        service = typed_request.container.users.user_session_service()
        current_session_key = request.session.session_key or ''

        revoked = service.revoke_session_by_sid(
            user,
            sid,
            current_session_key=current_session_key,
        )
        if revoked:
            messages.success(request, _('Сессия успешно завершена.'))
        else:
            messages.error(
                request,
                _('Не удалось завершить выбранную сессию.'),
            )
        return redirect('users:sessions')


class UserSessionRevokeAllOthersView(LoginRequiredMixin, View):
    """Revoke all active sessions of the current user except the current."""

    def post(self, request: HttpRequest) -> HttpResponse:
        typed_request = cast('RequestWithContainer', request)
        user = cast('User', request.user)
        service = typed_request.container.users.user_session_service()
        current_session_key = request.session.session_key or ''

        count = service.revoke_all_other_sessions(
            user,
            current_session_key=current_session_key,
        )
        if count > 0:
            messages.success(
                request,
                _('Все остальные сессии завершены.'),
            )
        else:
            messages.info(
                request,
                _('Других активных сессий не найдено.'),
            )
        return redirect('users:sessions')

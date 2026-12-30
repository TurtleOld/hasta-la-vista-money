"""Password reset views."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.views import INTERNAL_RESET_SESSION_TOKEN
from django.contrib.auth.views import (
    PasswordResetConfirmView as DjangoPasswordResetConfirmView,
)
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    HttpResponseRedirect,
)
from django.shortcuts import render
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.generic import FormView, TemplateView

from hasta_la_vista_money import constants
from hasta_la_vista_money.authentication.authentication import (
    clear_auth_cookies,
)
from hasta_la_vista_money.users.forms import PasswordResetRequestForm
from hasta_la_vista_money.users.services.password_reset import (
    is_axes_locked,
    is_password_reset_available,
    reset_axes_lockout,
)

if TYPE_CHECKING:
    from django.contrib.auth.forms import SetPasswordForm
    from django_stubs_ext import StrOrPromise

    from hasta_la_vista_money.core.types import RequestWithContainer
    from hasta_la_vista_money.users.protocols.services import (
        PasswordResetRateLimiterProtocol,
        PasswordResetServiceProtocol,
    )


def _ensure_available() -> None:
    if not is_password_reset_available():
        raise Http404(str(constants.PASSWORD_RESET_UNAVAILABLE_MESSAGE))


def _password_reset_service(
    request: HttpRequest,
) -> PasswordResetServiceProtocol:
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'PasswordResetServiceProtocol',
        request_with_container.container.users.password_reset_service(),
    )


def _password_reset_limiter(
    request: HttpRequest,
) -> PasswordResetRateLimiterProtocol:
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'PasswordResetRateLimiterProtocol',
        request_with_container.container.users.password_reset_rate_limiter(),
    )


def _render_limited(
    request: HttpRequest,
    error_message: StrOrPromise,
) -> HttpResponse:
    return render(
        request,
        'users/password_reset_limited.html',
        {'error_message': error_message},
        status=constants.TOO_MANY_REQUESTS,
    )


class PasswordResetRequestView(FormView[PasswordResetRequestForm]):
    """Request a password reset email."""

    template_name = 'users/password_reset_form.html'
    form_class = PasswordResetRequestForm
    success_url = reverse_lazy('users:password_reset_done')

    def dispatch(
        self,
        request: HttpRequest,
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponseBase:
        _ensure_available()
        if request.method == 'POST':
            limiter = _password_reset_limiter(request)
            email = str(request.POST.get('email', ''))
            if not limiter.consume_request(request, email):
                return _render_limited(
                    request,
                    constants.PASSWORD_RESET_RATE_LIMIT_MESSAGE,
                )
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form: PasswordResetRequestForm) -> HttpResponse:
        service = _password_reset_service(self.request)
        service.request_reset(str(form.cleaned_data['email']))
        return super().form_valid(form)


@method_decorator(login_not_required, name='dispatch')
class PasswordResetDoneView(TemplateView):
    """Confirmation page shown after a password reset request."""

    template_name = 'users/password_reset_done.html'

    def dispatch(
        self,
        request: HttpRequest,
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponseBase:
        _ensure_available()
        return super().dispatch(request, *args, **kwargs)


@method_decorator(
    [login_not_required, sensitive_post_parameters(), never_cache],
    name='dispatch',
)
class PasswordResetConfirmView(DjangoPasswordResetConfirmView):
    """Set a new password using the issued token."""

    template_name = 'users/password_reset_confirm.html'
    title = _('Установка нового пароля')
    success_url = reverse_lazy('users:password_reset_complete')

    def dispatch(
        self,
        request: HttpRequest,
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponseBase:
        _ensure_available()
        uidb64 = str(kwargs.get('uidb64', ''))
        token = str(kwargs.get('token', ''))
        limiter = _password_reset_limiter(request)
        if not limiter.consume_confirm(request, uidb64):
            return _render_limited(
                request,
                constants.PASSWORD_RESET_RATE_LIMIT_MESSAGE,
            )
        if self._is_axes_locked_for_attempt(uidb64, token):
            return _render_limited(
                request,
                constants.PASSWORD_RESET_RATE_LIMIT_MESSAGE,
            )
        return super().dispatch(request, *args, **kwargs)

    def _is_axes_locked_for_attempt(self, uidb64: str, token: str) -> bool:
        if not bool(getattr(settings, 'AXES_ENABLED', False)):
            return False
        if token == self.reset_url_token:
            return False
        user = self.get_user(uidb64)
        if user is not None and self.token_generator.check_token(user, token):
            return False
        username = user.get_username() if user is not None else None
        return is_axes_locked(self.request, username)

    def form_valid(self, form: SetPasswordForm[Any]) -> HttpResponse:
        token = self.request.session.get(INTERNAL_RESET_SESSION_TOKEN)
        user = None
        if self.user is not None and token:
            service = _password_reset_service(self.request)
            user = service.apply_new_password(
                user_id=self.user.pk,
                token=str(token),
                new_password=str(form.cleaned_data['new_password1']),
            )
        self.request.session.pop(INTERNAL_RESET_SESSION_TOKEN, None)
        if user is None:
            self.validlink = False
            return self.render_to_response(self.get_context_data())
        reset_axes_lockout(user.get_username())
        response = HttpResponseRedirect(self.get_success_url())
        if (
            self.request.user.is_authenticated
            and self.request.user.pk == user.pk
        ):
            logout(self.request)
            clear_auth_cookies(response)
        return response


@method_decorator(login_not_required, name='dispatch')
class PasswordResetCompleteView(TemplateView):
    """Password reset completion page."""

    template_name = 'users/password_reset_complete.html'

    def dispatch(
        self,
        request: HttpRequest,
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponseBase:
        _ensure_available()
        return super().dispatch(request, *args, **kwargs)

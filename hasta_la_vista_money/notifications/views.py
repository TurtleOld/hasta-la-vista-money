import logging
from typing import TYPE_CHECKING, Any, Final, cast

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import TemplateView

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.forms import (
    FamilyTelegramAlertsToggleForm,
    NotificationPreferencesForm,
    TelegramDefaultAccountForm,
)
from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationDeliveryLog,
)
from hasta_la_vista_money.notifications.protocols import (
    FamilyTelegramChatServiceProtocol,
    NotificationServiceProtocol,
    TelegramLinkServiceProtocol,
    TelegramWebhookAdminServiceProtocol,
)
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
)
from hasta_la_vista_money.notifications.services.telegram_webhook_admin_service import (  # noqa: E501
    TelegramWebhookConfigError,
)
from hasta_la_vista_money.users.views.profile import profile_page_context

if TYPE_CHECKING:
    from hasta_la_vista_money.core.types import RequestWithContainer
    from hasta_la_vista_money.users.models import User

TAB_FILTERS: Final[dict[str, str]] = {
    'actual': 'actual',
    'snoozed': 'snoozed',
    'history': 'archive',
}
DROPDOWN_LIMIT: Final = 6


def _service(request: HttpRequest) -> NotificationServiceProtocol:
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'NotificationServiceProtocol',
        request_with_container.container.notifications.notification_service(),
    )


def _telegram_link_service(request: HttpRequest) -> TelegramLinkServiceProtocol:
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'TelegramLinkServiceProtocol',
        request_with_container.container.notifications.telegram_link_service(),
    )


def _family_telegram_chat_service(
    request: HttpRequest,
) -> FamilyTelegramChatServiceProtocol:
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'FamilyTelegramChatServiceProtocol',
        request_with_container.container.notifications.family_telegram_chat_service(),
    )


def _telegram_webhook_admin_service(
    request: HttpRequest,
) -> TelegramWebhookAdminServiceProtocol:
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'TelegramWebhookAdminServiceProtocol',
        request_with_container.container.notifications.telegram_webhook_admin_service(),
    )


def _is_htmx(request: HttpRequest) -> bool:
    return request.headers.get('HX-Request') == 'true'


def _current_tab(request: HttpRequest) -> str:
    tab = request.POST.get('tab') or request.GET.get('tab') or 'actual'
    return tab if tab in TAB_FILTERS else 'actual'


def _list_context(
    service: NotificationServiceProtocol,
    user: 'User',
    tab: str,
) -> dict[str, Any]:
    return {
        'notifications': service.list_for_user(
            user,
            filter_name=TAB_FILTERS[tab],
        ),
        'tab': tab,
    }


def _dropdown_context(
    service: NotificationServiceProtocol,
    user: 'User',
    request: HttpRequest,
) -> dict[str, Any]:
    return {
        'notifications': service.list_for_user(
            user,
            filter_name='actual',
            limit=DROPDOWN_LIMIT,
        ),
        'badge_oob': _is_htmx(request),
    }


def _action_response(
    request: HttpRequest,
    service: NotificationServiceProtocol,
    user: 'User',
) -> HttpResponse:
    tab = _current_tab(request)
    if not _is_htmx(request):
        url = reverse('notifications:list')
        if tab != 'actual':
            url = f'{url}?tab={tab}'
        return redirect(url)
    source = request.POST.get('source') or request.GET.get('source')
    if source == 'dropdown':
        return render(
            request,
            'notifications/partials/_dropdown.html',
            _dropdown_context(service, user, request),
        )
    return render(
        request,
        'notifications/partials/_list.html',
        {**_list_context(service, user, tab), 'badge_oob': True},
    )


class NotificationCenterView(LoginRequiredMixin, TemplateView):
    template_name = 'notifications/notifications.html'

    def get_template_names(self) -> list[str]:
        if _is_htmx(self.request):
            return ['notifications/partials/_content.html']
        return [str(self.template_name)]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user = cast('User', self.request.user)
        tab = _current_tab(self.request)
        context.update(_list_context(_service(self.request), user, tab))
        context['badge_oob'] = _is_htmx(self.request)
        return context


class NotificationDropdownView(LoginRequiredMixin, View):
    def get(self, request: HttpRequest) -> HttpResponse:
        user = cast('User', request.user)
        return render(
            request,
            'notifications/partials/_dropdown.html',
            _dropdown_context(_service(request), user, request),
        )


class NotificationActionView(LoginRequiredMixin, View):
    def perform(
        self,
        service: NotificationServiceProtocol,
        user: 'User',
        notification_id: int,
        request: HttpRequest,
    ) -> None:
        raise NotImplementedError

    def post(
        self,
        request: HttpRequest,
        pk: int,
    ) -> HttpResponse:
        user = cast('User', request.user)
        service = _service(request)
        try:
            self.perform(service, user, pk, request)
        except Notification.DoesNotExist as error:
            raise Http404 from error
        except ValidationError as error:
            if _is_htmx(request):
                return HttpResponseBadRequest(str(error))
            messages.error(request, str(error))
            return redirect(reverse('notifications:list'))
        return _action_response(request, service, user)


class NotificationMarkReadView(NotificationActionView):
    def perform(
        self,
        service: NotificationServiceProtocol,
        user: 'User',
        notification_id: int,
        request: HttpRequest,
    ) -> None:
        del request
        service.mark_read(user, notification_id)


class NotificationSnoozeView(NotificationActionView):
    def perform(
        self,
        service: NotificationServiceProtocol,
        user: 'User',
        notification_id: int,
        request: HttpRequest,
    ) -> None:
        try:
            days = int(request.POST.get('days', '1'))
        except ValueError as error:
            raise ValidationError(_('Некорректный срок откладывания.')) from (
                error
            )
        service.snooze(user, notification_id, days=days)


class NotificationDismissView(NotificationActionView):
    def perform(
        self,
        service: NotificationServiceProtocol,
        user: 'User',
        notification_id: int,
        request: HttpRequest,
    ) -> None:
        del request
        service.dismiss(user, notification_id)


class NotificationMarkAllReadView(LoginRequiredMixin, View):
    def post(self, request: HttpRequest) -> HttpResponse:
        user = cast('User', request.user)
        service = _service(request)
        service.mark_all_read(user)
        return _action_response(request, service, user)


class NotificationPreferencesView(LoginRequiredMixin, View):
    def get(self, request: HttpRequest) -> HttpResponseRedirect:
        user = cast('User', request.user)
        return redirect(
            f'{reverse("users:profile", args=[user.pk])}?tab=notifications',
        )

    def post(self, request: HttpRequest) -> HttpResponse:
        user = cast('User', request.user)
        service = _service(request)
        preference = service.get_preferences(user)
        form = NotificationPreferencesForm(request.POST, instance=preference)
        if form.is_valid():
            form.save()
            messages.success(
                request,
                _('Настройки уведомлений сохранены.'),
            )
            return redirect(
                f'{reverse("users:profile", args=[user.pk])}?tab=notifications',
            )
        context = profile_page_context(
            request,
            preferences_form=form,
            tab='notifications',
        )
        return render(request, 'users/profile.html', context)


def _profile_notifications_redirect(user: 'User') -> HttpResponseRedirect:
    return redirect(
        f'{reverse("users:profile", args=[user.pk])}?tab=notifications',
    )


class TelegramLinkGenerateView(LoginRequiredMixin, View):
    def post(self, request: HttpRequest) -> HttpResponse:
        user = cast('User', request.user)
        link_service = _telegram_link_service(request)
        if not link_service.is_configured():
            messages.error(
                request,
                _('Telegram-бот не настроен на сервере.'),
            )
            return _profile_notifications_redirect(user)
        raw_token, token_obj, deep_link = link_service.create_link_token(user)
        request.session[constants.SESSION_KEY_TELEGRAM_LINK] = {
            'token': raw_token,
            'deep_link': deep_link,
            'expires_at': token_obj.expires_at.isoformat(),
        }
        return _profile_notifications_redirect(user)


class TelegramDisconnectView(LoginRequiredMixin, View):
    def post(self, request: HttpRequest) -> HttpResponseRedirect:
        user = cast('User', request.user)
        link_service = _telegram_link_service(request)
        link_service.disconnect(user)
        messages.success(request, _('Telegram-аккаунт отвязан.'))
        return _profile_notifications_redirect(user)


class TelegramTestNotificationView(LoginRequiredMixin, View):
    def post(self, request: HttpRequest) -> HttpResponseRedirect:
        user = cast('User', request.user)
        link_service = _telegram_link_service(request)
        result = link_service.send_test_notification(user)
        if result.status == NotificationDeliveryLog.Status.SENT:
            messages.success(
                request,
                _('Тестовое уведомление отправлено в Telegram.'),
            )
        else:
            messages.error(
                request,
                _('Не удалось отправить тестовое уведомление в Telegram.'),
            )
        return _profile_notifications_redirect(user)


class TelegramDefaultAccountView(LoginRequiredMixin, View):
    def post(self, request: HttpRequest) -> HttpResponse:
        user = cast('User', request.user)
        link_service = _telegram_link_service(request)
        connection = link_service.get_connection(user)
        if connection is None:
            messages.error(request, _('Telegram не подключён.'))
            return _profile_notifications_redirect(user)
        form = TelegramDefaultAccountForm(
            request.POST,
            instance=connection,
            user=user,
        )
        if form.is_valid():
            form.save()
            messages.success(
                request,
                _('Счёт по умолчанию для Telegram сохранён.'),
            )
            return _profile_notifications_redirect(user)
        context = profile_page_context(
            request,
            tab='notifications',
            telegram_default_account_form=form,
        )
        return render(request, 'users/profile.html', context)


class FamilyTelegramLinkGenerateView(LoginRequiredMixin, View):
    def post(self, request: HttpRequest, group_pk: int) -> HttpResponse:
        user = cast('User', request.user)
        group = get_object_or_404(Group, pk=group_pk)
        family_service = _family_telegram_chat_service(request)
        family_service.require_owner(user, group)
        if not family_service.is_configured():
            messages.error(
                request,
                _('Telegram-бот не настроен на сервере.'),
            )
            return _profile_notifications_redirect(user)
        raw_token, token_obj, deep_link = family_service.create_link_token(
            user,
            group,
        )
        request.session[constants.SESSION_KEY_FAMILY_TELEGRAM_LINK] = {
            'group_id': group.pk,
            'group_name': group.name,
            'token': raw_token,
            'deep_link': deep_link,
            'expires_at': token_obj.expires_at.isoformat(),
        }
        return _profile_notifications_redirect(user)


class FamilyTelegramToggleAlertsView(LoginRequiredMixin, View):
    def post(
        self,
        request: HttpRequest,
        group_pk: int,
    ) -> HttpResponseRedirect:
        user = cast('User', request.user)
        group = get_object_or_404(Group, pk=group_pk)
        family_service = _family_telegram_chat_service(request)
        family_service.require_owner(user, group)
        form = FamilyTelegramAlertsToggleForm(request.POST)
        if not form.is_valid():
            messages.error(
                request,
                _('Не удалось изменить настройки семейного чата.'),
            )
            return _profile_notifications_redirect(user)
        cleaned_data = form.cleaned_data
        if 'send_family_alerts' in request.POST:
            enabled = cleaned_data['send_family_alerts'] == '1'
            updated = family_service.set_send_family_alerts(
                user,
                group,
                enabled=enabled,
            )
            if updated is None:
                messages.error(request, _('Семейный чат не подключён.'))
            elif enabled:
                messages.success(
                    request,
                    _(
                        'Критичные семейные уведомления для чата включены.',
                    ),
                )
            else:
                messages.success(
                    request,
                    _(
                        'Критичные семейные уведомления для чата выключены.',
                    ),
                )
        if 'send_new_login_alerts' in request.POST:
            new_login_enabled = cleaned_data['send_new_login_alerts'] == '1'
            updated = family_service.set_send_new_login_alerts(
                user,
                group,
                enabled=new_login_enabled,
            )
            if updated is None:
                messages.error(request, _('Семейный чат не подключён.'))
            elif new_login_enabled:
                messages.success(
                    request,
                    _(
                        'Оповещения о входах с новых устройств для чата '
                        'включены.',
                    ),
                )
            else:
                messages.success(
                    request,
                    _(
                        'Оповещения о входах с новых устройств для чата '
                        'выключены.',
                    ),
                )
        return _profile_notifications_redirect(user)


class FamilyTelegramDisconnectView(LoginRequiredMixin, View):
    def post(
        self,
        request: HttpRequest,
        group_pk: int,
    ) -> HttpResponseRedirect:
        user = cast('User', request.user)
        group = get_object_or_404(Group, pk=group_pk)
        family_service = _family_telegram_chat_service(request)
        family_service.disconnect(user, group)
        messages.success(request, _('Семейный чат Telegram отвязан.'))
        return _profile_notifications_redirect(user)


logger = logging.getLogger(__name__)


class SuperuserTelegramWebhookBaseView(
    LoginRequiredMixin,
    UserPassesTestMixin,
    View,
):
    def test_func(self) -> bool:
        return bool(self.request.user.is_superuser)

    def handle_no_permission(self) -> HttpResponseRedirect:
        if self.request.user.is_authenticated:
            raise PermissionDenied
        return super().handle_no_permission()


class TelegramWebhookStatusView(SuperuserTelegramWebhookBaseView):
    def post(self, request: HttpRequest) -> HttpResponseRedirect:
        user = cast('User', request.user)
        service = _telegram_webhook_admin_service(request)
        status_data = service.get_status(include_live=True)
        if status_data['live_error']:
            logger.warning(
                'telegram_webhook_status_failed',
                extra={'error': status_data['live_error']},
            )
            status_data = {**status_data, 'live_error': 'api_error'}
            messages.error(
                request,
                _('Не удалось получить статус Telegram webhook.'),
            )
        else:
            messages.success(
                request,
                _('Статус Telegram webhook обновлён.'),
            )
        request.session[constants.SESSION_KEY_TELEGRAM_WEBHOOK_INFO] = (
            status_data
        )
        return _profile_notifications_redirect(user)


class TelegramWebhookRegisterView(SuperuserTelegramWebhookBaseView):
    def post(self, request: HttpRequest) -> HttpResponseRedirect:
        user = cast('User', request.user)
        service = _telegram_webhook_admin_service(request)
        try:
            webhook_url = service.register_webhook()
        except TelegramWebhookConfigError as exc:
            logger.warning(
                'telegram_webhook_register_config_error',
                extra={'error': str(exc)},
            )
            messages.error(
                request,
                _(
                    'Не удалось зарегистрировать Telegram webhook: '
                    'проверьте настройки сервера (HTTPS BASE_URL, токен, '
                    'секрет).',
                ),
            )
        except TelegramBotAPIError as exc:
            logger.warning(
                'telegram_webhook_register_api_error',
                extra={'status_code': exc.status_code},
            )
            messages.error(
                request,
                _('Не удалось зарегистрировать Telegram webhook.'),
            )
        else:
            messages.success(
                request,
                _('Telegram webhook зарегистрирован: %(url)s')
                % {'url': webhook_url},
            )
        return _profile_notifications_redirect(user)


class TelegramWebhookDeleteView(SuperuserTelegramWebhookBaseView):
    def post(self, request: HttpRequest) -> HttpResponseRedirect:
        user = cast('User', request.user)
        service = _telegram_webhook_admin_service(request)
        try:
            service.delete_webhook()
        except TelegramWebhookConfigError as exc:
            logger.warning(
                'telegram_webhook_delete_config_error',
                extra={'error': str(exc)},
            )
            messages.error(
                request,
                _(
                    'Не удалось удалить Telegram webhook: '
                    'проверьте настройки сервера.',
                ),
            )
        except TelegramBotAPIError as exc:
            logger.warning(
                'telegram_webhook_delete_api_error',
                extra={'status_code': exc.status_code},
            )
            messages.error(
                request,
                _('Не удалось удалить Telegram webhook.'),
            )
        else:
            messages.success(
                request,
                _('Telegram webhook удалён.'),
            )
        return _profile_notifications_redirect(user)

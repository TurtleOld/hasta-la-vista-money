import json
from csv import writer
from dataclasses import replace
from datetime import datetime
from functools import partial
from io import StringIO
from typing import TYPE_CHECKING, Any, Final, cast

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.forms import BaseForm
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
)
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.translation import gettext
from django.views import View
from django.views.generic import TemplateView, UpdateView

from hasta_la_vista_money import constants
from hasta_la_vista_money.custom_mixin import CustomSuccessURLUserMixin
from hasta_la_vista_money.finance_account.analytics_currency import (
    AnalyticsCurrency,
    get_analytics_currency,
)
from hasta_la_vista_money.notifications.forms import (
    NotificationPreferencesForm,
    TelegramDefaultAccountForm,
)
from hasta_la_vista_money.users.forms import (
    UpdateUserForm,
)
from hasta_la_vista_money.users.models import (
    FamilyGroupMembership,
    User,
)
from hasta_la_vista_money.users.services.cache import (
    invalidate_user_detailed_statistics_cache,
)
from hasta_la_vista_money.users.services.detailed_statistics import (
    StatisticsFilters,
    _resolve_statistics_members,
    get_user_detailed_statistics,
)
from hasta_la_vista_money.users.services.export import (
    escape_csv_cell,
    get_user_export_data,
)
from hasta_la_vista_money.users.services.groups import (
    get_family_groups,
    readable_users,
)
from hasta_la_vista_money.users.services.profile import update_user_profile
from hasta_la_vista_money.users.services.theme import (
    VALID_THEMES,
    set_user_theme,
)
from hasta_la_vista_money.users.timezones import get_available_timezones

if TYPE_CHECKING:
    from hasta_la_vista_money.core.types import RequestWithContainer


_STATISTICS_TABS: Final = (
    'monthly',
    'operations',
    'transfers',
    'categories',
    'creditcards',
    'budgets',
    'calendar',
)
_PROFILE_TABS: Final = ('personal', 'settings', 'notifications')


def _statistics_tab(request: HttpRequest) -> str:
    """Open the requested tab, unknown names fall back to the monthly one."""
    tab = request.GET.get('tab', '')
    return tab if tab in _STATISTICS_TABS else 'monthly'


def _statistics_filter(
    request: HttpRequest,
    user: User,
) -> tuple[StatisticsFilters, AnalyticsCurrency]:
    """Filters from GET with the currency resolved as analytics currency."""
    stats_filter = StatisticsFilters.from_query(request.GET)
    analytics_currency = get_analytics_currency(
        request,
        _resolve_statistics_members(user, stats_filter),
    )
    return (
        replace(stats_filter, currency=analytics_currency.currency),
        analytics_currency,
    )


def _deserialize_link_data(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    expires_at = raw.get('expires_at')
    if isinstance(expires_at, str):
        return {**raw, 'expires_at': datetime.fromisoformat(expires_at)}
    return raw


def profile_page_context(
    request: HttpRequest,
    *,
    preferences_form: NotificationPreferencesForm | None = None,
    tab: str | None = None,
    telegram_link_data: dict[str, Any] | None = None,
    telegram_webhook_status: dict[str, Any] | None = None,
    telegram_default_account_form: TelegramDefaultAccountForm | None = None,
    family_telegram_link_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    user = cast('User', request.user)
    container = cast('RequestWithContainer', request).container
    statistics_service = container.users.user_statistics_service()
    user_statistics = statistics_service.get_user_statistics(
        user,
        get_analytics_currency(request, [user]).currency,
    )
    family_groups = get_family_groups(user, request)
    owned_family_group_ids = [
        group['id']
        for group in family_groups
        if group['role'] == FamilyGroupMembership.Role.OWNER
    ]
    family_chat_service = container.notifications.family_telegram_chat_service()
    family_chats_by_group = family_chat_service.get_chats_for_groups(
        owned_family_group_ids,
    )
    family_telegram_entries = [
        {
            'group_id': group['id'],
            'group_name': group['name'],
            'chat': family_chats_by_group.get(group['id']),
        }
        for group in family_groups
        if group['role'] == FamilyGroupMembership.Role.OWNER
    ]
    notification_service = container.notifications.notification_service()
    preferences = notification_service.get_preferences(user)
    telegram_link_service = container.notifications.telegram_link_service()
    telegram_configured = telegram_link_service.is_configured()
    telegram_connection = (
        telegram_link_service.get_connection(user)
        if telegram_configured
        else None
    )
    default_account_form: TelegramDefaultAccountForm | None = (
        telegram_default_account_form
    )
    if default_account_form is None and telegram_connection is not None:
        default_account_form = TelegramDefaultAccountForm(
            instance=telegram_connection,
            user=user,
        )
    if telegram_link_data is None:
        telegram_link_data = _deserialize_link_data(
            request.session.pop(constants.SESSION_KEY_TELEGRAM_LINK, None),
        )
    if family_telegram_link_data is None:
        family_telegram_link_data = _deserialize_link_data(
            request.session.pop(
                constants.SESSION_KEY_FAMILY_TELEGRAM_LINK,
                None,
            ),
        )
    webhook_status: dict[str, Any] | None = telegram_webhook_status
    if webhook_status is None and user.is_superuser:
        webhook_status = request.session.pop(
            constants.SESSION_KEY_TELEGRAM_WEBHOOK_INFO,
            None,
        )
    if webhook_status is None and user.is_superuser:
        webhook_admin_service = (
            container.notifications.telegram_webhook_admin_service()
        )
        webhook_status = webhook_admin_service.get_status(include_live=False)
    requested_tab = tab if tab is not None else request.GET.get('tab', '')
    profile_tab = (
        requested_tab if requested_tab in _PROFILE_TABS else 'personal'
    )
    return {
        'user_update': UpdateUserForm(instance=user),
        'user_update_pass_form': PasswordChangeForm(user=user),
        'user_statistics': user_statistics,
        'user': user,
        'family_groups': family_groups,
        'has_owned_family_groups': any(
            group['role'] == FamilyGroupMembership.Role.OWNER
            for group in family_groups
        ),
        'timezone_choices': get_available_timezones(),
        'profile_tab': profile_tab,
        'notification_preferences_form': (
            preferences_form
            or NotificationPreferencesForm(instance=preferences)
        ),
        'email_configured': bool(settings.EMAIL_HOST),
        'telegram_configured': telegram_configured,
        'telegram_connection': telegram_connection,
        'telegram_default_account_form': default_account_form,
        'telegram_link_data': telegram_link_data,
        'family_telegram_entries': family_telegram_entries,
        'family_telegram_link_data': family_telegram_link_data,
        'telegram_webhook_status': webhook_status,
        'timezone_name': user.timezone_name,
    }


class ListUsers(
    LoginRequiredMixin,
    SuccessMessageMixin[BaseForm],
    TemplateView,
):
    model = User
    template_name = 'users/profile.html'
    context_object_name = 'users'
    no_permission_url = reverse_lazy('login')

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context.update(profile_page_context(self.request))
        return context


class UpdateUserView(
    LoginRequiredMixin,
    CustomSuccessURLUserMixin,
    SuccessMessageMixin[UpdateUserForm],
    UpdateView[User, UpdateUserForm],
):
    model = User
    template_name = 'users/profile.html'
    form_class = UpdateUserForm
    success_message = constants.SUCCESS_MESSAGE_CHANGED_PROFILE

    def get_object(self, queryset: Any = None) -> User:
        return cast('User', self.request.user)

    def get_form(self, form_class: Any = None) -> UpdateUserForm:
        form = super().get_form(form_class)
        form.instance = cast('User', self.request.user)
        return form

    def post(
        self,
        request: HttpRequest,
        *args: Any,
        **kwargs: Any,
    ) -> JsonResponse:
        user_update = self.get_form()
        valid_form = (
            user_update.is_valid()
            and request.META.get('HTTP_X_REQUESTED_WITH') == 'XMLHttpRequest'
        )
        if valid_form:
            update_user_profile(user_update)
            messages.success(request, self.success_message)
            response_data = {'success': True, 'errors': {}}
        else:
            response_data = {'success': False, 'errors': user_update.errors}
        return JsonResponse(response_data)


class ExportUserDataView(LoginRequiredMixin, View):
    """View for exporting user data.

    Provides JSON export of all user financial data including accounts,
    expenses, income, and receipts.
    """

    def get(
        self,
        request: HttpRequest,
    ) -> HttpResponse:
        if not isinstance(request.user, User):
            return HttpResponse('Unauthorized', status=401)
        users = readable_users(request.user, request.GET.get('group_id'))
        if not users:
            raise Http404(gettext('Группа не найдена'))
        user_data = get_user_export_data(request.user, users)
        response = HttpResponse(
            json.dumps(user_data, ensure_ascii=False, indent=2, default=str),
            content_type='application/json',
        )
        response['Content-Disposition'] = (
            'attachment; filename="user_data_{}_{}.json"'.format(
                request.user.username,
                timezone.now().strftime('%Y%m%d'),
            )
        )
        return response


class UserStatisticsView(LoginRequiredMixin, TemplateView):
    """View for user detailed statistics.

    Displays comprehensive user statistics including monthly data,
    top categories, and financial overview.
    """

    template_name = 'users/statistics.html'

    def get(
        self,
        request: HttpRequest,
        *args: Any,
        **kwargs: Any,
    ) -> HttpResponse:
        if request.GET.get('refresh') == '1' and isinstance(
            request.user,
            User,
        ):
            invalidate_user_detailed_statistics_cache(request.user.pk)
            query = request.GET.copy()
            query.pop('refresh', None)
            redirect_url = request.path
            if query:
                redirect_url = f'{redirect_url}?{query.urlencode()}'
            return HttpResponseRedirect(redirect_url)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context['statistics_tab'] = _statistics_tab(self.request)
        user = self.request.user
        request_with_container = cast('RequestWithContainer', self.request)
        if isinstance(user, User):
            statistics_filter, analytics_currency = _statistics_filter(
                self.request,
                user,
            )
            context['analytics_currency'] = analytics_currency
            context.update(
                get_user_detailed_statistics(
                    user,
                    container=request_with_container.container,
                    stats_filter=statistics_filter,
                    request=self.request,
                ).items(),
            )
        return context


def _write_safe_row(csv_writer: Any, row: list[object]) -> None:
    csv_writer.writerow([escape_csv_cell(cell) for cell in row])


class UserStatisticsExportView(LoginRequiredMixin, View):
    """Export the currently filtered statistics slice as CSV."""

    def get(self, request: HttpRequest) -> HttpResponse:
        user = request.user
        if not isinstance(user, User):
            return HttpResponse('Unauthorized', status=401)

        request_with_container = cast('RequestWithContainer', request)
        statistics_filter, _ = _statistics_filter(request, user)
        stats = get_user_detailed_statistics(
            user,
            container=request_with_container.container,
            stats_filter=statistics_filter,
            request=request,
        )

        buffer = StringIO()
        csv_writer = writer(buffer)
        write_row = partial(_write_safe_row, csv_writer)
        write_row(
            [
                gettext('Раздел'),
                gettext('Дата/период'),
                gettext('Тип'),
                gettext('Описание'),
                gettext('Сумма'),
            ],
        )
        for month in stats['months_data']:
            write_row(
                [
                    gettext('Месяцы'),
                    month['month'],
                    gettext('Доходы'),
                    gettext('Факт'),
                    month['income'],
                ],
            )
            write_row(
                [
                    gettext('Месяцы'),
                    month['month'],
                    gettext('Расходы'),
                    gettext('Факт'),
                    month['expenses'],
                ],
            )
            write_row(
                [
                    gettext('Месяцы'),
                    month['month'],
                    gettext('Сбережения'),
                    gettext('Факт'),
                    month['savings'],
                ],
            )

        for item in stats['income_expense']:
            write_row(
                [
                    gettext('Операции'),
                    item['date'],
                    item['type'],
                    '{} / {} / {}'.format(
                        item['category__name'],
                        item['account__name_account'],
                        item['user__username'],
                    ),
                    item['amount'],
                ],
            )

        for receipt in stats['receipt_page'].paginator.object_list:
            write_row(
                [
                    gettext('Чеки'),
                    receipt.receipt_date,
                    'receipt',
                    '{} / {} / {}'.format(
                        receipt.seller.name_seller if receipt.seller else '',
                        receipt.account.name_account,
                        receipt.user.username,
                    ),
                    receipt.total_sum,
                ],
            )

        for event in stats['payment_calendar']:
            write_row(
                [
                    gettext('Календарь'),
                    event['date'],
                    # The direction is what a waiting date of a recurring
                    # operation says about the money; the other kinds keep
                    # their own code.
                    event.get('movement_type') or event['type'],
                    event['title'],
                    event['amount'],
                ],
            )

        response = HttpResponse(buffer.getvalue(), content_type='text/csv')
        response['Content-Disposition'] = (
            'attachment; filename="statistics_{}_{}.csv"'.format(
                user.username,
                timezone.now().strftime('%Y%m%d'),
            )
        )
        return response


class SwitchThemeView(LoginRequiredMixin, View):
    def post(
        self,
        request: HttpRequest,
    ) -> JsonResponse:
        try:
            user_pk = request.user.pk
            if user_pk is None:
                return JsonResponse(
                    {'success': False, 'error': 'User not authenticated'},
                    status=401,
                )
            user = User.objects.get(pk=user_pk)
            data = json.loads(request.body)
            theme = data.get('theme', 'auto')

            if theme not in VALID_THEMES:
                return JsonResponse(
                    {'success': False, 'error': 'Invalid theme'},
                    status=400,
                )

            set_user_theme(user, theme)
            return JsonResponse({'success': True, 'theme': theme})
        except json.JSONDecodeError:
            return JsonResponse(
                {'success': False, 'error': 'Invalid JSON'},
                status=400,
            )
        except User.DoesNotExist:
            return JsonResponse(
                {'success': False, 'error': 'User not found'},
                status=404,
            )

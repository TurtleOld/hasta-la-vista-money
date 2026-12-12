"""Views of the recurring operations screen.

The screen reads with the family reading scope and writes only its
owner's own records: nothing here changes an account balance.
"""

from datetime import date
from typing import TYPE_CHECKING, Any, Final, cast
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.decorators.http import require_POST
from django.views.generic import FormView, TemplateView
from django_stubs_ext import StrOrPromise

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.ids import positive_int
from hasta_la_vista_money.recurring.forms import (
    PlannedOperationConfirmForm,
    PlannedOperationLinkForm,
    RecurringOperationEditForm,
    RecurringOperationForm,
    RecurringResumeForm,
    SchedulePreviewForm,
)
from hasta_la_vista_money.recurring.models import (
    FrequencyUnit,
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
    RecurringOperationStatus,
    RollRule,
    StopRule,
)
from hasta_la_vista_money.recurring.protocols import (
    PlannedMatchServiceProtocol,
    PlannedOperationActionServiceProtocol,
    RecurringOperationServiceProtocol,
)
from hasta_la_vista_money.system.models import AuditOperationKind
from hasta_la_vista_money.system.services.audit_context import audit_operation
from hasta_la_vista_money.users.services.groups import readable_users

if TYPE_CHECKING:
    from collections.abc import Sequence

    from hasta_la_vista_money.core.types import RequestWithContainer
    from hasta_la_vista_money.recurring.schedule import Occurrence
    from hasta_la_vista_money.users.models import User

DEFAULT_STATUS_FILTER: Final = 'expected'
STATUS_FILTERS: Final[dict[str, tuple[str, ...]]] = {
    'expected': (PlannedOperationStatus.EXPECTED,),
    'fulfilled': (PlannedOperationStatus.FULFILLED,),
    'skipped': (PlannedOperationStatus.SKIPPED,),
}
STATUS_CHIP_LABELS: Final[dict[str, StrOrPromise]] = {
    'expected': _('Ожидаемые'),
    'fulfilled': _('Выполненные'),
    'skipped': _('Пропущенные'),
}
DEFAULT_RULES_FILTER: Final = 'active'
RULES_FILTERS: Final[dict[str, str | None]] = {
    'all': None,
    'active': RecurringOperationStatus.ACTIVE,
    'paused': RecurringOperationStatus.PAUSED,
}
RULES_CHIP_LABELS: Final[dict[str, StrOrPromise]] = {
    'all': _('Все'),
    'active': _('Активные'),
    'paused': _('На паузе'),
}
TYPE_FILTERS: Final[frozenset[str]] = frozenset({'expense', 'income'})
WINDOW_FILTERS: Final[dict[str, int]] = {
    '30': 30,
    '90': 90,
}


def _chips(
    current: str,
    labels: dict[str, StrOrPromise],
    query: dict[str, str],
    key: str,
) -> list[dict[str, Any]]:
    """Filter chips, each linking to the same screen with one value set."""
    return [
        {
            'label': str(label),
            'is_active': name == current,
            'url': '?' + urlencode({**query, key: name}),
        }
        for name, label in labels.items()
    ]


def _service(request: HttpRequest) -> RecurringOperationServiceProtocol:
    """Resolve the recurring service through the request container."""
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'RecurringOperationServiceProtocol',
        request_with_container.container.recurring.recurring_operation_service(),
    )


def _actions(request: HttpRequest) -> PlannedOperationActionServiceProtocol:
    """Resolve the planned-date action service through the container."""
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'PlannedOperationActionServiceProtocol',
        request_with_container.container.recurring.planned_operation_action_service(),
    )


def _matches(request: HttpRequest) -> PlannedMatchServiceProtocol:
    """Resolve the matching service through the request container."""
    request_with_container = cast('RequestWithContainer', request)
    return cast(
        'PlannedMatchServiceProtocol',
        request_with_container.container.recurring.planned_match_service(),
    )


def _planned_date(request: HttpRequest, planned_id: int) -> PlannedOperation:
    """One planned date of the current user, or a 404 for everyone else."""
    user = cast('User', request.user)
    return get_object_or_404(
        PlannedOperation.objects.select_related(
            'recurring',
            'recurring__account',
            'recurring__category',
            'account',
            'transaction',
        ).filter(recurring__user=user),
        pk=planned_id,
    )


def _error_text(error: Exception) -> str:
    """One readable line out of a validation or permission error."""
    if isinstance(error, ValidationError):
        return ' '.join(str(message) for message in error.messages)
    return str(error)


def _search(request: HttpRequest) -> str:
    return request.GET.get('q', '').strip()


def _page(request: HttpRequest) -> int:
    """The page of the movement list asked for, never a broken one."""
    page = positive_int(request.GET.get('page', '1'))
    if page is None or page > constants.RECURRING_LINK_MAX_PAGE:
        return 1
    return page


def _link_context(
    request: HttpRequest,
    planned: PlannedOperation,
    search: str,
    page: int,
) -> dict[str, Any]:
    """The movement pick: one page of the list and the search text."""
    user = cast('User', request.user)
    candidates = _actions(request).candidates(
        user,
        planned.pk,
        search,
        page,
    )
    return {
        'planned': planned,
        'search': search,
        'page': candidates.page,
        'has_more': candidates.has_more,
        'form': PlannedOperationLinkForm(
            user=user,
            candidates=candidates,
        ),
    }


def _form_error_text(form: Any) -> str:
    """Join every error of a rejected form into one message."""
    return ' '.join(
        str(message) for errors in form.errors.values() for message in errors
    )


def _back_to_list() -> HttpResponse:
    return redirect(reverse('recurring:list'))


def _today() -> date:
    return timezone.localdate()


def _owned_operation(request: HttpRequest, pk: int) -> RecurringOperation:
    """The owner's own schedule; anybody else's is not found."""
    user = cast('User', request.user)
    return get_object_or_404(_service(request).get_owned(user), pk=pk)


def _dates_are_certain(dates: 'Sequence[Occurrence]') -> bool:
    """Whether the calendar certified every date it was asked about."""
    return not any(item.is_tentative for item in dates)


def _uses_calendar(roll_rule: str) -> bool:
    """Whether the dates depend on the production calendar at all."""
    return roll_rule != RollRule.NONE


def _preview_defaults(today: date) -> dict[str, Any]:
    """The schedule a rule gets before the user changes anything."""
    return {
        'start_date': today,
        'interval': constants.ONE,
        'frequency_unit': FrequencyUnit.MONTHS,
        'roll_rule': RollRule.NONE,
        'stop_rule': StopRule.NEVER,
        'stop_date': None,
        'repeat_count': None,
    }


class RecurringListView(LoginRequiredMixin, TemplateView):
    """Overdue and upcoming planned dates next to the rules."""

    template_name = 'recurring/recurring_list.html'

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        user = cast('User', self.request.user)
        group_id = self.request.GET.get('group_id') or 'my'
        status_filter = self.request.GET.get('status', DEFAULT_STATUS_FILTER)
        if status_filter not in STATUS_FILTERS:
            status_filter = DEFAULT_STATUS_FILTER
        rules_filter = self.request.GET.get('rules', DEFAULT_RULES_FILTER)
        if rules_filter not in RULES_FILTERS:
            rules_filter = DEFAULT_RULES_FILTER
        search_query = _search(self.request)
        type_filter = self.request.GET.get('type', '').strip()
        if type_filter not in TYPE_FILTERS:
            type_filter = ''
        window_filter = self.request.GET.get('window', '').strip()
        window_days = WINDOW_FILTERS.get(window_filter)
        if window_days is None:
            window_filter = ''
        readable = readable_users(user, group_id)
        today = _today()
        board = _service(self.request).build_board(
            users=readable,
            statuses=STATUS_FILTERS[status_filter],
            rule_status=RULES_FILTERS[rules_filter],
            today=today,
            search=search_query,
            movement_type=type_filter,
            window_days=window_days,
        )
        base_query: dict[str, str] = {
            'status': status_filter,
            'rules': rules_filter,
        }
        if group_id != 'my':
            base_query['group_id'] = group_id
        query = dict(base_query)
        if search_query:
            query['q'] = search_query
        if type_filter:
            query['type'] = type_filter
        if window_filter:
            query['window'] = window_filter
        context.update(
            {
                'board': board,
                'suggestions': _matches(self.request).suggestions(readable),
                'archived_account_message': (
                    constants.RECURRING_ARCHIVED_ACCOUNT_MESSAGE
                ),
                'search_query': search_query,
                'type_filter': type_filter,
                'window_filter': window_filter,
                'status_filter': status_filter,
                'rules_filter': rules_filter,
                'group_id': group_id,
                'has_active_filters': bool(
                    search_query or type_filter or window_filter,
                ),
                'reset_filters_url': '?' + urlencode(base_query),
                'status_chips': _chips(
                    status_filter,
                    STATUS_CHIP_LABELS,
                    query,
                    'status',
                ),
                'rule_chips': _chips(
                    rules_filter,
                    RULES_CHIP_LABELS,
                    query,
                    'rules',
                ),
            },
        )
        return context


class RecurringCreateView(LoginRequiredMixin, FormView[RecurringOperationForm]):
    """Create one recurring operation."""

    template_name = 'recurring/recurring_create.html'
    form_class = RecurringOperationForm

    def get_form_kwargs(self) -> dict[str, Any]:
        kwargs = super().get_form_kwargs()
        kwargs['user'] = cast('User', self.request.user)
        return kwargs

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        today = _today()
        dates = (
            _service(self.request).preview(_preview_defaults(today), today)
            if self.request.method == 'GET'
            else []
        )
        context.update(
            {
                'preview': dates,
                'preview_certain': _dates_are_certain(dates),
                'preview_uses_calendar': _uses_calendar(RollRule.NONE),
            },
        )
        return context

    def form_valid(self, form: RecurringOperationForm) -> HttpResponse:
        user = cast('User', self.request.user)
        with audit_operation(
            kind=AuditOperationKind.RECURRING_OPERATION,
        ):
            _service(self.request).create(user, form.cleaned_data)
        messages.success(
            self.request,
            _('Регулярная операция создана.'),
        )
        return redirect(reverse('recurring:list'))


class RecurringSchedulePreviewView(LoginRequiredMixin, View):
    """The next planned dates of a rule that is not saved yet."""

    def get(self, request: HttpRequest) -> HttpResponse:
        form = SchedulePreviewForm(request.GET)
        if not form.is_valid():
            return render(
                request,
                'recurring/partials/_schedule_preview.html',
                {
                    'is_incomplete': not request.GET.get('start_date'),
                    'errors': [
                        str(message)
                        for messages in form.errors.values()
                        for message in messages
                    ],
                },
            )
        dates = _service(request).preview(form.cleaned_data, _today())
        return render(
            request,
            'recurring/partials/_schedule_preview.html',
            {
                'dates': dates,
                'is_certain': _dates_are_certain(dates),
                'uses_calendar': _uses_calendar(form.cleaned_data['roll_rule']),
            },
        )


class RecurringEditView(
    LoginRequiredMixin,
    FormView[RecurringOperationEditForm],
):
    """Change the terms of a saved schedule."""

    template_name = 'recurring/recurring_edit.html'
    form_class = RecurringOperationEditForm
    operation: 'RecurringOperation | None' = None

    def get_operation(self) -> RecurringOperation:
        if self.operation is None:
            self.operation = _owned_operation(self.request, self.kwargs['pk'])
        return self.operation

    def get_form_kwargs(self) -> dict[str, Any]:
        kwargs = super().get_form_kwargs()
        kwargs['user'] = cast('User', self.request.user)
        kwargs['instance'] = self.get_operation()
        return kwargs

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        operation = self.get_operation()
        context.update(
            {
                'operation': operation,
                'archived_account_message': (
                    constants.RECURRING_ARCHIVED_ACCOUNT_MESSAGE
                ),
                'upcoming': _service(self.request).upcoming(
                    operation,
                    _today(),
                    limit=constants.RECURRING_PREVIEW_DATES_LIMIT,
                ),
            },
        )
        return context

    def form_valid(self, form: RecurringOperationEditForm) -> HttpResponse:
        try:
            with audit_operation(
                kind=AuditOperationKind.RECURRING_OPERATION,
            ):
                _service(self.request).update(
                    self.get_operation(),
                    form.cleaned_data,
                    _today(),
                )
        except ValidationError as error:
            form.add_error(None, error.message)
            return self.form_invalid(form)
        messages.success(
            self.request,
            constants.SUCCESS_MESSAGE_RECURRING_UPDATED,
        )
        return redirect(reverse('recurring:list'))


@method_decorator(require_POST, name='dispatch')
class RecurringPauseView(LoginRequiredMixin, View):
    """Stop planning future dates of an own schedule."""

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        operation = _owned_operation(request, pk)
        try:
            with audit_operation(
                kind=AuditOperationKind.RECURRING_OPERATION,
            ):
                _service(request).pause(operation, _today())
        except ValidationError as error:
            messages.error(request, error.message)
        else:
            messages.success(
                request,
                constants.SUCCESS_MESSAGE_RECURRING_PAUSED,
            )
        return redirect(reverse('recurring:list'))


class RecurringResumeView(
    LoginRequiredMixin,
    FormView[RecurringResumeForm],
):
    """Continue a paused schedule from a new first date."""

    template_name = 'recurring/recurring_resume.html'
    form_class = RecurringResumeForm
    operation: 'RecurringOperation | None' = None

    def get_operation(self) -> RecurringOperation:
        if self.operation is None:
            operation = _owned_operation(self.request, self.kwargs['pk'])
            if operation.status != RecurringOperationStatus.PAUSED:
                raise Http404
            self.operation = operation
        return self.operation

    def get_form_kwargs(self) -> dict[str, Any]:
        kwargs = super().get_form_kwargs()
        kwargs['today'] = _today()
        return kwargs

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        context['operation'] = self.get_operation()
        return context

    def form_valid(self, form: RecurringResumeForm) -> HttpResponse:
        operation = self.get_operation()
        try:
            with audit_operation(
                kind=AuditOperationKind.RECURRING_OPERATION,
            ):
                _service(self.request).resume(
                    operation,
                    form.cleaned_data['next_date'],
                    _today(),
                )
        except ValidationError as error:
            form.add_error(None, error.message)
            return self.form_invalid(form)
        messages.success(
            self.request,
            constants.SUCCESS_MESSAGE_RECURRING_RESUMED,
        )
        return redirect(reverse('recurring:list'))


@method_decorator(require_POST, name='dispatch')
class RecurringCompleteView(LoginRequiredMixin, View):
    """Finish an own schedule, keeping its past dates as history."""

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        operation = _owned_operation(request, pk)
        try:
            with audit_operation(
                kind=AuditOperationKind.RECURRING_OPERATION,
            ):
                _service(request).complete(operation, _today())
        except ValidationError as error:
            messages.error(request, error.message)
        else:
            messages.success(
                request,
                constants.SUCCESS_MESSAGE_RECURRING_COMPLETED,
            )
        return redirect(reverse('recurring:list'))


class PlannedOperationConfirmView(LoginRequiredMixin, View):
    """«Подтвердить»: open the compact confirmation, then conduct it."""

    modal_template = 'recurring/partials/_confirm_modal.html'

    def get(self, request: HttpRequest, pk: int) -> HttpResponse:
        planned = _planned_date(request, pk)
        user = cast('User', request.user)
        return render(
            request,
            self.modal_template,
            {
                'planned': planned,
                'form': PlannedOperationConfirmForm(
                    user=user,
                    planned=planned,
                ),
            },
        )

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        planned = _planned_date(request, pk)
        user = cast('User', request.user)
        form = PlannedOperationConfirmForm(
            request.POST,
            user=user,
            planned=planned,
        )
        if not form.is_valid():
            messages.error(request, _form_error_text(form))
            return _back_to_list()
        try:
            _actions(request).confirm(
                user,
                pk,
                form.as_action_values(),
            )
        except (ValidationError, PermissionDenied, ValueError) as error:
            messages.error(request, _error_text(error))
        else:
            messages.success(
                request,
                _('Плановая операция проведена.'),
            )
        return _back_to_list()


class PlannedOperationLinkCandidatesView(LoginRequiredMixin, View):
    """The searchable page of movements the linking dialog offers."""

    partial_template = 'recurring/partials/_link_candidates.html'

    def get(self, request: HttpRequest, pk: int) -> HttpResponse:
        planned = _planned_date(request, pk)
        return render(
            request,
            self.partial_template,
            _link_context(
                request,
                planned,
                _search(request),
                _page(request),
            ),
        )


class PlannedOperationLinkView(LoginRequiredMixin, View):
    """«Связать с операцией»: close a waiting date with an existing one.

    The dialog shows a page of suitable movements and lets the user search
    the rest; what the POST accepts is decided by the action service under
    a lock, so a movement that never fit into that page links just as well.
    """

    modal_template = 'recurring/partials/_link_modal.html'

    def get(self, request: HttpRequest, pk: int) -> HttpResponse:
        planned = _planned_date(request, pk)
        return render(
            request,
            self.modal_template,
            _link_context(
                request,
                planned,
                _search(request),
                _page(request),
            ),
        )

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        _planned_date(request, pk)
        user = cast('User', request.user)
        chosen = positive_int(request.POST.get('transaction', '').strip())
        if chosen is None:
            messages.error(
                request,
                _('Выберите операцию для связывания.'),
            )
            return _back_to_list()
        try:
            _actions(request).link(user, pk, chosen)
        except (ValidationError, PermissionDenied, ValueError) as error:
            messages.error(request, _error_text(error))
        else:
            messages.success(
                request,
                _('Плановая операция связана с выбранной операцией.'),
            )
        return _back_to_list()


class PlannedOperationSkipView(LoginRequiredMixin, View):
    """«Пропустить»: this period did not happen, no money is created."""

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        _planned_date(request, pk)
        try:
            _actions(request).skip(cast('User', request.user), pk)
        except (ValidationError, PermissionDenied) as error:
            messages.error(request, _error_text(error))
        else:
            messages.success(
                request,
                _('Плановая операция пропущена.'),
            )
        return _back_to_list()


class PlannedOperationRestoreView(LoginRequiredMixin, View):
    """«Вернуть в ожидаемые»: a skipped date is waiting again."""

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        _planned_date(request, pk)
        try:
            _actions(request).restore(cast('User', request.user), pk)
        except (ValidationError, PermissionDenied) as error:
            messages.error(request, _error_text(error))
        else:
            messages.success(
                request,
                _('Плановая операция снова ожидаемая.'),
            )
        return _back_to_list()


class PlannedOperationUnlinkView(LoginRequiredMixin, View):
    """«Отвязать»: the movement stays, the date waits again."""

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        _planned_date(request, pk)
        try:
            _actions(request).unlink(cast('User', request.user), pk)
        except (ValidationError, PermissionDenied) as error:
            messages.error(request, _error_text(error))
        else:
            messages.success(
                request,
                _('Связь с операцией снята, плановая операция ожидает.'),
            )
        return _back_to_list()


class PlannedMatchDismissView(LoginRequiredMixin, View):
    """«Не оно»: the proposal is not the same payment, and never offered again.

    Nothing is linked and no money moves: the refusal is remembered, and
    the pair leaves the proposed block for good.
    """

    def post(self, request: HttpRequest, pk: int) -> HttpResponse:
        _planned_date(request, pk)
        movement_id = positive_int(
            request.POST.get('transaction', '').strip(),
        )
        if movement_id is None:
            messages.error(
                request,
                _('Выберите операцию, которая не относится к плановой.'),
            )
            return _back_to_list()
        try:
            _matches(request).dismiss(
                cast('User', request.user),
                pk,
                movement_id,
            )
        except (ValidationError, PermissionDenied) as error:
            messages.error(request, _error_text(error))
        else:
            messages.success(
                request,
                constants.RECURRING_MATCH_DISMISSED_MESSAGE,
            )
        return _back_to_list()

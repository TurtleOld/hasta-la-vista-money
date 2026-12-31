from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any, TypedDict, cast

from dateutil.relativedelta import relativedelta
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.generic import ListView
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from hasta_la_vista_money import constants
from hasta_la_vista_money.authentication.authentication import (
    CookieJWTAuthentication,
)
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.budget.presentation import build_budget_matrix_context
from hasta_la_vista_money.budget.services.budget import (
    MonthBudgetCategoryDict,
    MonthBudgetDict,
    get_categories,
)
from hasta_la_vista_money.core.ids import positive_int
from hasta_la_vista_money.finance_account.analytics_currency import (
    AnalyticsCurrency,
    get_analytics_currency,
)
from hasta_la_vista_money.transactions.models import Category
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.groups import (
    get_family_groups,
    readable_groups,
    readable_users,
)

if TYPE_CHECKING:
    from django.http import HttpRequest

    from hasta_la_vista_money.budget.repositories import BudgetRepository
    from hasta_la_vista_money.core.types import RequestWithContainer


class BudgetScopeChoiceDict(TypedDict):
    value: str
    label: str


class BudgetOwnerChoiceDict(TypedDict):
    value: str
    label: str


class OverallProgressDict(TypedDict):
    limit: Decimal
    fact: Decimal
    remaining: Decimal | None
    percent: float
    progress_width: float
    status: str
    alert_threshold: int


class BudgetPageContextDict(TypedDict):
    user: User
    months: list[date]
    expense_categories: list[Category]
    income_categories: list[Category]
    scope_users: list[User]
    budget_scope: str
    budget_scope_choices: list[BudgetScopeChoiceDict]
    selected_group_id: str | None
    analytics_currency: AnalyticsCurrency


def _normalize_budget_scope(value: str | None) -> str:
    if value == 'family':
        return 'family'
    return 'my'


def _explicit_budget_scope(request: Any) -> str | None:
    raw_scope = request.GET.get('scope')
    request_data = getattr(request, 'data', None)
    request_data_get = getattr(request_data, 'get', None)
    if raw_scope is None and callable(request_data_get):
        raw_scope = request_data_get('scope')
    if raw_scope is None:
        return None
    return _normalize_budget_scope(str(raw_scope))


def _requested_budget_scope(request: Any) -> str:
    return _explicit_budget_scope(request) or 'my'


def _validate_requested_budget_scope(
    request: Any,
    budget_scope: str,
) -> None:
    if (
        _requested_budget_scope(request) == 'family'
        and budget_scope != 'family'
    ):
        raise ValidationError(_('Семейная группа недоступна.'))


def _scope_choices(
    user: User,
    request: Any,
) -> list[BudgetScopeChoiceDict]:
    family_groups = get_family_groups(user, request)
    choices: list[BudgetScopeChoiceDict] = [
        {'value': 'my', 'label': _('Мой бюджет')},
    ]
    if family_groups:
        choices.append({'value': 'family', 'label': _('Семья')})
    return choices


def _raw_group_id(request: Any) -> Any:
    raw_group_id = request.GET.get('group_id')
    request_data = getattr(request, 'data', None)
    request_data_get = getattr(request_data, 'get', None)
    if raw_group_id is None and callable(request_data_get):
        raw_group_id = request_data_get('group_id')
    return raw_group_id


def _selected_group_pk(request: Any) -> int | None:
    raw_group_id = _raw_group_id(request)
    if raw_group_id is None:
        return None
    return positive_int(str(raw_group_id))


def _selected_group(
    user: User,
    selected_group_id: str | None,
) -> Group | None:
    if selected_group_id is None:
        return None
    group_pk = positive_int(selected_group_id)
    if group_pk is None:
        return None
    return readable_groups(user).filter(pk=group_pk).first()


def _budget_group(
    user: User,
    budget_scope: str,
    selected_group_id: str | None,
) -> Group | None:
    group = _selected_group(user, selected_group_id)
    if group is not None:
        return group
    if budget_scope == 'family':
        groups = list(readable_groups(user))
        if len(groups) == 1:
            return groups[0]
    return None


def _explicit_budget_group(user: User, request: Any) -> Group | None:
    raw_group_id = _raw_group_id(request)
    if raw_group_id is None or raw_group_id == '':
        return None
    group_pk = positive_int(str(raw_group_id))
    group = (
        readable_groups(user).filter(pk=group_pk).first()
        if group_pk is not None
        else None
    )
    if group is None:
        raise ValidationError(_('Группа не найдена или недоступна.'))
    return group


def _budget_group_for_write(
    user: User,
    budget_scope: str,
    request: Any,
) -> Group | None:
    group = _explicit_budget_group(user, request)
    if group is not None:
        return group
    is_family_request = (
        budget_scope == 'family' or _requested_budget_scope(request) == 'family'
    )
    if not is_family_request:
        return None
    groups = list(readable_groups(user))
    if len(groups) == 1:
        return groups[0]
    raise ValidationError(
        _('Выберите семейную группу для общего лимита.'),
    )


def _parse_api_month(raw: str) -> date:
    try:
        value = date.fromisoformat(raw)
    except ValueError:
        try:
            value = date.fromisoformat(f'{raw}-01')
        except ValueError as error:
            raise DRFValidationError(
                detail=_(
                    'Неверный формат месяца. Ожидается ГГГГ-ММ или ГГГГ-ММ-ДД',
                ),
                code='invalid_month_format',
            ) from error
    return value.replace(day=1)


def _month_index(value: date) -> int:
    return (value.year - 1) * constants.MONTHS_IN_YEAR + value.month - 1


def _date_from_month_index(index: int) -> date:
    year = index // constants.MONTHS_IN_YEAR + 1
    month = index % constants.MONTHS_IN_YEAR + 1
    return date(year, month, 1)


def _months_between(start: date, end: date) -> list[date]:
    if start > end:
        raise DRFValidationError(
            detail=_('Начало диапазона не может быть позже его окончания'),
            code='invalid_month_range',
        )
    start_index = _month_index(start)
    end_index = _month_index(end)
    count = end_index - start_index + 1
    if count > constants.BUDGET_API_MAX_MONTH_RANGE:
        raise DRFValidationError(
            detail=_('Слишком большой диапазон месяцев'),
            code='month_range_too_large',
        )
    return [
        _date_from_month_index(index)
        for index in range(start_index, end_index + 1)
    ]


def _budget_api_months(
    request: Any,
    budget_repository: 'BudgetRepository',
    scope_users: list[User],
    selected_group: Group | None,
) -> list[date]:
    params = request.query_params
    start_raw = params.get('start') or params.get('date_from')
    end_raw = params.get('end') or params.get('date_to')
    if start_raw or end_raw:
        if not start_raw or not end_raw:
            raise DRFValidationError(
                detail=_('Укажите начало и конец диапазона'),
                code='invalid_month_range',
            )
        return _months_between(
            _parse_api_month(str(start_raw)),
            _parse_api_month(str(end_raw)),
        )
    month_raw = params.get('month')
    if month_raw:
        month = _parse_api_month(str(month_raw))
        range_raw = params.get('range')
        if range_raw:
            try:
                range_count = int(str(range_raw))
            except ValueError as error:
                raise DRFValidationError(
                    detail=_('Недопустимое значение диапазона'),
                    code='invalid_range',
                ) from error
            if range_count < 1:
                raise DRFValidationError(
                    detail=_(
                        'Диапазон должен быть положительным числом месяцев',
                    ),
                    code='invalid_range',
                )
            if range_count > constants.BUDGET_API_MAX_MONTH_RANGE:
                raise DRFValidationError(
                    detail=_('Слишком большой диапазон месяцев'),
                    code='month_range_too_large',
                )
            month_index = _month_index(month)
            start_index = month_index - range_count + 1
            if start_index < 0:
                raise DRFValidationError(
                    detail=_(
                        'Диапазон месяцев выходит за минимально допустимую '
                        'дату',
                    ),
                    code='invalid_month_range',
                )
            return [
                _date_from_month_index(index)
                for index in range(start_index, month_index + 1)
            ]
        return [month]
    return budget_repository.get_periods(
        scope_users,
        group=selected_group,
    )


def _remember_budget_scope(request: Any, scope: str) -> None:
    session = getattr(request, 'session', None)
    if session is not None:
        session[constants.BUDGET_SCOPE_SESSION_KEY] = scope


def _resolve_budget_scope(
    user: User,
    request: Any,
) -> tuple[str, list[User], list[BudgetScopeChoiceDict], str | None]:
    choices = _scope_choices(user, request)
    allowed_scopes = {choice['value'] for choice in choices}
    explicit_scope = _explicit_budget_scope(request)
    is_get = getattr(request, 'method', 'GET') == 'GET'
    if explicit_scope is not None:
        scope = explicit_scope if explicit_scope in allowed_scopes else 'my'
    else:
        session = getattr(request, 'session', None)
        stored = (
            session.get(constants.BUDGET_SCOPE_SESSION_KEY)
            if session is not None and is_get
            else None
        )
        scope = stored if stored in allowed_scopes else 'my'
    group_pk = _selected_group_pk(request)
    if group_pk is not None:
        group_users = readable_users(user, str(group_pk))
        if group_users:
            group_scope = 'family' if 'family' in allowed_scopes else scope
            if is_get:
                _remember_budget_scope(request, group_scope)
            return group_scope, group_users, choices, str(group_pk)
    if is_get and explicit_scope in allowed_scopes:
        _remember_budget_scope(request, scope)
    scope_users = readable_users(user, scope)
    return scope, scope_users, choices, None


def parse_budget_month(value: object) -> date | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        parsed = (
            date.fromisoformat(f'{raw}-01')
            if len(raw) == len('YYYY-MM')
            else date.fromisoformat(raw)
        )
    except ValueError:
        return None
    return parsed.replace(day=1)


def _selected_month(request: Any) -> date:
    return parse_budget_month(request.GET.get('month')) or (
        timezone.localdate().replace(day=1)
    )


def _shift_month(value: date, delta: int) -> date | None:
    try:
        return (value + relativedelta(months=delta)).replace(day=1)
    except (OverflowError, ValueError):
        return None


def _raw_owner(request: Any) -> Any:
    raw_owner = request.GET.get('owner')
    request_data = getattr(request, 'data', None)
    request_data_get = getattr(request_data, 'get', None)
    if raw_owner is None and callable(request_data_get):
        raw_owner = request_data_get('owner')
    return raw_owner


def _owner_choices(
    user: User,
    scope_users: list[User],
) -> list[BudgetOwnerChoiceDict]:
    choices: list[BudgetOwnerChoiceDict] = [
        {'value': 'all', 'label': _('Все')},
        {'value': 'me', 'label': _('Я')},
    ]
    choices.extend(
        {'value': str(member.pk), 'label': member.username}
        for member in scope_users
        if member.pk != user.pk
    )
    return choices


def _resolve_owner_filter(
    request: Any,
    user: User,
    budget_scope: str,
    scope_users: list[User],
) -> tuple[list[User], str, list[BudgetOwnerChoiceDict]]:
    if budget_scope != 'family' or len(scope_users) <= 1:
        return scope_users, 'all', []
    choices = _owner_choices(user, scope_users)
    raw_owner = _raw_owner(request)
    raw_value = str(raw_owner).strip() if raw_owner is not None else ''
    if raw_value in ('', 'all'):
        return scope_users, 'all', choices
    if raw_value in ('me', 'my'):
        return [user], 'me', choices
    for member in scope_users:
        if str(member.pk) == raw_value or member.username == raw_value:
            selected = 'me' if member.pk == user.pk else str(member.pk)
            return [member], selected, choices
    return scope_users, 'all', choices


def _overall_progress(
    month_budget: MonthBudgetDict,
) -> OverallProgressDict:
    limit = month_budget['overall_limit']
    fact = month_budget['expense_fact']
    threshold = month_budget['overall_alert_threshold']
    if limit is None or limit <= constants.ZERO:
        return {
            'limit': Decimal(0),
            'fact': fact,
            'remaining': None,
            'percent': 0.0,
            'progress_width': 0.0,
            'status': 'empty',
            'alert_threshold': threshold,
        }
    percent = round(
        float(
            fact / limit * Decimal(constants.ONE_HUNDRED),
        ),
        2,
    )
    if percent >= constants.ONE_HUNDRED:
        status = 'over'
    elif percent >= threshold:
        status = 'warning'
    else:
        status = 'ok'
    return {
        'limit': limit,
        'fact': fact,
        'remaining': limit - fact,
        'percent': percent,
        'progress_width': min(
            percent,
            float(constants.ONE_HUNDRED),
        ),
        'status': status,
        'alert_threshold': threshold,
    }


def render_month_budget_save_response(
    request: Any,
    *,
    user: User,
    saved_budget: Budget,
    currency: str,
) -> Any:
    request_with_container = cast('RequestWithContainer', request)
    budget_scope, scope_users, _choices, selected_group_id = (
        _resolve_budget_scope(user, request)
    )
    selected_group = _budget_group(
        user,
        budget_scope,
        selected_group_id,
    )
    month_users, selected_owner, owner_choices = _resolve_owner_filter(
        request,
        user,
        budget_scope,
        scope_users,
    )
    analytics_currency_values = get_analytics_currency(
        cast('HttpRequest', request),
        scope_users,
        remember=False,
    )
    analytics_currency = AnalyticsCurrency(
        currency=currency,
        currencies=analytics_currency_values.currencies,
    )
    selected_month = saved_budget.period.replace(day=1)
    service = request_with_container.container.budget.budget_service()
    month_budget = service.get_month_budget(
        user=user,
        month=selected_month,
        currency=currency,
        users=month_users,
        group=selected_group,
        family_scope=budget_scope == 'family',
    )
    overall_progress = _overall_progress(month_budget)
    context: dict[str, Any] = {
        'month_budget': month_budget,
        'overall_progress': overall_progress,
        'analytics_currency': analytics_currency,
        'selected_month': selected_month,
        'month': selected_month,
        'budget_scope': budget_scope,
        'selected_group_id': selected_group_id,
        'selected_owner': selected_owner,
        'owner_choices': owner_choices,
        'show_owner_badges': (
            budget_scope == 'family' and len(scope_users) > 1
        ),
        'is_overall': saved_budget.category_id is None,
        'saved_is_income': False,
    }
    if saved_budget.category_id is not None:
        node_index = month_node_index(month_budget)
        saved_entry = node_index.get(saved_budget.category_id)
        if saved_entry is not None:
            saved_node, saved_kind = saved_entry
            ancestors: list[MonthBudgetCategoryDict] = []
            parent_id = saved_node['parent_id']
            while parent_id is not None:
                parent_entry = node_index.get(parent_id)
                if parent_entry is None:
                    break
                parent_node, _parent_kind = parent_entry
                ancestors.append(parent_node)
                parent_id = parent_node['parent_id']
            child_nodes: list[MonthBudgetCategoryDict] = []
            if saved_budget.amount_limit > constants.ZERO:
                child_nodes = [
                    child
                    for child in saved_node['children']
                    if not child['is_other']
                    and child['category_id'] is not None
                ]
            context.update(
                {
                    'saved_node': saved_node,
                    'saved_is_income': saved_kind == 'income',
                    'ancestor_nodes': ancestors,
                    'child_nodes': child_nodes,
                },
            )
    return render(
        request,
        'budget/partials/_month_save_response.html',
        context,
    )


def month_node_index(
    month_budget: MonthBudgetDict,
) -> dict[int, tuple[MonthBudgetCategoryDict, str]]:
    index: dict[int, tuple[MonthBudgetCategoryDict, str]] = {}

    def walk(
        nodes: list[MonthBudgetCategoryDict],
        kind: str,
    ) -> None:
        for node in nodes:
            if node['category_id'] is not None:
                index[node['category_id']] = (node, kind)
            walk(node['children'], kind)

    walk(month_budget['expense_categories'], 'expense')
    walk(month_budget['income_categories'], 'income')
    return index


class BaseView:
    template_name = 'budget.html'


class BudgetContextMixin:
    """Mixin to provide user, months, and categories for budget views."""

    def get_budget_context(
        self,
    ) -> BudgetPageContextDict:
        request_obj = getattr(self, 'request', None)
        if request_obj is None:
            raise AttributeError('request attribute is required')
        request = cast('RequestWithContainer', request_obj)
        user = get_object_or_404(User, username=request.user)
        budget_scope, scope_users, budget_scope_choices, selected_group_id = (
            _resolve_budget_scope(
                user,
                request,
            )
        )
        selected_group = _budget_group(
            user,
            budget_scope,
            selected_group_id,
        )
        budget_repository = request.container.budget.budget_repository()
        months = budget_repository.get_periods(
            scope_users,
            group=selected_group,
        )
        expense_categories = list(
            get_categories(user, 'expense', users=scope_users),
        )
        income_categories = list(
            get_categories(user, 'income', users=scope_users),
        )
        return {
            'user': user,
            'months': months,
            'expense_categories': expense_categories,
            'income_categories': income_categories,
            'scope_users': scope_users,
            'budget_scope': budget_scope,
            'budget_scope_choices': budget_scope_choices,
            'selected_group_id': selected_group_id,
            'analytics_currency': get_analytics_currency(request, scope_users),
        }


class BudgetView(
    LoginRequiredMixin,
    BudgetContextMixin,
    BaseView,
    ListView[Budget],
):
    model = Budget
    template_name = 'budget.html'

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        budget_context = self.get_budget_context()
        analytics_currency = budget_context['analytics_currency']
        request = cast('RequestWithContainer', self.request)
        budget_service = request.container.budget.budget_service()
        selected_group = _budget_group(
            budget_context['user'],
            budget_context['budget_scope'],
            budget_context['selected_group_id'],
        )
        data = budget_service.aggregate_budget_data(
            user=budget_context['user'],
            months=budget_context['months'],
            expense_categories=budget_context['expense_categories'],
            income_categories=budget_context['income_categories'],
            currency=analytics_currency.currency,
            users=budget_context['scope_users'],
            group=selected_group,
            family_scope=budget_context['budget_scope'] == 'family',
        )
        selected_month = _selected_month(request)
        month_users, selected_owner, owner_choices = _resolve_owner_filter(
            request,
            budget_context['user'],
            budget_context['budget_scope'],
            budget_context['scope_users'],
        )
        month_budget = budget_service.get_month_budget(
            user=budget_context['user'],
            month=selected_month,
            currency=analytics_currency.currency,
            users=month_users,
            group=selected_group,
            family_scope=budget_context['budget_scope'] == 'family',
        )
        overall_progress = _overall_progress(month_budget)
        prev_month = _shift_month(selected_month, -1)
        next_month = _shift_month(selected_month, 1)
        context.update(data)
        context.update(context['chart_data'])
        context.update(
            {
                'month': selected_month,
                'selected_month': selected_month,
                'prev_month': prev_month,
                'next_month': next_month,
                'prev_month_param': (
                    prev_month.strftime('%Y-%m') if prev_month else ''
                ),
                'next_month_param': (
                    next_month.strftime('%Y-%m') if next_month else ''
                ),
                'month_budget': month_budget,
                'overall_progress': overall_progress,
                'budget_tab': 'month',
                'budget_scope': budget_context['budget_scope'],
                'budget_scope_choices': budget_context['budget_scope_choices'],
                'selected_group_id': budget_context['selected_group_id'],
                'selected_owner': selected_owner,
                'owner': selected_owner,
                'owner_choices': owner_choices,
                'participants': owner_choices,
                'show_owner_badges': (
                    budget_context['budget_scope'] == 'family'
                    and len(budget_context['scope_users']) > 1
                ),
                'analytics_currency': analytics_currency,
            },
        )
        context.update(
            {
                'current_plan_expense': month_budget['expense_plan'],
                'current_fact_expense': month_budget['expense_fact'],
                'current_plan_income': month_budget['income_plan'],
                'current_fact_income': month_budget['income_fact'],
            },
        )
        return context


class ExpenseTableView(
    LoginRequiredMixin,
    BudgetContextMixin,
    BaseView,
    ListView[Budget],
):
    model = Budget
    template_name = 'expense_table.html'

    def get_template_names(self) -> list[str]:
        if self.request.headers.get('HX-Request'):
            return ['budget/partials/_budget_matrix.html']
        return [self.template_name]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        budget_context = self.get_budget_context()
        analytics_currency = budget_context['analytics_currency']
        request = cast('RequestWithContainer', self.request)
        budget_service = request.container.budget.budget_service()
        data = budget_service.aggregate_expense_table(
            user=budget_context['user'],
            months=budget_context['months'],
            expense_categories=budget_context['expense_categories'],
            currency=analytics_currency.currency,
            users=budget_context['scope_users'],
        )
        context.update(data)
        context.update(
            build_budget_matrix_context(
                table_type='expense',
                months=data['months'],
                rows=data['expense_data'],
                total_fact=data['total_fact_expense'],
                total_plan=data['total_plan_expense'],
                selected_range=self.request.GET.get('range', '6'),
            ),
        )
        context.update(
            {
                'budget_scope': budget_context['budget_scope'],
                'budget_scope_choices': budget_context['budget_scope_choices'],
                'selected_group_id': budget_context['selected_group_id'],
                'analytics_currency': analytics_currency,
            },
        )
        return context


class IncomeTableView(
    LoginRequiredMixin,
    BudgetContextMixin,
    BaseView,
    ListView[Budget],
):
    model = Budget
    template_name = 'income_table.html'

    def get_template_names(self) -> list[str]:
        if self.request.headers.get('HX-Request'):
            return ['budget/partials/_budget_matrix.html']
        return [self.template_name]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        budget_context = self.get_budget_context()
        analytics_currency = budget_context['analytics_currency']
        request = cast('RequestWithContainer', self.request)
        budget_service = request.container.budget.budget_service()
        data = budget_service.aggregate_income_table(
            user=budget_context['user'],
            months=budget_context['months'],
            income_categories=budget_context['income_categories'],
            currency=analytics_currency.currency,
            users=budget_context['scope_users'],
        )
        context.update(data)
        context.update(
            build_budget_matrix_context(
                table_type='income',
                months=data['months'],
                rows=data['income_data'],
                total_fact=data['total_fact_income'],
                total_plan=data['total_plan_income'],
                selected_range=self.request.GET.get('range', '6'),
            ),
        )
        context.update(
            {
                'budget_scope': budget_context['budget_scope'],
                'budget_scope_choices': budget_context['budget_scope_choices'],
                'selected_group_id': budget_context['selected_group_id'],
                'analytics_currency': analytics_currency,
            },
        )
        return context


@extend_schema(
    tags=['budget'],
    summary='Данные расходов для бюджета',
    description=(
        'Получить агрегированные данные расходов по категориям и месяцам'
    ),
    responses={
        200: OpenApiResponse(
            description='Агрегированные данные расходов',
            response={
                'type': 'object',
                'properties': {
                    'months': {
                        'type': 'array',
                        'items': {'type': 'string', 'format': 'date'},
                    },
                    'categories': {
                        'type': 'array',
                        'items': {'type': 'string'},
                    },
                    'data': {
                        'type': 'array',
                        'items': {'type': 'object'},
                    },
                    'currency': {'type': 'string'},
                },
            },
        ),
    },
)
class ExpenseBudgetAPIView(APIView):
    schema = AutoSchema()
    authentication_classes = (CookieJWTAuthentication,)
    permission_classes = [IsAuthenticated]
    throttle_classes = (UserRateThrottle,)

    def get(self, request: Any, *args: Any, **kwargs: Any) -> Response:
        user = request.user
        request_with_container = cast('RequestWithContainer', request)
        budget_scope, scope_users, _choices, selected_group_id = (
            _resolve_budget_scope(
                user,
                request,
            )
        )
        selected_group = _budget_group(
            user,
            budget_scope,
            selected_group_id,
        )
        budget_repository = (
            request_with_container.container.budget.budget_repository()
        )
        months = _budget_api_months(
            request,
            budget_repository,
            scope_users,
            selected_group,
        )
        expense_categories = list(
            get_categories(user, 'expense', users=scope_users),
        )
        budget_service = (
            request_with_container.container.budget.budget_service()
        )
        currency = get_analytics_currency(request, scope_users).currency
        data = budget_service.aggregate_expense_api(
            user=user,
            months=months,
            expense_categories=expense_categories,
            currency=currency,
            users=scope_users,
        )
        return Response({**data, 'currency': currency})


@extend_schema(
    tags=['budget'],
    summary='Данные доходов для бюджета',
    description=(
        'Получить агрегированные данные доходов по категориям и месяцам'
    ),
    responses={
        200: OpenApiResponse(
            description='Агрегированные данные доходов',
            response={
                'type': 'object',
                'properties': {
                    'months': {
                        'type': 'array',
                        'items': {'type': 'string', 'format': 'date'},
                    },
                    'categories': {
                        'type': 'array',
                        'items': {'type': 'string'},
                    },
                    'data': {
                        'type': 'array',
                        'items': {'type': 'object'},
                    },
                    'currency': {'type': 'string'},
                },
            },
        ),
    },
)
class IncomeBudgetAPIView(APIView):
    schema = AutoSchema()
    authentication_classes = (CookieJWTAuthentication,)
    permission_classes = [IsAuthenticated]
    throttle_classes = (UserRateThrottle,)

    def get(self, request: Any, *args: Any, **kwargs: Any) -> Response:
        user = request.user
        request_with_container = cast('RequestWithContainer', request)
        budget_scope, scope_users, _choices, selected_group_id = (
            _resolve_budget_scope(
                user,
                request,
            )
        )
        selected_group = _budget_group(
            user,
            budget_scope,
            selected_group_id,
        )
        budget_repository = (
            request_with_container.container.budget.budget_repository()
        )
        months = _budget_api_months(
            request,
            budget_repository,
            scope_users,
            selected_group,
        )
        income_categories = list(
            get_categories(user, 'income', users=scope_users),
        )
        budget_service = (
            request_with_container.container.budget.budget_service()
        )
        currency = get_analytics_currency(request, scope_users).currency
        data = budget_service.aggregate_income_api(
            user=user,
            months=months,
            income_categories=income_categories,
            currency=currency,
            users=scope_users,
        )
        return Response({**data, 'currency': currency})

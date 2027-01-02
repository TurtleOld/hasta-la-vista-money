from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any, TypedDict, cast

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
from hasta_la_vista_money.budget.services.budget import (
    BudgetMatrixCellDict,
    BudgetMatrixRowDict,
    MonthBudgetCategoryDict,
    MonthBudgetDict,
    get_categories,
)
from hasta_la_vista_money.core.ids import positive_int
from hasta_la_vista_money.finance_account.analytics_currency import (
    AnalyticsCurrency,
    get_analytics_currency,
)
from hasta_la_vista_money.transactions.models import TransactionType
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


class MatrixRelatedDict(TypedDict):
    row: BudgetMatrixRowDict
    cell: BudgetMatrixCellDict


class BudgetGroupChoiceDict(TypedDict):
    id: int
    name: str
    selected: bool


class BudgetPageContextDict(TypedDict):
    user: User
    scope_users: list[User]
    budget_scope: str
    budget_scope_choices: list[BudgetScopeChoiceDict]
    selected_group_id: str | None
    family_groups: list[BudgetGroupChoiceDict]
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
    month_index = value.year * constants.TWELVE + (value.month - 1) + delta
    year, month_zero = divmod(month_index, constants.TWELVE)
    if year < date.min.year or year > date.max.year:
        return None
    return date(year, month_zero + 1, 1)


def _clamp_month(value: date, min_month: date) -> date:
    normalized = value.replace(day=1)
    if normalized < min_month:
        return min_month
    return normalized


def _budget_tab(request: Any) -> str:
    tab = str(request.GET.get('tab') or 'month')
    return tab if tab in {'month', 'matrix', 'trends'} else 'month'


def _matrix_type(request: Any) -> str:
    raw = str(request.GET.get('type') or TransactionType.EXPENSE)
    if raw in (TransactionType.EXPENSE, TransactionType.INCOME):
        return raw
    return TransactionType.EXPENSE


def _matrix_range(request: Any) -> int:
    raw = str(request.GET.get('range') or '')
    return constants.TWELVE if raw == str(constants.TWELVE) else constants.SIX


def _calendar_window(month: date, range_count: int) -> list[date]:
    anchor = _clamp_month(
        month,
        date(date.min.year, range_count, 1),
    )
    months: list[date] = []
    for offset in range(-(range_count - 1), 1):
        shifted = _shift_month(anchor, offset)
        if shifted is not None:
            months.append(shifted)
    return months


def _month_param(month: date | None) -> str:
    return f'{month.year:04d}-{month.month:02d}' if month else ''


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


def _split_empty_expense_categories(
    categories: list[MonthBudgetCategoryDict],
) -> tuple[list[MonthBudgetCategoryDict], list[MonthBudgetCategoryDict]]:
    if len(categories) <= constants.BUDGET_EMPTY_CATEGORY_COLLAPSE_MIN:
        return categories, []
    active: list[MonthBudgetCategoryDict] = []
    empty: list[MonthBudgetCategoryDict] = []
    for node in categories:
        if node['limit'] > constants.ZERO or node['fact'] > constants.ZERO:
            active.append(node)
        else:
            empty.append(node)
    if not active or not empty:
        return categories, []
    return active, empty


SectionNodeKey = tuple[str, int | None]
ExpenseSectionSignature = tuple[
    tuple[SectionNodeKey, ...],
    tuple[SectionNodeKey, ...],
    tuple[SectionNodeKey, ...],
    tuple[SectionNodeKey, ...],
]


def _month_expense_section_context(
    month_budget: MonthBudgetDict,
) -> dict[str, Any]:
    mandatory_active, mandatory_empty = _split_empty_expense_categories(
        month_budget['mandatory_categories'],
    )
    flexible_active, flexible_empty = _split_empty_expense_categories(
        month_budget['flexible_categories'],
    )
    return {
        'mandatory_categories_active': mandatory_active,
        'mandatory_categories_empty': mandatory_empty,
        'flexible_categories_active': flexible_active,
        'flexible_categories_empty': flexible_empty,
    }


def _section_node_keys(
    nodes: list[MonthBudgetCategoryDict],
) -> tuple[SectionNodeKey, ...]:
    return tuple(
        ('other', node['parent_id'])
        if node['is_other']
        else ('category', node['category_id'])
        for node in nodes
    )


def expense_section_signature(
    month_budget: MonthBudgetDict,
) -> ExpenseSectionSignature:
    mandatory_active, mandatory_empty = _split_empty_expense_categories(
        month_budget['mandatory_categories'],
    )
    flexible_active, flexible_empty = _split_empty_expense_categories(
        month_budget['flexible_categories'],
    )
    return (
        _section_node_keys(mandatory_active),
        _section_node_keys(mandatory_empty),
        _section_node_keys(flexible_active),
        _section_node_keys(flexible_empty),
    )


def expense_section_signature_for_request(
    request: Any,
    *,
    user: User,
    selected_month: date,
    currency: str,
    budget_scope: str,
    scope_users: list[User],
    selected_group: Group | None,
) -> ExpenseSectionSignature:
    request_with_container = cast('RequestWithContainer', request)
    month_users, _owner, _choices = _resolve_owner_filter(
        request,
        user,
        budget_scope,
        scope_users,
    )
    service = request_with_container.container.budget.budget_service()
    month_budget = service.get_month_budget(
        user=user,
        month=selected_month,
        currency=currency,
        users=month_users,
        group=selected_group,
        family_scope=budget_scope == 'family',
    )
    return expense_section_signature(month_budget)


def month_workspace_context(
    request: Any,
    *,
    user: User,
    selected_month: date,
    analytics_currency: AnalyticsCurrency,
    budget_scope: str,
    scope_users: list[User],
    month_users: list[User],
    selected_group: Group | None,
    selected_group_id: str | None,
    selected_owner: str,
    owner_choices: list[BudgetOwnerChoiceDict],
    notice: str | None = None,
    clear_autofill_dialog: bool = False,
    can_autofill: bool = True,
    refresh_overall_form: bool = False,
) -> dict[str, Any]:
    request_with_container = cast('RequestWithContainer', request)
    service = request_with_container.container.budget.budget_service()
    month_budget = service.get_month_budget(
        user=user,
        month=selected_month,
        currency=analytics_currency.currency,
        users=month_users,
        group=selected_group,
        family_scope=budget_scope == 'family',
    )
    overall_progress = _overall_progress(month_budget)
    has_any_plan = (
        month_budget['expense_plan'] > constants.ZERO
        or month_budget['income_plan'] > constants.ZERO
        or month_budget['overall_limit'] is not None
    )
    return {
        'month_budget': month_budget,
        **_month_expense_section_context(month_budget),
        'overall_progress': overall_progress,
        'selected_month': selected_month,
        'month': selected_month,
        'budget_scope': budget_scope,
        'selected_group_id': selected_group_id,
        'selected_owner': selected_owner,
        'owner_choices': owner_choices,
        'show_owner_badges': (
            budget_scope == 'family' and len(scope_users) > 1
        ),
        'analytics_currency': analytics_currency,
        'show_autofill_hint': not has_any_plan,
        'can_autofill': can_autofill,
        'autofill_notice': notice,
        'clear_autofill_dialog': clear_autofill_dialog,
        'refresh_overall_form': refresh_overall_form,
        'current_plan_expense': month_budget['expense_plan'],
        'current_fact_expense': month_budget['expense_fact'],
        'current_plan_income': month_budget['income_plan'],
        'current_fact_income': month_budget['income_fact'],
    }


def render_month_workspace_response(
    request: Any,
    *,
    user: User,
    selected_month: date,
    budget_scope: str,
    scope_users: list[User],
    selected_group: Group | None,
    selected_group_id: str | None,
    currency: str,
    notice: str | None = None,
    clear_autofill_dialog: bool = False,
    clear_optimize_dialog: bool = False,
    refresh_overall_form: bool = False,
) -> Any:
    month_users, selected_owner, owner_choices = _resolve_owner_filter(
        request,
        user,
        budget_scope,
        scope_users,
    )
    currencies = get_analytics_currency(
        cast('HttpRequest', request),
        scope_users,
        remember=False,
    ).currencies
    context = month_workspace_context(
        request,
        user=user,
        selected_month=selected_month,
        analytics_currency=AnalyticsCurrency(
            currency=currency,
            currencies=currencies,
        ),
        budget_scope=budget_scope,
        scope_users=scope_users,
        month_users=month_users,
        selected_group=selected_group,
        selected_group_id=selected_group_id,
        selected_owner=selected_owner,
        owner_choices=owner_choices,
        notice=notice,
        clear_autofill_dialog=clear_autofill_dialog,
        refresh_overall_form=refresh_overall_form,
    )
    context['clear_optimize_dialog'] = clear_optimize_dialog
    return render(
        request,
        'budget/partials/_month_workspace.html',
        context,
    )


def render_month_autofill_response(
    request: Any,
    *,
    user: User,
    selected_month: date,
    budget_scope: str,
    scope_users: list[User],
    selected_group: Group | None,
    selected_group_id: str | None,
    currency: str,
    notice: str | None = None,
) -> Any:
    return render_month_workspace_response(
        request,
        user=user,
        selected_month=selected_month,
        budget_scope=budget_scope,
        scope_users=scope_users,
        selected_group=selected_group,
        selected_group_id=selected_group_id,
        currency=currency,
        notice=notice,
        clear_autofill_dialog=True,
        refresh_overall_form=True,
    )


def render_month_budget_save_response(
    request: Any,
    *,
    user: User,
    saved_budget: Budget,
    currency: str,
    previous_section_signature: ExpenseSectionSignature | None = None,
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
        **_month_expense_section_context(month_budget),
        'oob_expense_list': False,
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
            section_node_index = (
                month_section_node_index(month_budget)
                if saved_kind == 'expense'
                else {}
            )

            ancestors: list[MonthBudgetCategoryDict] = []
            parent_id = saved_node['parent_id']
            while parent_id is not None:
                parent_entry = node_index.get(parent_id)
                if parent_entry is None:
                    break
                parent_node, _parent_kind = parent_entry
                ancestors.append(parent_node)
                parent_id = parent_node['parent_id']
            child_nodes: list[MonthBudgetCategoryDict] = [
                _month_display_node(child, section_node_index)
                for child in saved_node['children']
                if not child['is_other'] and child['category_id'] is not None
            ]
            sibling_nodes: list[MonthBudgetCategoryDict] = []
            ancestor_ids = {ancestor['category_id'] for ancestor in ancestors}

            def collect_sibling_nodes(
                nodes: list[MonthBudgetCategoryDict],
            ) -> None:
                for node in nodes:
                    node_id = node['category_id']
                    if node_id is None or node['is_other']:
                        continue
                    if node_id == saved_node['category_id']:
                        continue
                    if node_id in ancestor_ids:
                        collect_sibling_nodes(node['children'])
                        continue
                    sibling_nodes.append(node)
                    collect_sibling_nodes(node['children'])

            branch_root = ancestors[-1] if ancestors else saved_node
            collect_sibling_nodes([branch_root])
            context['oob_expense_list'] = (
                saved_kind == 'expense'
                and previous_section_signature is not None
                and previous_section_signature
                != expense_section_signature(month_budget)
            )
            context.update(
                {
                    'saved_node': _month_display_node(
                        saved_node,
                        section_node_index,
                    ),
                    'saved_is_income': saved_kind == 'income',
                    'ancestor_nodes': [
                        _month_display_node(ancestor, section_node_index)
                        for ancestor in ancestors
                    ],
                    'child_nodes': child_nodes,
                    'sibling_nodes': [
                        _month_display_node(sibling, section_node_index)
                        for sibling in sibling_nodes
                    ],
                },
            )
    return render(
        request,
        'budget/partials/_month_save_response.html',
        context,
    )


def render_month_debt_save_response(
    request: Any,
    *,
    user: User,
    target_type: str,
    target_id: int,
    selected_month: date,
    budget_scope: str,
    scope_users: list[User],
    selected_group: Group | None,
    selected_group_id: str | None,
    currency: str,
) -> Any:
    month_users, selected_owner, owner_choices = _resolve_owner_filter(
        request,
        user,
        budget_scope,
        scope_users,
    )
    currencies = get_analytics_currency(
        cast('HttpRequest', request),
        scope_users,
        remember=False,
    ).currencies
    analytics_currency = AnalyticsCurrency(
        currency=currency,
        currencies=currencies,
    )
    context = month_workspace_context(
        request,
        user=user,
        selected_month=selected_month,
        analytics_currency=analytics_currency,
        budget_scope=budget_scope,
        scope_users=scope_users,
        month_users=month_users,
        selected_group=selected_group,
        selected_group_id=selected_group_id,
        selected_owner=selected_owner,
        owner_choices=owner_choices,
    )
    context['saved_debt'] = next(
        (
            item
            for item in context['month_budget']['debts']
            if item['target_type'] == target_type
            and item['target_id'] == target_id
        ),
        None,
    )
    context['target_type'] = target_type
    context['target_id'] = target_id
    return render(
        request,
        'budget/partials/_month_debt_save_response.html',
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


def _month_display_node(
    node: MonthBudgetCategoryDict,
    section_node_index: dict[int, MonthBudgetCategoryDict],
) -> MonthBudgetCategoryDict:
    node_id = node['category_id']
    if node_id is None:
        return node
    return section_node_index.get(node_id, node)


def month_section_node_index(
    month_budget: MonthBudgetDict,
) -> dict[int, MonthBudgetCategoryDict]:
    index: dict[int, MonthBudgetCategoryDict] = {}

    def walk(
        nodes: list[MonthBudgetCategoryDict],
    ) -> None:
        for node in nodes:
            if node['category_id'] is not None:
                index[node['category_id']] = node
            walk(node['children'])

    walk(month_budget['mandatory_categories'])
    walk(month_budget['flexible_categories'])
    return index


def _find_matrix_node(
    rows: list[BudgetMatrixRowDict],
    category_id: int | None,
    ancestors: list[BudgetMatrixRowDict],
) -> tuple[BudgetMatrixRowDict, list[BudgetMatrixRowDict]] | None:
    for row in rows:
        if row['category_id'] == category_id:
            return row, ancestors
        found = _find_matrix_node(
            row['children'],
            category_id,
            [*ancestors, row],
        )
        if found is not None:
            return found
    return None


def _matrix_descendants(
    rows: list[BudgetMatrixRowDict],
) -> list[BudgetMatrixRowDict]:
    result: list[BudgetMatrixRowDict] = []
    for row in rows:
        result.append(row)
        result.extend(_matrix_descendants(row['children']))
    return result


def _request_budget_range(request: Any) -> str:
    raw_range = request.data.get('range') or request.GET.get('range')
    return (
        str(constants.TWELVE)
        if str(raw_range) == str(constants.TWELVE)
        else str(constants.SIX)
    )


def render_budget_matrix_save_response(
    request: Any,
    *,
    user: User,
    saved_budget: Budget,
    budget_type: str,
    currency: str,
) -> Any:
    request_with_container = cast('RequestWithContainer', request)
    budget_scope, scope_users, _choices, selected_group_id = (
        _resolve_budget_scope(user, request)
    )
    month_users, selected_owner, _owner_choices = _resolve_owner_filter(
        request,
        user,
        budget_scope,
        scope_users,
    )
    selected_month = saved_budget.period.replace(day=1)
    service = request_with_container.container.budget.budget_service()
    matrix = service.aggregate_budget_matrix(
        user=user,
        months=[selected_month],
        type_value=budget_type,
        currency=currency,
        users=month_users,
    )
    found = _find_matrix_node(
        matrix['rows'],
        saved_budget.category_id,
        [],
    )
    if found is None and month_users != scope_users:
        matrix = service.aggregate_budget_matrix(
            user=user,
            months=[selected_month],
            type_value=budget_type,
            currency=currency,
            users=scope_users,
        )
        found = _find_matrix_node(
            matrix['rows'],
            saved_budget.category_id,
            [],
        )
    saved_row: BudgetMatrixRowDict | None = None
    saved_cell: BudgetMatrixCellDict | None = None
    related_cells: list[MatrixRelatedDict] = []
    if found is not None:
        saved_row, ancestors = found
        saved_cell = saved_row['cells'][0]
        related_rows = list(ancestors)
        if saved_budget.amount_limit > constants.ZERO:
            related_rows.extend(
                _matrix_descendants(saved_row['children']),
            )
        related_cells = [
            {'row': row, 'cell': row['cells'][0]}
            for row in related_rows
            if row['category_id'] != saved_row['category_id']
        ]
    currencies = get_analytics_currency(
        cast('HttpRequest', request),
        scope_users,
        remember=False,
    ).currencies
    return render(
        request,
        'budget/partials/_budget_matrix_save_response.html',
        {
            'saved_row': saved_row,
            'saved_cell': saved_cell,
            'related_cells': related_cells,
            'total_cell': matrix['total_cells'][0],
            'budget_table_type': budget_type,
            'budget_range': _request_budget_range(request),
            'budget_scope': budget_scope,
            'selected_group_id': selected_group_id,
            'selected_owner': selected_owner,
            'analytics_currency': AnalyticsCurrency(
                currency=currency,
                currencies=currencies,
            ),
        },
    )


class BaseView:
    template_name = 'budget.html'


class BudgetContextMixin:
    """Mixin to provide scope and currency shared by budget tabs."""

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
        family_groups: list[BudgetGroupChoiceDict] = [
            {
                'id': group.pk,
                'name': group.name,
                'selected': str(group.pk) == selected_group_id,
            }
            for group in readable_groups(user)
        ]
        return {
            'user': user,
            'scope_users': scope_users,
            'budget_scope': budget_scope,
            'budget_scope_choices': budget_scope_choices,
            'selected_group_id': selected_group_id,
            'family_groups': family_groups,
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
        user = budget_context['user']
        budget_scope = budget_context['budget_scope']
        scope_users = budget_context['scope_users']
        selected_group = _budget_group(
            user,
            budget_scope,
            budget_context['selected_group_id'],
        )
        budget_tab = _budget_tab(request)
        range_count = _matrix_range(request) if budget_tab != 'month' else None
        min_month = date(
            date.min.year,
            range_count if range_count is not None else constants.TWELVE,
            1,
        )
        selected_month = _clamp_month(_selected_month(request), min_month)
        month_users, selected_owner, owner_choices = _resolve_owner_filter(
            request,
            user,
            budget_scope,
            scope_users,
        )
        prev_month = _shift_month(selected_month, -1)
        next_month = _shift_month(selected_month, 1)
        family_groups = budget_context['family_groups']
        can_autofill = not (
            budget_scope == 'family'
            and len(family_groups) > 1
            and not budget_context['selected_group_id']
        )
        context.update(
            {
                'month': selected_month,
                'selected_month': selected_month,
                'prev_month': prev_month,
                'next_month': next_month,
                'prev_month_param': _month_param(prev_month),
                'next_month_param': _month_param(next_month),
                'budget_tab': budget_tab,
                'budget_scope': budget_scope,
                'budget_scope_choices': budget_context['budget_scope_choices'],
                'selected_group_id': budget_context['selected_group_id'],
                'family_groups': family_groups,
                'can_autofill': can_autofill,
                'selected_owner': selected_owner,
                'owner': selected_owner,
                'owner_choices': owner_choices,
                'participants': owner_choices,
                'show_owner_badges': (
                    budget_scope == 'family' and len(scope_users) > 1
                ),
                'analytics_currency': analytics_currency,
            },
        )
        if budget_tab == 'month':
            context.update(
                month_workspace_context(
                    request=request,
                    user=user,
                    selected_month=selected_month,
                    analytics_currency=analytics_currency,
                    budget_scope=budget_scope,
                    scope_users=scope_users,
                    month_users=month_users,
                    selected_group=selected_group,
                    selected_group_id=budget_context['selected_group_id'],
                    selected_owner=selected_owner,
                    owner_choices=owner_choices,
                    can_autofill=can_autofill,
                ),
            )
            return context
        range_count = _matrix_range(request)
        window_months = _calendar_window(selected_month, range_count)
        window_prev_month = _shift_month(selected_month, -range_count)
        window_next_month = _shift_month(selected_month, range_count)
        context.update(
            {
                'budget_range': str(range_count),
                'window_start': window_months[0],
                'window_end': window_months[-1],
                'window_prev_month_param': _month_param(window_prev_month),
                'window_next_month_param': _month_param(window_next_month),
            },
        )
        if budget_tab == 'matrix':
            table_type = _matrix_type(request)
            matrix = budget_service.aggregate_budget_matrix(
                user=user,
                months=window_months,
                type_value=table_type,
                currency=analytics_currency.currency,
                users=month_users,
            )
            context.update(
                {
                    'budget_table_type': table_type,
                    'budget_matrix_months': matrix['months'],
                    'budget_matrix_rows': matrix['rows'],
                    'budget_matrix_total_cells': matrix['total_cells'],
                },
            )
            return context
        expense_categories = list(
            get_categories(user, TransactionType.EXPENSE, users=month_users),
        )
        income_categories = list(
            get_categories(user, TransactionType.INCOME, users=month_users),
        )
        trends = budget_service.aggregate_budget_trends(
            user=user,
            months=window_months,
            expense_categories=expense_categories,
            income_categories=income_categories,
            currency=analytics_currency.currency,
            users=month_users,
        )
        context.update(
            {
                'trend_rows': trends['months'],
                'budget_matrix_months': window_months,
                'trends_chart_data': {
                    'labels': trends['labels'],
                    'income': trends['income_percent'],
                    'expense': trends['expense_percent'],
                },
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

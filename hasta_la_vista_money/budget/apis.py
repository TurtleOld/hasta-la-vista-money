"""DRF API views for budget app."""

from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from json import dumps
from typing import TYPE_CHECKING, Any, cast

from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError as FormValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, render
from django.utils.translation import gettext as _
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.utils import (
    OpenApiResponse,
    extend_schema,
)
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from hasta_la_vista_money import constants
from hasta_la_vista_money.authentication.authentication import (
    CookieJWTAuthentication,
)
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.budget.serializers import BudgetCurrencySerializer
from hasta_la_vista_money.budget.services.budget import (
    BudgetAutofillPreviewDict,
    BudgetDataError,
)
from hasta_la_vista_money.budget.views import (
    ExpenseSectionSignature,
    _budget_group,
    _budget_group_for_write,
    _explicit_budget_group,
    _resolve_budget_scope,
    _resolve_owner_filter,
    _validate_requested_budget_scope,
    expense_section_signature_for_request,
    parse_budget_month,
    render_budget_matrix_save_response,
    render_month_autofill_response,
    render_month_budget_save_response,
    render_month_debt_save_response,
    render_month_workspace_response,
)
from hasta_la_vista_money.core.decimal_fields import DecimalField
from hasta_la_vista_money.core.ids import positive_int
from hasta_la_vista_money.core.mixins import (
    FormErrorHandlingMixin,
    UserAuthMixin,
)
from hasta_la_vista_money.finance_account.analytics_currency import (
    get_analytics_currency,
)
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.loan.models import Loan
from hasta_la_vista_money.transactions.models import (
    Category,
    TransactionType,
)
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.groups import (
    readable_groups,
    readable_users,
)

if TYPE_CHECKING:
    from django.http import HttpRequest

    from hasta_la_vista_money.budget.protocols.services import (
        BudgetServiceProtocol,
    )
    from hasta_la_vista_money.budget.repositories import BudgetRepository
    from hasta_la_vista_money.core.types import RequestWithContainer
    from hasta_la_vista_money.transactions.protocols.services import (
        CategoryServiceProtocol,
    )


def _is_htmx_request(request: Request) -> bool:
    return request.headers.get('HX-Request') == 'true'


def _clean_budget_amount(value: Any, *, required: bool = True) -> Decimal:
    amount: Decimal | None = DecimalField(
        min_value=constants.ZERO,
        max_digits=constants.TWELVE,
        decimal_places=constants.DECIMAL_PLACES_PRECISION,
        required=required,
    ).clean(value)
    return Decimal(0) if amount is None else amount


def _clean_category_id(value: object, *, required: bool) -> int | None:
    if value is None or value == '':
        if required:
            raise ValidationError(
                detail='Invalid category_id value',
                code='invalid_category_id',
            )
        return None
    category_id = positive_int(str(value))
    if category_id is None:
        raise ValidationError(
            detail='Invalid category_id value',
            code='invalid_category_id',
        )
    return category_id


def _request_data(request: Request) -> Mapping[str, Any]:
    data = request.data
    if not isinstance(data, Mapping):
        raise ValidationError(
            detail=_('Некорректный формат данных запроса.'),
            code='invalid_request_data',
        )
    return data


def _budget_amount_error(
    request: Request,
    field: str,
    error: FormValidationError,
) -> Response:
    response = Response(
        {field: error.messages},
        status=status.HTTP_400_BAD_REQUEST,
    )
    if _is_htmx_request(request):
        response['HX-Trigger'] = dumps(
            {
                'budget:amount-error': {
                    'field': field,
                    'message': error.messages[0],
                },
            },
        )
    return response


def _budget_validation_error_response(
    error: FormValidationError,
) -> Response:
    payload: object = (
        error.message_dict
        if hasattr(error, 'message_dict')
        else {'detail': error.messages}
    )
    return Response(payload, status=status.HTTP_400_BAD_REQUEST)


def _requested_currency(request: Request, users: list[User]) -> str:
    """Posted currency, else the analytics one; a save never remembers it."""
    serializer = BudgetCurrencySerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    return str(
        serializer.validated_data.get('currency')
        or get_analytics_currency(
            cast('HttpRequest', request),
            users,
            remember=False,
        ).currency,
    )


def _autofill_param(request: Request, name: str) -> Any:
    if getattr(request, 'method', 'GET') != 'GET':
        data = request.data
        if not isinstance(data, Mapping):
            raise ValidationError(
                detail=_('Некорректный формат данных запроса.'),
                code='invalid_request_data',
            )
        if name in data:
            return data.get(name)
    return request.query_params.get(name)


def _autofill_request_params(request: Request) -> tuple[date, str, str]:
    month = parse_budget_month(_autofill_param(request, 'month'))
    if month is None:
        raise ValidationError(
            detail=_(
                'Некорректный формат месяца. '
                'Ожидается ISO-формат (YYYY-MM или YYYY-MM-DD).',
            ),
            code='invalid_month_format',
        )
    source = str(
        _autofill_param(request, 'source')
        or constants.BUDGET_AUTOFILL_SOURCE_PREVIOUS_MONTH,
    )
    if source not in constants.BUDGET_AUTOFILL_SOURCES:
        raise ValidationError(
            detail=_('Некорректный источник заполнения.'),
            code='invalid_autofill_source',
        )
    mode = str(
        _autofill_param(request, 'mode')
        or constants.BUDGET_AUTOFILL_MODE_EMPTY_ONLY,
    )
    if mode not in constants.BUDGET_AUTOFILL_MODES:
        raise ValidationError(
            detail=_('Некорректный режим заполнения.'),
            code='invalid_autofill_mode',
        )
    min_month = (
        constants.BUDGET_AUTOFILL_MIN_MONTH_PREVIOUS
        if source == constants.BUDGET_AUTOFILL_SOURCE_PREVIOUS_MONTH
        else constants.BUDGET_AUTOFILL_MIN_MONTH_AVG_3M
    )
    if month < min_month:
        raise ValidationError(
            detail=_('Некорректный месяц для выбранного источника.'),
            code='invalid_autofill_month_range',
        )
    return month, source, mode


def _autofill_scope(
    user: User,
    request: Request,
) -> tuple[str, list[User], Group | None, str | None]:
    raw_scope = str(_autofill_param(request, 'scope') or 'my').strip()
    if raw_scope not in {'my', constants.FAMILY_SCOPE}:
        raise ValidationError(
            detail=_('Некорректная область бюджета.'),
            code='invalid_scope',
        )
    raw_group_id = _autofill_param(request, 'group_id')
    group_pk = None
    if raw_group_id not in (None, ''):
        group_pk = positive_int(str(raw_group_id))
        if group_pk is None:
            raise ValidationError(
                detail=_('Некорректное значение group_id.'),
                code='invalid_group_id',
            )
    if raw_scope == 'my':
        if group_pk is not None:
            raise ValidationError(
                detail=_('Группа не разрешена для личного бюджета.'),
                code='invalid_group_id',
            )
        return 'my', [user], None, None
    groups = list(readable_groups(user))
    if group_pk is not None:
        group = next((item for item in groups if item.pk == group_pk), None)
        if group is None:
            raise Http404(_('Группа не найдена или недоступна.'))
        users = readable_users(user, str(group.pk)) or [user]
        return constants.FAMILY_SCOPE, users, group, str(group.pk)
    if not groups:
        raise PermissionDenied(_('Семейная группа недоступна.'))
    if len(groups) > 1:
        raise ValidationError(
            detail=_('Выберите семейную группу.'),
            code='family_group_required',
        )
    group = groups[0]
    users = readable_users(user, str(group.pk)) or [user]
    return constants.FAMILY_SCOPE, users, group, str(group.pk)


def _autofill_currency(request: Request, users: list[User]) -> str:
    raw = _autofill_param(request, 'currency')
    serializer = BudgetCurrencySerializer(
        data={'currency': raw} if raw is not None else {},
    )
    serializer.is_valid(raise_exception=True)
    return str(
        serializer.validated_data.get('currency')
        or get_analytics_currency(
            cast('HttpRequest', request),
            users,
            remember=False,
        ).currency,
    )


def _autofill_preview_payload(
    preview: BudgetAutofillPreviewDict,
) -> dict[str, Any]:
    return {
        'month': preview['month'].isoformat(),
        'currency': preview['currency'],
        'source': preview['source'],
        'mode': preview['mode'],
        'categories_count': preview['categories_count'],
        'expense_count': preview['expense_count'],
        'income_count': preview['income_count'],
        'expense_total': str(preview['expense_total']),
        'income_total': str(preview['income_total']),
        'overall_limit': (
            str(preview['overall_limit'])
            if preview['overall_limit'] is not None
            else None
        ),
        'overall_alert_threshold': preview['overall_alert_threshold'],
        'overall_target': preview['overall_target'],
        'overall_applied': preview['overall_applied'],
        'reset_categories_count': preview['reset_categories_count'],
        'overall_reset': preview['overall_reset'],
        'source_empty': preview['source_empty'],
        'entries': [
            {
                'category_id': entry['category_id'],
                'name': entry['name'],
                'type': entry['type'],
                'amount_limit': str(entry['amount_limit']),
                'alert_threshold': entry['alert_threshold'],
            }
            for entry in preview['entries']
        ],
    }


def _autofill_notice(preview: BudgetAutofillPreviewDict) -> str:
    if preview['source_empty']:
        return _('В источнике нет данных для заполнения.')
    if preview['categories_count'] == 0 and not preview['overall_applied']:
        return _('Все бюджеты уже заполнены.')
    if preview['categories_count'] > 0:
        return _('Заполнено категорий: %(count)d.') % {
            'count': preview['categories_count'],
        }
    return _('Общий потолок заполнен.')


@extend_schema(
    tags=['budget'],
    summary='Сохранить планирование',
    description='Сохраняет план по категории, месяцу и типу (расход/доход)',
    request={
        'type': 'object',
        'properties': {
            'month': {
                'type': 'string',
                'format': 'date',
                'description': 'Месяц планирования (ISO format)',
            },
            'amount': {
                'type': 'number',
                'description': 'Сумма планирования',
            },
            'type': {
                'type': 'string',
                'enum': ['expense', 'income'],
                'description': 'Тип планирования',
            },
            'category_id': {
                'type': 'integer',
                'description': 'ID категории',
            },
        },
        'required': ['month', 'amount', 'type', 'category_id'],
    },
    responses={
        200: OpenApiResponse(
            description='Планирование успешно сохранено',
            response={
                'type': 'object',
                'properties': {
                    'success': {'type': 'boolean'},
                    'amount': {'type': 'string'},
                },
            },
        ),
        400: OpenApiResponse(description='Неверные данные запроса'),
    },
)
class SavePlanningAPIView(APIView, UserAuthMixin, FormErrorHandlingMixin):
    """API view for saving planning.

    Provides an endpoint to save a plan by category, month,
    and type (expense/income).
    """

    schema = AutoSchema()
    authentication_classes = (CookieJWTAuthentication, SessionAuthentication)
    permission_classes = (IsAuthenticated,)
    throttle_classes = (UserRateThrottle,)

    def post(
        self,
        request: Request,
        *args: Any,
        **kwargs: Any,
    ) -> Response | Any:
        """Save planning.

        Args:
            request: HTTP request with planning data (month, amount,
                type, category_id).
            *args: Additional positional arguments.
            **kwargs: Additional keyword arguments.

        Returns:
            Response: JSON response with success flag and saved amount.

        Raises:
            ValidationError: When request data format is invalid.
        """
        request_with_container = cast('RequestWithContainer', request)
        user = cast('User', request.user)
        data = _request_data(request)
        budget_scope, scope_users, _choices, _selected_group_id = (
            _resolve_budget_scope(
                user,
                request,
            )
        )
        try:
            _validate_requested_budget_scope(request, budget_scope)
            _explicit_budget_group(user, request)
        except FormValidationError as e:
            return _budget_validation_error_response(e)

        try:
            month = date.fromisoformat(data['month'])
        except (ValueError, KeyError) as e:
            raise ValidationError(
                detail='Invalid month format. Expected ISO format (YYYY-MM-DD)',
                code='invalid_month_format',
            ) from e

        try:
            amount = _clean_budget_amount(
                data.get('amount'),
                required=False,
            )
        except FormValidationError as e:
            return _budget_amount_error(request, 'amount', e)

        type_ = data.get('type')
        category_id = _clean_category_id(
            data.get('category_id'),
            required=True,
        )
        budget_service = (
            request_with_container.container.budget.budget_service()
        )

        category_lookup: dict[str, Any] = {
            'id': category_id,
            'type': type_,
        }
        if budget_scope == 'family':
            category_lookup['user__in'] = scope_users
        else:
            category_lookup['user'] = user
        category = get_object_or_404(Category, **category_lookup)
        budget_user = category.user if budget_scope == 'family' else user
        currency = _requested_currency(request, scope_users)
        try:
            budget = budget_service.upsert_category_budget(
                user=budget_user,
                category=category,
                period=month,
                currency=currency,
                amount_limit=Decimal(str(amount)),
            )
        except FormValidationError as e:
            return _budget_validation_error_response(e)

        if _is_htmx_request(request):
            return render_budget_matrix_save_response(
                request,
                user=user,
                saved_budget=budget,
                budget_type=str(type_),
                currency=currency,
            )

        return Response(
            {'success': True, 'amount': str(budget.amount_limit)},
            status=status.HTTP_200_OK,
        )


@extend_schema(
    tags=['budget'],
    summary='Сохранить бюджетный лимит',
    description=(
        'Сохраняет месячный лимит расходов для категории или всего бюджета'
    ),
    request={
        'type': 'object',
        'properties': {
            'month': {'type': 'string', 'format': 'date'},
            'amount_limit': {'type': 'number'},
            'alert_threshold': {'type': 'integer'},
            'category_id': {'type': 'integer', 'nullable': True},
        },
        'required': ['month', 'amount_limit'],
    },
    responses={
        200: OpenApiResponse(
            description='Бюджетный лимит сохранён',
            response={
                'type': 'object',
                'properties': {
                    'success': {'type': 'boolean'},
                    'amount_limit': {'type': 'string'},
                },
            },
        ),
        400: OpenApiResponse(description='Неверные данные запроса'),
    },
)
class SaveBudgetLimitAPIView(APIView, UserAuthMixin, FormErrorHandlingMixin):
    """API view for saving monthly expense budget limits."""

    schema = AutoSchema()
    authentication_classes = (CookieJWTAuthentication, SessionAuthentication)
    permission_classes = (IsAuthenticated,)
    throttle_classes = (UserRateThrottle,)

    def post(
        self,
        request: Request,
        *args: Any,
        **kwargs: Any,
    ) -> Response | Any:
        user = cast('User', request.user)
        data = _request_data(request)
        budget_scope, scope_users, _choices, selected_group_id = (
            _resolve_budget_scope(
                user,
                request,
            )
        )

        month = parse_budget_month(data.get('month'))
        if month is None:
            raise ValidationError(
                detail=(
                    'Invalid month format. '
                    'Expected ISO format (YYYY-MM or YYYY-MM-DD)'
                ),
                code='invalid_month_format',
            )

        try:
            amount_limit = _clean_budget_amount(
                data.get('amount_limit'),
            )
        except FormValidationError as e:
            return _budget_amount_error(request, 'amount_limit', e)

        category_id = _clean_category_id(
            data.get('category_id'),
            required=False,
        )

        try:
            alert_threshold = int(data.get('alert_threshold') or 80)
        except (TypeError, ValueError) as e:
            raise ValidationError(
                detail='Invalid alert_threshold value',
                code='invalid_alert_threshold',
            ) from e

        if (
            alert_threshold < constants.ONE
            or alert_threshold > constants.ONE_HUNDRED
        ):
            raise ValidationError(
                detail='alert_threshold must be between 1 and 100',
                code='invalid_alert_threshold',
            )

        currency = _requested_currency(request, scope_users)
        saved_result = self._persist_budget_limit(
            request=request,
            user=user,
            budget_scope=budget_scope,
            scope_users=scope_users,
            month=month,
            category_id=category_id,
            currency=currency,
            amount_limit=amount_limit,
            alert_threshold=alert_threshold,
            selected_group_id=selected_group_id,
        )
        if isinstance(saved_result, Response):
            return saved_result
        saved, previous_section_signature = saved_result

        if _is_htmx_request(request):
            return render_month_budget_save_response(
                request,
                user=user,
                saved_budget=saved,
                currency=currency,
                previous_section_signature=previous_section_signature,
            )

        return Response(
            {'success': True, 'amount_limit': str(saved.amount_limit)},
            status=status.HTTP_200_OK,
        )

    def _persist_budget_limit(
        self,
        *,
        request: Request,
        user: User,
        budget_scope: str,
        scope_users: list[User],
        month: date,
        category_id: int | None,
        currency: str,
        amount_limit: Decimal,
        alert_threshold: int,
        selected_group_id: str | None,
    ) -> tuple[Budget, ExpenseSectionSignature | None] | Response:
        container = cast('RequestWithContainer', request).container
        budget_repository: BudgetRepository = (
            container.budget.budget_repository()
        )
        try:
            _validate_requested_budget_scope(request, budget_scope)
            selected_group = (
                _explicit_budget_group(user, request)
                if category_id is not None
                else _budget_group_for_write(user, budget_scope, request)
            )
        except FormValidationError as e:
            return _budget_validation_error_response(e)
        if category_id is not None:
            category_lookup: dict[str, Any] = {'id': category_id}
            if budget_scope == 'family':
                category_lookup['user__in'] = scope_users
            else:
                category_lookup['user'] = user
            category = get_object_or_404(Category, **category_lookup)
            budget_service = cast(
                'BudgetServiceProtocol',
                container.budget.budget_service(),
            )
            previous_section_signature: ExpenseSectionSignature | None = None
            if category.type == TransactionType.EXPENSE and _is_htmx_request(
                request,
            ):
                previous_section_signature = (
                    expense_section_signature_for_request(
                        request,
                        user=user,
                        selected_month=month,
                        currency=currency,
                        budget_scope=budget_scope,
                        scope_users=scope_users,
                        selected_group=_budget_group(
                            user,
                            budget_scope,
                            selected_group_id,
                        ),
                    )
                )
            try:
                saved_budget = budget_service.upsert_category_budget(
                    user=category.user,
                    category=category,
                    period=month,
                    currency=currency,
                    amount_limit=amount_limit,
                    alert_threshold=alert_threshold,
                )
            except FormValidationError as e:
                return _budget_validation_error_response(e)
            return saved_budget, previous_section_signature
        if selected_group is not None:
            saved_overall = budget_repository.upsert_overall_budget_for_group(
                group=selected_group,
                period=month,
                currency=currency,
                amount_limit=amount_limit,
                alert_threshold=alert_threshold,
            )
            return saved_overall, None
        saved_overall = budget_repository.upsert_overall_budget_for_user(
            user=user,
            period=month,
            currency=currency,
            amount_limit=amount_limit,
            alert_threshold=alert_threshold,
        )
        return saved_overall, None


@extend_schema(
    tags=['budget'],
    summary='Переключить обязательность категории',
    description=(
        'Переключает признак обязательности собственной расходной категории'
    ),
    request={
        'type': 'object',
        'properties': {
            'category_id': {'type': 'integer'},
            'month': {'type': 'string', 'format': 'date'},
        },
        'required': ['category_id'],
    },
    responses={
        200: OpenApiResponse(description='Признак переключён'),
        400: OpenApiResponse(description='Неверные данные запроса'),
        404: OpenApiResponse(description='Категория не найдена'),
    },
)
class ToggleMandatoryAPIView(APIView, UserAuthMixin, FormErrorHandlingMixin):
    """Toggle the mandatory flag of an expense category."""

    schema = AutoSchema()
    authentication_classes = (CookieJWTAuthentication, SessionAuthentication)
    permission_classes = (IsAuthenticated,)
    throttle_classes = (UserRateThrottle,)

    def post(
        self,
        request: Request,
        *args: Any,
        **kwargs: Any,
    ) -> Response | Any:
        user = cast('User', request.user)
        data = _request_data(request)
        category_id = _clean_category_id(
            data.get('category_id'),
            required=True,
        )
        category = get_object_or_404(Category, pk=category_id, user=user)
        workspace_context: (
            tuple[
                date,
                str,
                list[User],
                Group | None,
                str | None,
                str,
            ]
            | None
        ) = None
        if _is_htmx_request(request):
            month = parse_budget_month(data.get('month'))
            if month is None:
                raise ValidationError(
                    detail=(
                        'Invalid month format. '
                        'Expected ISO format (YYYY-MM or YYYY-MM-DD)'
                    ),
                    code='invalid_month_format',
                )
            budget_scope, scope_users, _choices, selected_group_id = (
                _resolve_budget_scope(user, request)
            )
            try:
                _validate_requested_budget_scope(request, budget_scope)
            except FormValidationError as e:
                return _budget_validation_error_response(e)
            selected_group = _budget_group(
                user,
                budget_scope,
                selected_group_id,
            )
            currency = _requested_currency(request, scope_users)
            workspace_context = (
                month,
                budget_scope,
                scope_users,
                selected_group,
                selected_group_id,
                currency,
            )
        container = cast('RequestWithContainer', request).container
        category_service = cast(
            'CategoryServiceProtocol',
            container.transactions.category_service(),
        )
        try:
            category = category_service.toggle_mandatory(user, category)
        except FormValidationError as e:
            return _budget_validation_error_response(e)
        except Category.DoesNotExist as exc:
            raise Http404(_('Категория не найдена.')) from exc

        if workspace_context is not None:
            (
                month,
                budget_scope,
                scope_users,
                selected_group,
                selected_group_id,
                currency,
            ) = workspace_context
            return render_month_workspace_response(
                request,
                user=user,
                selected_month=month,
                budget_scope=budget_scope,
                scope_users=scope_users,
                selected_group=selected_group,
                selected_group_id=selected_group_id,
                currency=currency,
            )

        return Response(
            {
                'success': True,
                'category_id': category.pk,
                'is_mandatory': category.is_mandatory,
            },
            status=status.HTTP_200_OK,
        )


@extend_schema(
    tags=['budget'],
    summary='Предпросмотр быстрого заполнения месяца',
    description=(
        'Возвращает количество категорий и итоговые суммы заполнения месяца'
    ),
    responses={
        200: OpenApiResponse(description='Предпросмотр заполнения'),
        400: OpenApiResponse(description='Неверные параметры запроса'),
    },
)
class AutofillPreviewAPIView(APIView, UserAuthMixin, FormErrorHandlingMixin):
    """HTMX/JSON preview of a month autofill plan."""

    schema = AutoSchema()
    authentication_classes = (CookieJWTAuthentication, SessionAuthentication)
    permission_classes = (IsAuthenticated,)
    throttle_classes = (UserRateThrottle,)

    def get(
        self,
        request: Request,
        *args: Any,
        **kwargs: Any,
    ) -> Response | Any:
        if str(_autofill_param(request, 'close') or '') == '1':
            return HttpResponse()
        user = cast('User', request.user)
        month, source, mode = _autofill_request_params(request)
        budget_scope, scope_users, group, group_id = _autofill_scope(
            user,
            request,
        )
        autofill_users, _owner, _choices = _resolve_owner_filter(
            request,
            user,
            budget_scope,
            scope_users,
        )
        currency = _autofill_currency(request, scope_users)
        container = cast('RequestWithContainer', request).container
        service = cast(
            'BudgetServiceProtocol',
            container.budget.budget_service(),
        )
        try:
            preview = service.preview_autofill(
                user=user,
                month=month,
                currency=currency,
                source=source,
                mode=mode,
                users=autofill_users,
                group=group,
                family_scope=budget_scope == constants.FAMILY_SCOPE,
            )
        except BudgetDataError as error:
            raise ValidationError(
                detail=str(error),
                code='invalid_autofill',
            ) from error
        if _is_htmx_request(request):
            return render(
                request,
                'budget/partials/_autofill_dialog.html',
                {
                    'preview': preview,
                    'month': month,
                    'source': source,
                    'mode': mode,
                    'scope': budget_scope,
                    'group_id': group_id or '',
                    'owner': str(_autofill_param(request, 'owner') or ''),
                    'currency': currency,
                    'can_apply': (
                        not preview['source_empty']
                        and (
                            preview['categories_count'] > 0
                            or preview['overall_limit'] is not None
                        )
                    ),
                },
            )
        return Response(
            _autofill_preview_payload(preview),
            status=status.HTTP_200_OK,
        )


@extend_schema(
    tags=['budget'],
    summary='Применить быстрое заполнение месяца',
    description=('Заполняет бюджеты выбранного месяца по источнику и режиму'),
    responses={
        200: OpenApiResponse(description='Заполнение применено'),
        400: OpenApiResponse(description='Неверные параметры запроса'),
    },
)
class AutofillApplyAPIView(APIView, UserAuthMixin, FormErrorHandlingMixin):
    """Apply a month autofill plan and return the refreshed month."""

    schema = AutoSchema()
    authentication_classes = (CookieJWTAuthentication, SessionAuthentication)
    permission_classes = (IsAuthenticated,)
    throttle_classes = (UserRateThrottle,)

    def post(
        self,
        request: Request,
        *args: Any,
        **kwargs: Any,
    ) -> Response | Any:
        user = cast('User', request.user)
        month, source, mode = _autofill_request_params(request)
        budget_scope, scope_users, group, group_id = _autofill_scope(
            user,
            request,
        )
        autofill_users, _owner, _choices = _resolve_owner_filter(
            request,
            user,
            budget_scope,
            scope_users,
        )
        currency = _autofill_currency(request, scope_users)
        container = cast('RequestWithContainer', request).container
        service = cast(
            'BudgetServiceProtocol',
            container.budget.budget_service(),
        )
        try:
            result = service.apply_autofill(
                user=user,
                month=month,
                currency=currency,
                source=source,
                mode=mode,
                users=autofill_users,
                group=group,
                family_scope=budget_scope == constants.FAMILY_SCOPE,
            )
        except BudgetDataError as error:
            raise ValidationError(
                detail=str(error),
                code='invalid_autofill',
            ) from error
        notice = _autofill_notice(result)
        if _is_htmx_request(request):
            return render_month_autofill_response(
                request,
                user=user,
                selected_month=month,
                budget_scope=budget_scope,
                scope_users=scope_users,
                selected_group=group,
                selected_group_id=group_id,
                currency=currency,
                notice=notice,
            )
        payload = _autofill_preview_payload(result)
        payload['message'] = notice
        payload['success'] = not result['source_empty']
        return Response(payload, status=status.HTTP_200_OK)


def _debt_target_input(data: Mapping[str, Any]) -> tuple[str, int]:
    target_type = str(data.get('target_type') or '').strip()
    if target_type not in ('loan', 'credit_card'):
        raise ValidationError(
            detail=_('Некорректный тип обязательства.'),
            code='invalid_target_type',
        )
    target_id = positive_int(str(data.get('target_id') or ''))
    if target_id is None:
        raise ValidationError(
            detail=_('Некорректный идентификатор обязательства.'),
            code='invalid_target_id',
        )
    return target_type, target_id


def _find_debt_loan(
    *,
    target_id: int,
    user: User,
    scope_users: list[User],
    budget_scope: str,
) -> Loan:
    lookup: dict[str, Any] = {'pk': target_id}
    if budget_scope == constants.FAMILY_SCOPE:
        lookup['user__in'] = scope_users
    else:
        lookup['user'] = user
    return get_object_or_404(Loan, **lookup)


def _find_debt_account(
    *,
    target_id: int,
    user: User,
    scope_users: list[User],
    budget_scope: str,
) -> Account:
    lookup: dict[str, Any] = {
        'pk': target_id,
        'type_account__in': constants.CREDIT_ACCOUNT_TYPES,
    }
    if budget_scope == constants.FAMILY_SCOPE:
        lookup['user__in'] = scope_users
    else:
        lookup['user'] = user
    return get_object_or_404(Account, **lookup)


@extend_schema(
    tags=['budget'],
    summary='Сохранить план погашения долга',
    description=(
        'Сохраняет ручной план погашения кредита или кредитной карты '
        'на выбранный месяц; пустое значение возвращает авто-подстановку.'
    ),
    request={
        'type': 'object',
        'properties': {
            'month': {'type': 'string', 'format': 'date'},
            'target_type': {
                'type': 'string',
                'enum': ['loan', 'credit_card'],
            },
            'target_id': {'type': 'integer'},
            'amount_plan': {'type': 'string'},
            'scope': {'type': 'string', 'enum': ['my', 'family']},
            'group_id': {'type': 'integer', 'nullable': True},
            'currency': {'type': 'string'},
        },
        'required': ['month', 'target_type', 'target_id', 'amount_plan'],
    },
    responses={
        200: OpenApiResponse(description='План погашения сохранён'),
        400: OpenApiResponse(description='Неверные данные запроса'),
        404: OpenApiResponse(description='Кредит или счёт не найдены'),
    },
)
class SaveDebtPlanAPIView(APIView, UserAuthMixin, FormErrorHandlingMixin):
    """Save a manual debt repayment plan for a month."""

    schema = AutoSchema()
    authentication_classes = (CookieJWTAuthentication, SessionAuthentication)
    permission_classes = (IsAuthenticated,)
    throttle_classes = (UserRateThrottle,)

    def post(
        self,
        request: Request,
        *args: Any,
        **kwargs: Any,
    ) -> Response | Any:
        user = cast('User', request.user)
        data = _request_data(request)
        month = parse_budget_month(data.get('month'))
        if month is None:
            raise ValidationError(
                detail=_(
                    'Некорректный формат месяца. '
                    'Ожидается ISO-формат (YYYY-MM или YYYY-MM-DD).',
                ),
                code='invalid_month_format',
            )
        target_type, target_id = _debt_target_input(data)
        if 'amount_plan' not in data:
            raise ValidationError(
                detail=_('Поле amount_plan обязательно.'),
                code='invalid_request_data',
            )
        raw_amount = data['amount_plan']
        amount_plan: Decimal | None = None
        if isinstance(raw_amount, str) and raw_amount.strip() == '':
            amount_plan = None
        else:
            try:
                amount_plan = _clean_budget_amount(
                    raw_amount,
                    required=True,
                )
            except FormValidationError as e:
                return _budget_amount_error(request, 'amount_plan', e)

        budget_scope, scope_users, selected_group, group_id = _autofill_scope(
            user,
            request,
        )
        currency = _requested_currency(request, scope_users)
        container = cast('RequestWithContainer', request).container
        budget_service = cast(
            'BudgetServiceProtocol',
            container.budget.budget_service(),
        )
        loan: Loan | None = None
        account: Account | None = None
        if target_type == 'loan':
            loan = _find_debt_loan(
                target_id=target_id,
                user=user,
                scope_users=scope_users,
                budget_scope=budget_scope,
            )
            plan_user = loan.user
        else:
            account = _find_debt_account(
                target_id=target_id,
                user=user,
                scope_users=scope_users,
                budget_scope=budget_scope,
            )
            plan_user = account.user
        try:
            budget_service.save_debt_plan(
                user=plan_user,
                loan=loan,
                account=account,
                period=month,
                currency=currency,
                amount_plan=amount_plan,
            )
        except FormValidationError as e:
            return _budget_validation_error_response(e)

        if _is_htmx_request(request):
            return render_month_debt_save_response(
                request,
                user=user,
                target_type=target_type,
                target_id=target_id,
                selected_month=month,
                budget_scope=budget_scope,
                scope_users=scope_users,
                selected_group=selected_group,
                selected_group_id=group_id,
                currency=currency,
            )
        return Response(
            {
                'success': True,
                'target_type': target_type,
                'target_id': target_id,
                'amount_plan': (
                    str(amount_plan) if amount_plan is not None else None
                ),
            },
            status=status.HTTP_200_OK,
        )


def _optimize_preview_payload(
    preview: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        'month': preview['month'].isoformat(),
        'currency': preview['currency'],
        'current_free_balance_plan': str(preview['current_free_balance_plan']),
        'default_target': str(preview['default_target']),
        'flexible_plan_total': str(preview['flexible_plan_total']),
        'has_candidates': preview['has_candidates'],
        'candidates': [
            {
                'category_id': item['category_id'],
                'name': item['name'],
                'parent_name': item['parent_name'],
                'owner_username': item['owner_username'],
                'owner_id': item['owner_id'],
                'current_plan': str(item['current_plan']),
                'avg_3m': str(item['avg_3m']),
                'excess_over_avg': str(item['excess_over_avg']),
                'best_month_fact': (
                    str(item['best_month_fact'])
                    if item['best_month_fact'] is not None
                    else None
                ),
                'best_month_target': (
                    str(item['best_month_target'])
                    if item['best_month_target'] is not None
                    else None
                ),
                'step_minus_10': str(item['step_minus_10']),
                'step_minus_20': str(item['step_minus_20']),
            }
            for item in preview['candidates']
        ],
    }


def _parse_optimization_mapping(
    raw_changes: Mapping[Any, Any],
) -> dict[int, Decimal]:
    parsed: dict[int, Decimal] = {}
    for raw_id, raw_amount in raw_changes.items():
        cat_id = positive_int(str(raw_id))
        if cat_id is None:
            raise ValidationError(
                detail=_('Некорректный идентификатор категории.'),
                code='invalid_category_id',
            )
        parsed[cat_id] = _parse_non_negative_decimal(raw_amount)
    return parsed


def _parse_optimization_list(raw_changes: list[Any]) -> dict[int, Decimal]:
    parsed: dict[int, Decimal] = {}
    for entry in raw_changes:
        if not isinstance(entry, Mapping):
            raise ValidationError(
                detail=_('Некорректный формат изменений.'),
                code='invalid_changes',
            )
        cat_id = positive_int(str(entry.get('category_id') or ''))
        if cat_id is None:
            raise ValidationError(
                detail=_('Некорректный идентификатор категории.'),
                code='invalid_category_id',
            )
        parsed[cat_id] = _parse_non_negative_decimal(entry.get('amount'))
    return parsed


def _parse_optimization_changes(request: Request) -> dict[int, Decimal]:
    if 'changes' in request.data:
        raw_changes: Any = request.data.get('changes')
        if isinstance(raw_changes, Mapping):
            return _parse_optimization_mapping(raw_changes)
        if isinstance(raw_changes, list):
            return _parse_optimization_list(raw_changes)
        raise ValidationError(
            detail=_('Некорректный формат изменений.'),
            code='invalid_changes',
        )
    parsed: dict[int, Decimal] = {}
    for key, value in request.data.items():
        if not key.startswith('plan_'):
            continue
        cat_id = positive_int(key.removeprefix('plan_'))
        if cat_id is None:
            continue
        raw_val = '' if value is None else str(value).strip()
        if not raw_val:
            continue
        parsed[cat_id] = _parse_non_negative_decimal(raw_val)
    return parsed


_MAX_BUDGET_AMOUNT = Decimal('9999999999.99')
_MIN_BUDGET_EXPONENT = -2


def _validate_optimization_owner(
    request: Request,
    budget_scope: str,
    scope_users: list[User],
) -> None:
    if budget_scope != constants.FAMILY_SCOPE or len(scope_users) <= 1:
        return
    raw_owner = str(_autofill_param(request, 'owner') or '').strip()
    if raw_owner in ('', 'all', 'me', 'my'):
        return
    allowed = {
        value
        for member in scope_users
        for value in (str(member.pk), member.username)
    }
    if raw_owner not in allowed:
        raise ValidationError(
            detail=_('Некорректный владелец бюджета.'),
            code='invalid_owner',
        )


def _parse_non_negative_decimal(value: Any) -> Decimal:
    if value is None:
        raise ValidationError(
            detail=_('Некорректная сумма.'),
            code='invalid_amount',
        )
    cleaned = (
        str(value).replace(' ', '').replace('\u00a0', '').replace(',', '.')
    )
    if not cleaned:
        raise ValidationError(
            detail=_('Некорректная сумма.'),
            code='invalid_amount',
        )
    try:
        amount = Decimal(cleaned)
    except InvalidOperation as error:
        raise ValidationError(
            detail=_('Некорректная сумма.'),
            code='invalid_amount',
        ) from error
    if not amount.is_finite() or amount < 0:
        raise ValidationError(
            detail=_('Сумма не может быть отрицательной.'),
            code='invalid_amount',
        )
    exponent = amount.as_tuple().exponent
    if isinstance(exponent, int) and exponent < _MIN_BUDGET_EXPONENT:
        raise ValidationError(
            detail=_('Допустимо не более двух знаков после запятой.'),
            code='invalid_amount',
        )
    if amount > _MAX_BUDGET_AMOUNT:
        raise ValidationError(
            detail=_('Сумма превышает допустимый предел.'),
            code='invalid_amount',
        )
    return amount


@extend_schema(
    tags=['budget'],
    summary='Предпросмотр симулятора оптимизации бюджета',
    description=(
        'Возвращает гибкие расходные категории с планом > 0, средним за 3 '
        'месяца и лучшим месяцем за 6 завершённых месяцев.'
    ),
    responses={
        200: OpenApiResponse(description='Предпросмотр оптимизации'),
        400: OpenApiResponse(description='Неверные параметры запроса'),
    },
)
class BudgetOptimizePreviewAPIView(
    APIView,
    UserAuthMixin,
    FormErrorHandlingMixin,
):
    """HTMX/JSON preview for the budget optimization simulator."""

    schema = AutoSchema()
    authentication_classes = (CookieJWTAuthentication, SessionAuthentication)
    permission_classes = (IsAuthenticated,)
    throttle_classes = (UserRateThrottle,)

    def get(
        self,
        request: Request,
        *args: Any,
        **kwargs: Any,
    ) -> Response | Any:
        if str(_autofill_param(request, 'close') or '') == '1':
            return HttpResponse()
        user = cast('User', request.user)
        month, _source, _mode = _autofill_request_params(request)
        budget_scope, scope_users, group, group_id = _autofill_scope(
            user,
            request,
        )
        _validate_optimization_owner(request, budget_scope, scope_users)
        opt_users, owner, _choices = _resolve_owner_filter(
            request,
            user,
            budget_scope,
            scope_users,
        )
        currency = _autofill_currency(request, scope_users)
        target_raw = _autofill_param(request, 'target')
        target_amount: Decimal | None = None
        if target_raw not in (None, ''):
            target_amount = _parse_non_negative_decimal(target_raw)
        container = cast('RequestWithContainer', request).container
        service = cast(
            'BudgetServiceProtocol',
            container.budget.budget_service(),
        )
        try:
            preview = service.get_optimization_preview(
                user=user,
                month=month,
                currency=currency,
                users=opt_users,
                group=group,
                target_amount=target_amount,
                family_scope=budget_scope == constants.FAMILY_SCOPE,
            )
        except BudgetDataError as error:
            raise ValidationError(
                detail=str(error),
                code='invalid_optimize_preview',
            ) from error
        if _is_htmx_request(request):
            return render(
                request,
                'budget/partials/_optimize_dialog.html',
                {
                    'preview': preview,
                    'month': month,
                    'scope': budget_scope,
                    'group_id': group_id or '',
                    'owner': owner or '',
                    'currency': currency,
                    'is_family_scope': budget_scope == constants.FAMILY_SCOPE,
                },
            )
        return Response(
            _optimize_preview_payload(preview),
            status=status.HTTP_200_OK,
        )


@extend_schema(
    tags=['budget'],
    summary='Применить изменения симулятора оптимизации бюджета',
    description=(
        'Атомарно обновляет планы выбранных гибких расходных категорий.'
    ),
    responses={
        200: OpenApiResponse(description='Оптимизация применена'),
        400: OpenApiResponse(description='Неверные параметры запроса'),
    },
)
class BudgetOptimizeApplyAPIView(
    APIView,
    UserAuthMixin,
    FormErrorHandlingMixin,
):
    """Apply draft optimization changes atomically."""

    schema = AutoSchema()
    authentication_classes = (CookieJWTAuthentication, SessionAuthentication)
    permission_classes = (IsAuthenticated,)
    throttle_classes = (UserRateThrottle,)

    def post(
        self,
        request: Request,
        *args: Any,
        **kwargs: Any,
    ) -> Response | Any:
        user = cast('User', request.user)
        month, _source, _mode = _autofill_request_params(request)
        budget_scope, scope_users, group, group_id = _autofill_scope(
            user,
            request,
        )
        _validate_optimization_owner(request, budget_scope, scope_users)
        opt_users, _owner, _choices = _resolve_owner_filter(
            request,
            user,
            budget_scope,
            scope_users,
        )
        currency = _autofill_currency(request, scope_users)
        changes = _parse_optimization_changes(request)
        container = cast('RequestWithContainer', request).container
        service = cast(
            'BudgetServiceProtocol',
            container.budget.budget_service(),
        )
        try:
            result = service.apply_optimization(
                user=user,
                month=month,
                currency=currency,
                users=opt_users,
                group=group,
                changes=changes,
            )
        except BudgetDataError as error:
            raise ValidationError(
                detail=str(error),
                code='invalid_optimize_apply',
            ) from error
        saved_formatted = f'{result["saved_total"]:.0f}'.replace(',', ' ')
        notice = _(
            'Обновлено категорий: %(count)d · высвобождено '
            '%(saved)s %(currency)s',
        ) % {
            'count': result['updated_count'],
            'saved': saved_formatted,
            'currency': currency,
        }
        if _is_htmx_request(request):
            return render_month_workspace_response(
                request,
                user=user,
                selected_month=month,
                budget_scope=budget_scope,
                scope_users=scope_users,
                selected_group=group,
                selected_group_id=group_id,
                currency=currency,
                notice=notice,
                clear_optimize_dialog=True,
                refresh_overall_form=True,
            )
        return Response(
            {
                'success': True,
                'updated_count': result['updated_count'],
                'saved_total': str(result['saved_total']),
                'message': notice,
            },
            status=status.HTTP_200_OK,
        )

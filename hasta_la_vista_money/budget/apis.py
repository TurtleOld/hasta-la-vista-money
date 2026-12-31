"""DRF API views for budget app."""

from datetime import date
from decimal import Decimal
from json import dumps
from typing import TYPE_CHECKING, Any, cast

from django.core.exceptions import ValidationError as FormValidationError
from django.shortcuts import get_object_or_404, render
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.utils import (
    OpenApiResponse,
    extend_schema,
)
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import ValidationError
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
from hasta_la_vista_money.budget.presentation import build_budget_matrix_context
from hasta_la_vista_money.budget.serializers import BudgetCurrencySerializer
from hasta_la_vista_money.budget.services.budget import get_categories
from hasta_la_vista_money.budget.views import (
    _budget_group,
    _budget_group_for_write,
    _explicit_budget_group,
    _resolve_budget_scope,
    _validate_requested_budget_scope,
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
from hasta_la_vista_money.transactions.models import Category, TransactionType
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from django.http import HttpRequest

    from hasta_la_vista_money.budget.protocols.services import (
        BudgetServiceProtocol,
    )
    from hasta_la_vista_money.budget.repositories import BudgetRepository
    from hasta_la_vista_money.core.types import RequestWithContainer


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


def _budget_range_from_request(request: Request) -> str:
    range_value = request.query_params.get('range')
    if range_value is None:
        range_value = request.data.get('range')
    return str(range_value or '6')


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


def _render_budget_matrix(request: Request, table_type: str) -> Any:
    request_with_container = cast('RequestWithContainer', request)
    user = cast('User', request.user)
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
    months = (
        request_with_container.container.budget.budget_repository().get_periods(
            scope_users,
            group=selected_group,
        )
    )
    budget_service = request_with_container.container.budget.budget_service()
    analytics_currency = get_analytics_currency(
        cast('HttpRequest', request),
        scope_users,
    )

    if table_type == TransactionType.EXPENSE:
        categories = list(
            get_categories(user, TransactionType.EXPENSE, users=scope_users),
        )
        data = budget_service.aggregate_expense_table(
            user=user,
            months=months,
            expense_categories=categories,
            currency=analytics_currency.currency,
            users=scope_users,
        )
        context = build_budget_matrix_context(
            table_type=TransactionType.EXPENSE,
            months=data['months'],
            rows=data['expense_data'],
            total_fact=data['total_fact_expense'],
            total_plan=data['total_plan_expense'],
            selected_range=_budget_range_from_request(request),
        )
    else:
        categories = list(
            get_categories(user, TransactionType.INCOME, users=scope_users),
        )
        data = budget_service.aggregate_income_table(
            user=user,
            months=months,
            income_categories=categories,
            currency=analytics_currency.currency,
            users=scope_users,
        )
        context = build_budget_matrix_context(
            table_type=TransactionType.INCOME,
            months=data['months'],
            rows=data['income_data'],
            total_fact=data['total_fact_income'],
            total_plan=data['total_plan_income'],
            selected_range=_budget_range_from_request(request),
        )

    context.update(
        {
            'budget_scope': budget_scope,
            'budget_scope_choices': budget_scope_choices,
            'selected_group_id': selected_group_id,
            'analytics_currency': analytics_currency,
        },
    )
    return render(request, 'budget/partials/_budget_matrix.html', context)


def _render_budget_limits(request: Request) -> Any:
    request_with_container = cast('RequestWithContainer', request)
    user = cast('User', request.user)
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
    months = (
        request_with_container.container.budget.budget_repository().get_periods(
            scope_users,
            group=selected_group,
        )
    )
    expense_categories = list(
        get_categories(user, TransactionType.EXPENSE, users=scope_users),
    )
    budget_service = request_with_container.container.budget.budget_service()
    analytics_currency = get_analytics_currency(
        cast('HttpRequest', request),
        scope_users,
    )
    context = {
        'budget_limit_overview': budget_service.aggregate_budget_limit_overview(
            user=user,
            months=months,
            expense_categories=expense_categories,
            currency=analytics_currency.currency,
            users=scope_users,
            group=selected_group,
            family_scope=budget_scope == 'family',
        ),
        'budget_scope': budget_scope,
        'budget_scope_choices': budget_scope_choices,
        'selected_group_id': selected_group_id,
        'analytics_currency': analytics_currency,
    }
    return render(request, 'budget/partials/_budget_limits.html', context)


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
            month = date.fromisoformat(request.data['month'])
        except (ValueError, KeyError) as e:
            raise ValidationError(
                detail='Invalid month format. Expected ISO format (YYYY-MM-DD)',
                code='invalid_month_format',
            ) from e

        try:
            amount = _clean_budget_amount(
                request.data.get('amount'),
                required=False,
            )
        except FormValidationError as e:
            return _budget_amount_error(request, 'amount', e)

        type_ = request.data.get('type')
        category_id = _clean_category_id(
            request.data.get('category_id'),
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
        try:
            budget = budget_service.upsert_category_budget(
                user=budget_user,
                category=category,
                period=month,
                currency=_requested_currency(request, scope_users),
                amount_limit=Decimal(str(amount)),
            )
        except FormValidationError as e:
            return _budget_validation_error_response(e)

        if _is_htmx_request(request):
            return _render_budget_matrix(request, str(type_))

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
        budget_scope, scope_users, _choices, _selected_group_id = (
            _resolve_budget_scope(
                user,
                request,
            )
        )

        try:
            month = date.fromisoformat(request.data['month']).replace(day=1)
        except (ValueError, KeyError) as e:
            raise ValidationError(
                detail='Invalid month format. Expected ISO format (YYYY-MM-DD)',
                code='invalid_month_format',
            ) from e

        try:
            amount_limit = _clean_budget_amount(
                request.data.get('amount_limit'),
            )
        except FormValidationError as e:
            return _budget_amount_error(request, 'amount_limit', e)

        category_id = _clean_category_id(
            request.data.get('category_id'),
            required=False,
        )

        try:
            alert_threshold = int(request.data.get('alert_threshold') or 80)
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

        saved = self._persist_budget_limit(
            request=request,
            user=user,
            budget_scope=budget_scope,
            scope_users=scope_users,
            month=month,
            category_id=category_id,
            currency=_requested_currency(request, scope_users),
            amount_limit=amount_limit,
            alert_threshold=alert_threshold,
        )
        if isinstance(saved, Response):
            return saved

        if _is_htmx_request(request):
            return _render_budget_limits(request)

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
    ) -> Budget | Response:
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
            category_lookup = {
                'id': category_id,
                'type': TransactionType.EXPENSE,
            }
            if budget_scope == 'family':
                category_lookup['user__in'] = scope_users
            else:
                category_lookup['user'] = user
            category = get_object_or_404(Category, **category_lookup)
            budget_service = cast(
                'BudgetServiceProtocol',
                container.budget.budget_service(),
            )
            try:
                return budget_service.upsert_category_budget(
                    user=category.user,
                    category=category,
                    period=month,
                    currency=currency,
                    amount_limit=amount_limit,
                    alert_threshold=alert_threshold,
                )
            except FormValidationError as e:
                return _budget_validation_error_response(e)
        if selected_group is not None:
            return budget_repository.upsert_overall_budget_for_group(
                group=selected_group,
                period=month,
                currency=currency,
                amount_limit=amount_limit,
                alert_threshold=alert_threshold,
            )
        return budget_repository.upsert_overall_budget_for_user(
            user=user,
            period=month,
            currency=currency,
            amount_limit=amount_limit,
            alert_threshold=alert_threshold,
        )

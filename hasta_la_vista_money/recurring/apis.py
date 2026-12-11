"""API of the recurring operations domain.

The composer asks one question: which waiting planned dates of mine may
the movement I am typing be closing. The answer is a suggestion list for
the form; the save itself links the date through the action service, under
a lock, so a stale answer can never close two dates with one movement.
"""

from typing import TYPE_CHECKING, Any, cast

from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from hasta_la_vista_money import constants
from hasta_la_vista_money.authentication.authentication import (
    CookieJWTAuthentication,
)
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.recurring.models import PlannedOperation
from hasta_la_vista_money.recurring.types import MovementCriteria
from hasta_la_vista_money.transactions.models import TransactionType

if TYPE_CHECKING:
    from hasta_la_vista_money.core.types import RequestWithContainer
    from hasta_la_vista_money.users.models import User


class PlannedMatchQuerySerializer(serializers.Serializer[Any]):
    """What the composer knows about the movement being typed.

    Only the type and the account are required: the request is sent while
    the user is still filling the form, and an empty amount or date must
    narrow nothing rather than answer nothing.
    """

    type = serializers.ChoiceField(
        choices=[choice for choice, _ in TransactionType.choices],
        required=True,
    )
    account = serializers.IntegerField(required=True, min_value=1)
    date = serializers.DateField(required=False, allow_null=True)
    amount = serializers.DecimalField(
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        min_value=constants.MIN_MONEY_AMOUNT,
        required=False,
        allow_null=True,
    )
    category = serializers.IntegerField(
        required=False,
        allow_null=True,
        min_value=1,
    )


def _serialize(planned: PlannedOperation) -> dict[str, Any]:
    """One waiting planned date, as the composer shows it.

    The account, the category and the currency are the ones the date was
    planned with: a schedule that has since moved keeps its past dates on
    the old account, and the composer asks about the account the user is
    filling in — a hint naming the schedule's new account would point at a
    different account than the one the date is waiting on.
    """
    category = planned.category or planned.recurring.category
    account = planned.snapshot_account or planned.recurring.account
    return {
        'id': planned.pk,
        'name': planned.recurring.name,
        'due_date': planned.due_date.strftime(
            constants.STATEMENT_DATE_FORMAT,
        ),
        'amount': float(planned.amount),
        'currency': planned.snapshot_currency,
        'account_name': account.name_account,
        'category_name': category.name,
    }


@extend_schema(
    tags=['recurring'],
    summary='Плановые операции, подходящие к новой операции',
    description=(
        'Ожидаемые плановые операции текущего пользователя, которые может '
        'закрыть создаваемая операция: тот же тип, тот же счёт и дата в '
        'пределах ±7 дней. Ничего не связывается: список только предлагается.'
    ),
    parameters=[
        OpenApiParameter(
            name='type',
            type=str,
            location=OpenApiParameter.QUERY,
            description='Тип операции: income | expense',
            required=True,
            enum=[choice for choice, _ in TransactionType.choices],
        ),
        OpenApiParameter(
            name='account',
            type=int,
            location=OpenApiParameter.QUERY,
            description='ID счёта операции',
            required=True,
        ),
        OpenApiParameter(
            name='date',
            type=str,
            location=OpenApiParameter.QUERY,
            description='Дата операции в формате ГГГГ-ММ-ДД',
            required=False,
        ),
        OpenApiParameter(
            name='amount',
            type=float,
            location=OpenApiParameter.QUERY,
            description='Сумма операции',
            required=False,
        ),
        OpenApiParameter(
            name='category',
            type=int,
            location=OpenApiParameter.QUERY,
            description='ID категории операции',
            required=False,
        ),
    ],
)
class PlannedMatchAPIView(APIView):
    """The waiting planned dates the movement being typed may close."""

    schema = AutoSchema()
    authentication_classes = (CookieJWTAuthentication, SessionAuthentication)
    permission_classes = (IsAuthenticated,)
    throttle_classes = (UserRateThrottle,)

    def get(
        self,
        request: Request,
        *args: Any,
        **kwargs: Any,
    ) -> Response:
        """Answer with the owner's own waiting dates, never anybody else's."""
        del args, kwargs
        query = PlannedMatchQuerySerializer(
            data=request.query_params.dict(),
        )
        query.is_valid(raise_exception=True)
        user = cast('User', request.user)
        account = Account.objects.filter(
            pk=query.validated_data['account'],
            user=user,
        ).first()
        if account is None:
            return Response(
                {'detail': str(_('Счёт не найден.'))},
                status=status.HTTP_400_BAD_REQUEST,
            )
        request_with_container = cast('RequestWithContainer', request)
        service = (
            request_with_container.container.recurring.planned_match_service()
        )
        matches = service.matches_for_movement(
            user,
            MovementCriteria(
                type_value=query.validated_data['type'],
                account=account,
                day=query.validated_data.get('date') or timezone.localdate(),
                amount=query.validated_data.get('amount'),
                category_id=query.validated_data.get('category'),
            ),
        )
        return Response({'matches': [_serialize(item) for item in matches]})

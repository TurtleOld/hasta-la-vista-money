from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from django.db.models import QuerySet, Sum

from hasta_la_vista_money import constants
from hasta_la_vista_money.deposits.models import (
    DepositInterestForecast,
    DepositTerm,
)
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.loan.models import PaymentMakeLoan, PaymentSchedule
from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
    RecurringOperationStatus,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


class ObligationsRepository:
    def credit_cards(self, users: Iterable['User']) -> QuerySet[Account]:
        return (
            Account.objects.filter(
                user__in=list(users),
                type_account__in=constants.CREDIT_ACCOUNT_TYPES,
                archived_at__isnull=True,
            )
            .select_related('bank', 'user')
            .order_by('pk')
        )

    def loan_schedules(
        self,
        users: Iterable['User'],
    ) -> QuerySet[PaymentSchedule]:
        return (
            PaymentSchedule.objects.filter(user__in=list(users))
            .select_related('loan', 'loan__account', 'user')
            .order_by('date', 'pk')
        )

    def loan_payments(
        self,
        users: Iterable['User'],
    ) -> QuerySet[PaymentMakeLoan]:
        return (
            PaymentMakeLoan.objects.filter(user__in=list(users))
            .only('loan_id', 'date', 'amount')
            .order_by('pk')
        )

    def active_deposit_terms(
        self,
        users: Iterable['User'],
    ) -> QuerySet[DepositTerm]:
        return (
            DepositTerm.objects.filter(
                deposit__account__user__in=list(users),
                is_current=True,
                closed_on__isnull=True,
            )
            .select_related('deposit', 'deposit__account')
            .order_by('pk')
        )

    def pending_interest_forecasts(
        self,
        users: Iterable['User'],
        today: date,
    ) -> QuerySet[DepositInterestForecast]:
        return (
            DepositInterestForecast.objects.filter(
                term__deposit__account__user__in=list(users),
                term__is_current=True,
                term__closed_on__isnull=True,
                confirmed=False,
                skipped=False,
                payout_on__lte=today,
            )
            .select_related('term__deposit__account')
            .order_by('payout_on', 'pk')
        )

    def recurring_operations(
        self,
        users: Iterable['User'],
    ) -> QuerySet[RecurringOperation]:
        return (
            RecurringOperation.objects.filter(
                user__in=list(users),
                status=RecurringOperationStatus.ACTIVE,
            )
            .select_related('account', 'category', 'user')
            .order_by('user_id', 'pk')
        )

    def expected_planned_operations(
        self,
        users: Iterable['User'],
        *,
        due_to: date,
        due_from: date | None = None,
        operation_type: str | None = None,
    ) -> QuerySet[PlannedOperation]:
        queryset = PlannedOperation.objects.filter(
            recurring__user__in=list(users),
            recurring__status=RecurringOperationStatus.ACTIVE,
            status=PlannedOperationStatus.EXPECTED,
            due_date__lte=due_to,
        )
        if due_from is not None:
            queryset = queryset.filter(due_date__gte=due_from)
        if operation_type is not None:
            queryset = queryset.filter(recurring__type=operation_type)
        return queryset.select_related(
            'recurring',
            'recurring__account',
            'recurring__user',
        ).order_by('due_date', 'pk')

    def liquid_balances_by_currency(
        self,
        users: Iterable['User'],
    ) -> dict[str, Decimal]:
        rows = (
            Account.objects.filter(
                user__in=list(users),
                archived_at__isnull=True,
                type_account__in=constants.LIQUID_ACCOUNT_TYPES,
            )
            .values('currency')
            .annotate(total=Sum('balance'))
        )
        return {
            str(row['currency']): Decimal(str(row['total'] or 0))
            for row in rows
        }

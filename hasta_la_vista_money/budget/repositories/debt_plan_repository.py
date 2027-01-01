"""Django repository for monthly debt repayment plans."""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import QuerySet

from hasta_la_vista_money.budget.models import DebtPlan
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.loan.models import Loan
from hasta_la_vista_money.users.models import User


class DebtPlanRepository:
    """Repository for DebtPlan model operations."""

    def _base_queryset(self) -> QuerySet[DebtPlan]:
        return DebtPlan.objects.select_related('user', 'loan', 'account')

    def get_for_period(
        self,
        users: Iterable[User],
        period: date,
        currency: str,
    ) -> QuerySet[DebtPlan]:
        return self._base_queryset().filter(
            user__in=list(users),
            period=period.replace(day=1),
            currency=currency,
        )

    def get_target_plan(
        self,
        *,
        period: date,
        currency: str,
        loan: Loan | None = None,
        account: Account | None = None,
    ) -> DebtPlan | None:
        queryset = self._base_queryset().filter(
            period=period.replace(day=1),
            currency=currency,
        )
        if loan is not None:
            queryset = queryset.filter(loan=loan)
        elif account is not None:
            queryset = queryset.filter(account=account)
        else:
            return None
        return queryset.first()

    def upsert(
        self,
        *,
        user: User,
        period: date,
        currency: str,
        amount_plan: Decimal,
        loan: Loan | None = None,
        account: Account | None = None,
    ) -> DebtPlan:
        normalized = period.replace(day=1)
        candidate = DebtPlan(
            user=user,
            loan=loan,
            account=account,
            period=normalized,
            currency=currency,
            amount_plan=amount_plan,
        )
        candidate.full_clean(
            validate_unique=False,
            validate_constraints=False,
        )
        lookup: dict[str, Any] = {
            'period': normalized,
            'currency': currency,
        }
        if loan is not None:
            lookup['loan'] = loan
        elif account is not None:
            lookup['account'] = account
        with transaction.atomic():
            plan, _ = DebtPlan.objects.update_or_create(
                **lookup,
                defaults={'user': user, 'amount_plan': amount_plan},
            )
        return plan

    def delete(
        self,
        *,
        period: date,
        currency: str,
        loan: Loan | None = None,
        account: Account | None = None,
    ) -> int:
        queryset = DebtPlan.objects.filter(
            period=period.replace(day=1),
            currency=currency,
        )
        if loan is not None:
            queryset = queryset.filter(loan=loan)
        elif account is not None:
            queryset = queryset.filter(account=account)
        else:
            return 0
        deleted, _ = queryset.delete()
        return deleted

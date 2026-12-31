"""Django repository for monthly budgets."""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet
from django.db.models.functions import TruncMonth
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.transactions.models import Category, Transaction
from hasta_la_vista_money.users.models import User


class BudgetRepository:
    """Repository for Budget model operations."""

    def _base_queryset(self) -> QuerySet[Budget]:
        return Budget.objects.select_related('category', 'group', 'user')

    def get_by_user(self, user: User) -> QuerySet[Budget]:
        return self._base_queryset().filter(user=user)

    def get_by_group(self, group: Group) -> QuerySet[Budget]:
        return self._base_queryset().filter(group=group)

    def filter(self, **kwargs: object) -> QuerySet[Budget]:
        return self._base_queryset().filter(**kwargs)

    def get_periods(
        self,
        users: Iterable[User],
        group: Group | None = None,
    ) -> list[date]:
        users_list = list(users)
        owner_filter = Q(user__in=users_list)
        if group is not None:
            owner_filter |= Q(group=group)
        budget_periods = Budget.objects.filter(owner_filter).values_list(
            'period',
            flat=True,
        )
        current_month = timezone.localdate().replace(day=1)
        transaction_months = (
            Transaction.objects.without_adjustments()
            .filter(user__in=users_list)
            .annotate(month=TruncMonth('date'))
            .values_list('month', flat=True)
            .distinct()
        )
        periods = {period.replace(day=1) for period in budget_periods}
        for transaction_month in transaction_months:
            month_date = (
                transaction_month.date()
                if hasattr(transaction_month, 'date')
                else transaction_month
            )
            period = month_date.replace(day=1)
            if period <= current_month:
                periods.add(period)
        return sorted(periods | {current_month})

    @staticmethod
    def _validate_category_budget(user: User, category: Category) -> None:
        if category.system_kind != '':
            raise ValidationError(
                {
                    'category': _(
                        'Нельзя задать бюджет для системной категории.',
                    ),
                },
            )
        if category.user_id != user.pk:
            raise ValidationError(
                {
                    'category': _(
                        'Категория должна принадлежать пользователю.',
                    ),
                },
            )

    def get_category_budget(
        self,
        user: User,
        category: Category,
        period: date,
        currency: str,
    ) -> Budget | None:
        return (
            self._base_queryset()
            .filter(
                user=user,
                category=category,
                period=period.replace(day=1),
                currency=currency,
            )
            .first()
        )

    def get_or_create_category_budget(
        self,
        user: User,
        category: Category,
        period: date,
        currency: str,
        defaults: dict[str, object] | None = None,
    ) -> tuple[Budget, bool]:
        self._validate_category_budget(user, category)
        return Budget.objects.get_or_create(
            user=user,
            category=category,
            period=period.replace(day=1),
            currency=currency,
            defaults=defaults or {},
        )

    def upsert_category_budget(
        self,
        user: User,
        category: Category,
        period: date,
        currency: str,
        *,
        amount_limit: Decimal,
        alert_threshold: int | None = None,
    ) -> Budget:
        self._validate_category_budget(user, category)
        defaults: dict[str, object] = {'amount_limit': amount_limit}
        if alert_threshold is not None:
            defaults['alert_threshold'] = alert_threshold
        budget, _created = Budget.objects.update_or_create(
            user=user,
            category=category,
            period=period.replace(day=1),
            currency=currency,
            defaults=defaults,
        )
        return budget

    def get_overall_budget_for_user(
        self,
        user: User,
        period: date,
        currency: str,
    ) -> Budget | None:
        return (
            self._base_queryset()
            .filter(
                user=user,
                group__isnull=True,
                category__isnull=True,
                period=period.replace(day=1),
                currency=currency,
            )
            .first()
        )

    def get_or_create_overall_budget_for_user(
        self,
        user: User,
        period: date,
        currency: str,
        defaults: dict[str, object] | None = None,
    ) -> tuple[Budget, bool]:
        return Budget.objects.get_or_create(
            user=user,
            group=None,
            category=None,
            period=period.replace(day=1),
            currency=currency,
            defaults=defaults or {},
        )

    def upsert_overall_budget_for_user(
        self,
        user: User,
        period: date,
        currency: str,
        *,
        amount_limit: Decimal,
        alert_threshold: int | None = None,
    ) -> Budget:
        defaults: dict[str, object] = {'amount_limit': amount_limit}
        if alert_threshold is not None:
            defaults['alert_threshold'] = alert_threshold
        budget, _created = Budget.objects.update_or_create(
            user=user,
            group=None,
            category=None,
            period=period.replace(day=1),
            currency=currency,
            defaults=defaults,
        )
        return budget

    def _upsert_overall_budget_if_empty(
        self,
        queryset: QuerySet[Budget],
        create_kwargs: dict[str, object],
        *,
        amount_limit: Decimal,
        alert_threshold: int | None,
    ) -> Budget | None:
        update_kwargs: dict[str, object] = {
            'amount_limit': amount_limit,
            'updated_at': timezone.now(),
        }
        if alert_threshold is not None:
            update_kwargs['alert_threshold'] = alert_threshold
        updated = queryset.filter(amount_limit=Decimal(0)).update(
            **update_kwargs,
        )
        if updated:
            return queryset.first()
        if queryset.exists():
            return None
        payload = dict(create_kwargs)
        payload['amount_limit'] = amount_limit
        if alert_threshold is not None:
            payload['alert_threshold'] = alert_threshold
        try:
            with transaction.atomic():
                return Budget.objects.create(**payload)
        except IntegrityError:
            if queryset.exists():
                return None
            raise

    def upsert_overall_budget_for_user_if_empty(
        self,
        user: User,
        period: date,
        currency: str,
        *,
        amount_limit: Decimal,
        alert_threshold: int | None = None,
    ) -> Budget | None:
        normalized = period.replace(day=1)
        return self._upsert_overall_budget_if_empty(
            Budget.objects.filter(
                user=user,
                group__isnull=True,
                category__isnull=True,
                period=normalized,
                currency=currency,
            ),
            {
                'user': user,
                'group': None,
                'category': None,
                'period': normalized,
                'currency': currency,
            },
            amount_limit=amount_limit,
            alert_threshold=alert_threshold,
        )

    def get_overall_budget_for_group(
        self,
        group: Group,
        period: date,
        currency: str,
    ) -> Budget | None:
        return (
            self._base_queryset()
            .filter(
                group=group,
                user__isnull=True,
                category__isnull=True,
                period=period.replace(day=1),
                currency=currency,
            )
            .first()
        )

    def get_or_create_overall_budget_for_group(
        self,
        group: Group,
        period: date,
        currency: str,
        defaults: dict[str, object] | None = None,
    ) -> tuple[Budget, bool]:
        return Budget.objects.get_or_create(
            group=group,
            user=None,
            category=None,
            period=period.replace(day=1),
            currency=currency,
            defaults=defaults or {},
        )

    def upsert_overall_budget_for_group(
        self,
        group: Group,
        period: date,
        currency: str,
        *,
        amount_limit: Decimal,
        alert_threshold: int | None = None,
    ) -> Budget:
        defaults: dict[str, object] = {'amount_limit': amount_limit}
        if alert_threshold is not None:
            defaults['alert_threshold'] = alert_threshold
        budget, _created = Budget.objects.update_or_create(
            group=group,
            user=None,
            category=None,
            period=period.replace(day=1),
            currency=currency,
            defaults=defaults,
        )
        return budget

    def upsert_overall_budget_for_group_if_empty(
        self,
        group: Group,
        period: date,
        currency: str,
        *,
        amount_limit: Decimal,
        alert_threshold: int | None = None,
    ) -> Budget | None:
        normalized = period.replace(day=1)
        return self._upsert_overall_budget_if_empty(
            Budget.objects.filter(
                group=group,
                user__isnull=True,
                category__isnull=True,
                period=normalized,
                currency=currency,
            ),
            {
                'user': None,
                'group': group,
                'category': None,
                'period': normalized,
                'currency': currency,
            },
            amount_limit=amount_limit,
            alert_threshold=alert_threshold,
        )

    @staticmethod
    def _zero_budgets(queryset: QuerySet[Budget]) -> int:
        budgets = list(queryset)
        for budget in budgets:
            budget.amount_limit = Decimal(0)
            budget.save(update_fields=['amount_limit', 'updated_at'])
        return len(budgets)

    def zero_category_budget(
        self,
        user: User,
        category: Category,
        period: date,
        currency: str,
    ) -> int:
        return self._zero_budgets(
            Budget.objects.filter(
                user=user,
                category=category,
                period=period.replace(day=1),
                currency=currency,
            ),
        )

    def zero_child_category_budgets(
        self,
        user: User,
        category: Category,
        period: date,
        currency: str,
    ) -> int:
        return self._zero_budgets(
            Budget.objects.filter(
                user=user,
                category__parent_category=category,
                period=period.replace(day=1),
                currency=currency,
            ),
        )

    def zero_category_budgets(
        self,
        user: User,
        category_ids: Iterable[int],
        period: date,
        currency: str,
    ) -> int:
        return self._zero_budgets(
            Budget.objects.filter(
                user=user,
                category_id__in=list(category_ids),
                period=period.replace(day=1),
                currency=currency,
            ).order_by('pk'),
        )

    def zero_overall_budget_for_user(
        self,
        user: User,
        period: date,
        currency: str,
    ) -> int:
        return self._zero_budgets(
            Budget.objects.filter(
                user=user,
                group__isnull=True,
                category__isnull=True,
                period=period.replace(day=1),
                currency=currency,
            ),
        )

    def zero_overall_budget_for_group(
        self,
        group: Group,
        period: date,
        currency: str,
    ) -> int:
        return self._zero_budgets(
            Budget.objects.filter(
                group=group,
                user__isnull=True,
                category__isnull=True,
                period=period.replace(day=1),
                currency=currency,
            ),
        )

    def delete_category_budget(
        self,
        user: User,
        category: Category,
        period: date,
        currency: str,
    ) -> int:
        deleted, _ = Budget.objects.filter(
            user=user,
            category=category,
            period=period.replace(day=1),
            currency=currency,
        ).delete()
        return deleted

    def delete_overall_budget_for_user(
        self,
        user: User,
        period: date,
        currency: str,
    ) -> int:
        deleted, _ = Budget.objects.filter(
            user=user,
            group__isnull=True,
            category__isnull=True,
            period=period.replace(day=1),
            currency=currency,
        ).delete()
        return deleted

    def delete_overall_budget_for_group(
        self,
        group: Group,
        period: date,
        currency: str,
    ) -> int:
        deleted, _ = Budget.objects.filter(
            group=group,
            user__isnull=True,
            category__isnull=True,
            period=period.replace(day=1),
            currency=currency,
        ).delete()
        return deleted

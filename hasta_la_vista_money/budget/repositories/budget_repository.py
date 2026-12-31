"""Django repository for monthly budgets."""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db.models import Q, QuerySet
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.transactions.models import Category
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
        owner_filter = Q(user__in=list(users))
        if group is not None:
            owner_filter |= Q(group=group)
        periods = Budget.objects.filter(owner_filter).values_list(
            'period',
            flat=True,
        )
        current_month = timezone.localdate().replace(day=1)
        return sorted(
            {period.replace(day=1) for period in periods} | {current_month},
        )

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

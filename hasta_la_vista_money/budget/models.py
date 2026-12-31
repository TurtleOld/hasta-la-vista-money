from datetime import date
from decimal import Decimal
from typing import Any, ClassVar

from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.currencies import (
    currency_choices,
    get_default_currency,
)
from hasta_la_vista_money.transactions.models import Category
from hasta_la_vista_money.users.models import User


def _currency_field() -> 'models.CharField[str, str]':
    """Currency of a budget limit or plan, same choices as an account."""
    return models.CharField(
        max_length=3,
        choices=currency_choices('ru'),
        default=get_default_currency,
        verbose_name=_('Валюта'),
    )


class Budget(models.Model):
    """
    Stores a monthly budget for a category or the whole budget.

    A category record holds both expense limits and income plans. An overall
    record (``category`` is ``None``) belongs either to a user or to a family
    group, never to both.
    """

    user: User | None = models.ForeignKey(  # type: ignore[assignment]
        'users.User',
        on_delete=models.CASCADE,
        related_name='budgets',
        null=True,
        blank=True,
        verbose_name=_('Пользователь'),
        help_text=_('Пользователь, для которого задан бюджет'),
        db_index=True,
    )
    group: Group | None = models.ForeignKey(  # type: ignore[assignment]
        Group,
        on_delete=models.CASCADE,
        related_name='family_budgets',
        null=True,
        blank=True,
        verbose_name=_('Группа'),
        help_text=_('Группа, для которой задан семейный общий лимит'),
        db_index=True,
    )
    category: Category | None = models.ForeignKey(  # type: ignore[assignment]
        'transactions.Category',
        on_delete=models.CASCADE,
        related_name='budgets',
        verbose_name=_('Категория'),
        help_text=_('Категория; пусто для общего лимита'),
        null=True,
        blank=True,
    )
    period: date = models.DateField(  # type: ignore[assignment]
        default=date.today,
        verbose_name=_('Период'),
        help_text=_('Первый день месяца, на который задан лимит'),
        db_index=True,
    )
    amount_limit: Decimal = models.DecimalField(  # type: ignore[assignment]
        max_digits=12,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal(0))],
        verbose_name=_('Лимит'),
        help_text=_('Максимальная сумма расходов за период'),
    )
    currency: str = _currency_field()  # type: ignore[assignment]
    alert_threshold: int = models.PositiveSmallIntegerField(  # type: ignore[assignment]
        default=constants.EIGHTY,
        validators=[
            MinValueValidator(constants.ONE),
            MaxValueValidator(constants.ONE_HUNDRED),
        ],
        verbose_name=_('Порог предупреждения'),
        help_text=_('Процент использования лимита для предупреждения'),
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        null=True,
        blank=True,
        verbose_name=_('Дата создания'),
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        null=True,
        blank=True,
        verbose_name=_('Дата обновления'),
    )

    objects = models.Manager['Budget']()

    class Meta:
        verbose_name = _('Бюджет')
        verbose_name_plural = _('Бюджеты')
        ordering: ClassVar[list[str]] = ['-period', 'category__name']
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=['user', 'period', 'currency'],
                condition=Q(category__isnull=True, group__isnull=True),
                name='unique_overall_budget_per_user_period',
            ),
            models.UniqueConstraint(
                fields=['group', 'period', 'currency'],
                condition=Q(category__isnull=True, group__isnull=False),
                name='unique_overall_budget_per_group_period',
            ),
            models.UniqueConstraint(
                fields=['user', 'category', 'period', 'currency'],
                condition=Q(category__isnull=False),
                name='unique_category_budget_per_user_period',
            ),
            models.CheckConstraint(
                condition=Q(category__isnull=True)
                | Q(user__isnull=False, group__isnull=True),
                name='budget_category_budget_has_user',
            ),
            models.CheckConstraint(
                condition=Q(category__isnull=False)
                | Q(user__isnull=False, group__isnull=True)
                | Q(user__isnull=True, group__isnull=False),
                name='budget_overall_budget_single_owner',
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=['user', 'period']),
            models.Index(fields=['user', 'category', 'period']),
            models.Index(fields=['group', 'period']),
        ]

    def clean(self) -> None:
        if self.period.day != 1:
            self.period = self.period.replace(day=1)
        category = self.category
        if category is not None:
            if category.system_kind != '':
                raise ValidationError(
                    {
                        'category': _(
                            'Нельзя задать бюджет для системной категории.',
                        ),
                    },
                )
            if self.user_id is None or category.user_id != self.user_id:
                raise ValidationError(
                    {
                        'category': _(
                            'Категория должна принадлежать пользователю.',
                        ),
                    },
                )
            if self.group_id is not None:
                raise ValidationError(
                    {
                        'group': _(
                            'Категорийный бюджет '
                            'не может быть задан на группу.',
                        ),
                    },
                )
        elif (self.user_id is None) == (self.group_id is None):
            raise ValidationError(
                {
                    'group': _(
                        'Общий бюджет задаётся либо пользователю, либо группе.',
                    ),
                },
            )

    def save(self, *args: Any, **kwargs: Any) -> None:
        self.period = self.period.replace(day=1)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        category = self.category.name if self.category else _('Общий лимит')
        owner: object = self.user
        if self.group_id is not None:
            owner = self.group
        return f'{owner} - {self.period} - {category} - {self.amount_limit}'

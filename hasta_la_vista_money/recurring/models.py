"""Models of the recurring operations domain.

A :class:`RecurringOperation` is a schedule, not a financial movement: it
never changes an account balance. Each date it reaches is materialised
separately as a :class:`PlannedOperation`, so one period can be fulfilled,
skipped or left overdue without rewriting the others.
"""

from typing import Any, ClassVar, Final

from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User


class FrequencyUnit(models.TextChoices):
    """Calendar unit the repetition interval is counted in."""

    DAYS = 'days', _('дней')
    WEEKS = 'weeks', _('недель')
    MONTHS = 'months', _('месяцев')
    YEARS = 'years', _('лет')


class RollRule(models.TextChoices):
    """What to do with a planned date that falls on a non-working day."""

    NONE = 'none', _('Без переноса')
    PRECEDING = 'preceding', _('Предыдущий рабочий день')
    FOLLOWING = 'following', _('Следующий рабочий день')


class StopRule(models.TextChoices):
    """How the schedule ends."""

    NEVER = 'never', _('Бессрочно')
    UNTIL_DATE = 'until_date', _('До указанной даты')
    AFTER_COUNT = 'after_count', _('После числа повторений')


class RecurringOperationStatus(models.TextChoices):
    """Lifecycle state of the schedule itself."""

    ACTIVE = 'active', _('Активна')
    PAUSED = 'paused', _('На паузе')
    COMPLETED = 'completed', _('Завершена')


SINGLE_PERIOD_LABELS: Final[dict[str, Any]] = {
    FrequencyUnit.DAYS: _('Каждый день'),
    FrequencyUnit.WEEKS: _('Каждую неделю'),
    FrequencyUnit.MONTHS: _('Каждый месяц'),
    FrequencyUnit.YEARS: _('Каждый год'),
}


class PlannedOperationStatus(models.TextChoices):
    """State of one planned date."""

    EXPECTED = 'expected', _('Ожидаемая')
    FULFILLED = 'fulfilled', _('Выполненная')
    SKIPPED = 'skipped', _('Пропущенная')


class RecurringOperation(models.Model):
    """Schedule of a repeating expense or income.

    The first date fixes both the phase of the schedule and the day of the
    month it is anchored to: a monthly schedule started on the 31st keeps
    asking for the 31st and lands on the last day of shorter months.
    """

    user = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='recurring_operations',
        verbose_name=_('Владелец'),
    )
    name = models.CharField(
        max_length=constants.TWO_HUNDRED_FIFTY,
        verbose_name=_('Название'),
    )
    type = models.CharField(
        max_length=10,
        choices=TransactionType.choices,
        verbose_name=_('Тип'),
    )
    amount = models.DecimalField(
        max_digits=constants.TWENTY,
        decimal_places=2,
        validators=[MinValueValidator(constants.MIN_MONEY_AMOUNT)],
        verbose_name=_('Сумма'),
        help_text=_('Для ЖКХ и связи укажите примерную сумму'),
    )
    account = models.ForeignKey(
        Account,
        on_delete=models.PROTECT,
        related_name='recurring_operations',
        verbose_name=_('Счёт'),
    )
    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name='recurring_operations',
        verbose_name=_('Категория'),
    )
    comment = models.CharField(
        max_length=constants.TWO_HUNDRED_FIFTY,
        blank=True,
        default='',
        verbose_name=_('Комментарий'),
    )
    start_date = models.DateField(
        verbose_name=_('Дата первого списания или поступления'),
    )
    interval = models.PositiveIntegerField(
        default=constants.ONE,
        validators=[MinValueValidator(constants.RECURRING_INTERVAL_MIN)],
        verbose_name=_('Шаг повторения'),
    )
    frequency_unit = models.CharField(
        max_length=10,
        choices=FrequencyUnit.choices,
        default=FrequencyUnit.MONTHS,
        verbose_name=_('Единица повторения'),
    )
    roll_rule = models.CharField(
        max_length=10,
        choices=RollRule.choices,
        default=RollRule.NONE,
        verbose_name=_('Перенос с нерабочих дней'),
    )
    stop_rule = models.CharField(
        max_length=12,
        choices=StopRule.choices,
        default=StopRule.NEVER,
        verbose_name=_('Условие остановки'),
    )
    stop_date = models.DateField(
        null=True,
        blank=True,
        verbose_name=_('Дата остановки'),
    )
    repeat_count = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_('Число повторений'),
    )
    status = models.CharField(
        max_length=10,
        choices=RecurringOperationStatus.choices,
        default=RecurringOperationStatus.ACTIVE,
        verbose_name=_('Статус'),
    )
    effective_from = models.DateField(
        null=True,
        blank=True,
        verbose_name=_('Действует с'),
        help_text=_('Дата, с которой действуют текущие условия расписания.'),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering: ClassVar[list[str]] = ['name', 'pk']
        verbose_name = _('Регулярная операция')
        verbose_name_plural = _('Регулярные операции')
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=['user', 'status']),
            models.Index(fields=['status']),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def frequency_label(self) -> str:
        """How often the operation repeats, as a short phrase."""
        if self.interval == constants.ONE:
            return str(SINGLE_PERIOD_LABELS.get(self.frequency_unit, ''))
        return str(
            _('Каждые %(interval)s %(unit)s')
            % {
                'interval': self.interval,
                'unit': self.get_frequency_unit_display(),
            },
        )

    @property
    def stop_label(self) -> str:
        """When the schedule ends, as a short phrase."""
        if self.stop_rule == StopRule.UNTIL_DATE and self.stop_date:
            return str(
                _('До %(date)s')
                % {
                    'date': self.stop_date.strftime(
                        constants.STATEMENT_DATE_FORMAT,
                    ),
                },
            )
        if self.stop_rule == StopRule.AFTER_COUNT and self.repeat_count:
            return str(
                _('%(count)s повторений') % {'count': self.repeat_count},
            )
        return str(StopRule.NEVER.label)


class PlannedOperation(models.Model):
    """One date of a recurring operation's schedule.

    ``anchor_date`` is the date the schedule names; ``due_date`` is the one
    the roll rule produces from it. They differ only when a non-working day
    was skipped, which is what the screen shows as a roll badge.
    ``is_tentative`` marks a roll made against a calendar that cannot
    certify the year it landed in.

    The account, the category and the currency are copied from the schedule
    when the date is planned: an edited rule may move to another account,
    category or currency, and the date that already arrived still has to
    show the money it actually expected.
    """

    recurring = models.ForeignKey(
        RecurringOperation,
        on_delete=models.CASCADE,
        related_name='planned_operations',
        verbose_name=_('Регулярная операция'),
    )
    anchor_date = models.DateField(verbose_name=_('Дата расписания'))
    due_date = models.DateField(verbose_name=_('Плановая дата'))
    amount = models.DecimalField(
        max_digits=constants.TWENTY,
        decimal_places=2,
        verbose_name=_('Плановая сумма'),
    )
    account = models.ForeignKey(
        Account,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='planned_operations',
        verbose_name=_('Счёт'),
    )
    category = models.ForeignKey(
        Category,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='planned_operations',
        verbose_name=_('Категория'),
    )
    currency = models.CharField(
        max_length=constants.THREE,
        verbose_name=_('Валюта'),
    )
    is_tentative = models.BooleanField(
        default=False,
        verbose_name=_('Дата примерная'),
    )
    status = models.CharField(
        max_length=10,
        choices=PlannedOperationStatus.choices,
        default=PlannedOperationStatus.EXPECTED,
        verbose_name=_('Статус'),
    )
    transaction = models.OneToOneField(
        Transaction,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='planned_operation',
        verbose_name=_('Связанная операция'),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering: ClassVar[list[str]] = ['due_date', 'pk']
        verbose_name = _('Плановая операция')
        verbose_name_plural = _('Плановые операции')
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=['recurring', 'anchor_date'],
                name='unique_planned_operation_per_anchor',
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=['recurring', 'status', 'due_date']),
            models.Index(fields=['status', 'due_date']),
        ]

    def __str__(self) -> str:
        return f'{self.recurring.name} · {self.due_date}'

    @property
    def is_rolled(self) -> bool:
        """Whether the roll rule moved this date off its schedule date."""
        return self.due_date != self.anchor_date

    @property
    def snapshot_currency(self) -> str:
        """The currency this date was planned in.

        The snapshot is what the date actually expected, so a schedule
        that moved to another account or currency since then still finds
        the money it was waiting for. Only a date stored without the
        snapshot falls back to the schedule it belongs to.
        """
        return self.currency or self.recurring.account.currency

    @property
    def snapshot_account(self) -> 'Account | None':
        """The account this date was planned on, the schedule as a fallback."""
        return self.account or self.recurring.account

    @property
    def usable_account(self) -> 'Account | None':
        """An account this date may actually be conducted on, if any.

        An archived snapshot account, and one the schedule has since left
        for another currency, are both nothing to offer: what is left is a
        live account in the currency the date was planned in, or nothing.
        """
        for account in (self.account, self.recurring.account):
            if (
                account is not None
                and not account.is_archived
                and account.currency == self.snapshot_currency
            ):
                return account
        return None


class DismissedPlannedMatch(models.Model):
    """A candidate pairing the user rejected with «Не оно».

    The rejection is stored rather than remembered in the request, so the
    proposed block keeps quiet about a pairing the user already ruled out
    instead of asking about it on every visit. Nothing else is written:
    the movement and the planned date stay exactly as they were.
    """

    planned_operation = models.ForeignKey(
        PlannedOperation,
        on_delete=models.CASCADE,
        related_name='dismissed_matches',
        verbose_name=_('Плановая операция'),
    )
    transaction = models.ForeignKey(
        Transaction,
        on_delete=models.CASCADE,
        related_name='dismissed_planned_matches',
        verbose_name=_('Операция'),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _('Отклонённое совпадение')
        verbose_name_plural = _('Отклонённые совпадения')
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=['planned_operation', 'transaction'],
                name='unique_dismissed_planned_match',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.planned_operation_id} · {self.transaction_id}'

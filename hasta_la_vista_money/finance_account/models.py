from datetime import date
from decimal import Decimal
from typing import ClassVar

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.currencies import (
    currency_choices,
    get_default_currency,
)
from hasta_la_vista_money.users.models import User


class Bank(models.Model):
    code = models.CharField(
        max_length=50,
        unique=True,
        verbose_name=_('Код банка'),
    )
    name = models.CharField(
        max_length=constants.TWO_HUNDRED_FIFTY,
        verbose_name=_('Название банка'),
    )
    is_system = models.BooleanField(
        default=False,
        verbose_name=_('Системный банк'),
    )
    user = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='personal_banks',
        verbose_name=_('Владелец'),
        help_text=_('Только для личных банков пользователя'),
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name=_('Дата создания'),
    )

    class Meta:
        verbose_name = _('Банк')
        verbose_name_plural = _('Банки')
        ordering: ClassVar[list[str]] = ['name']
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=['name', 'user'],
                name='unique_bank_name_per_user',
                condition=Q(is_system=False),
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def natural_key(self) -> tuple[str]:
        return (self.code,)


def _get_default_bank_pk() -> int:
    return Bank.objects.get_or_create(
        code='-',
        defaults={'name': '—', 'is_system': True},
    )[0].pk


class AccountQuerySet(models.QuerySet['Account']):
    """
    Custom QuerySet for Account model with common filters.
    """

    def credit(self) -> 'AccountQuerySet':
        """Return only credit accounts and credit cards."""
        return self.filter(
            type_account__in=constants.CREDIT_ACCOUNT_TYPES,
        )

    def debit(self) -> 'AccountQuerySet':
        """Return only debit accounts, debit cards, and cash."""
        return self.filter(type_account__in=constants.LIQUID_ACCOUNT_TYPES)

    def by_user(self, user: 'User') -> 'AccountQuerySet':
        """Return accounts belonging to the given user."""
        return self.filter(user=user)

    def by_user_with_related(self, user: 'User') -> 'AccountQuerySet':
        """Return accounts belonging to the given user with
        select_related('user')."""
        return self.filter(user=user).select_related('user')

    def by_currency(self, currency: str) -> 'AccountQuerySet':
        """Return accounts with the specified currency code (e.g., 'RUB')."""
        return self.filter(currency=currency)

    def by_type(self, type_account: str) -> 'AccountQuerySet':
        """Return accounts of the specified type (e.g., 'CreditCard')."""
        return self.filter(type_account=type_account)

    def available_for_operations(self) -> 'AccountQuerySet':
        return self.filter(archived_at__isnull=True)

    def available_for_regular_operations(self) -> 'AccountQuerySet':
        """Accounts selectable for income/expense/transfer/receipt flows.

        Excludes deposits, which can only be modified through the
        deposits domain service.
        """
        return self.available_for_operations().exclude(
            type_account=constants.ACCOUNT_TYPE_DEPOSIT,
        )


class AccountManager(models.Manager['Account']):
    """Keep deposit accounts behind the deposit domain service."""

    def get_queryset(self) -> AccountQuerySet:
        return AccountQuerySet(self.model, using=self._db)

    def credit(self) -> AccountQuerySet:
        return self.get_queryset().credit()

    def debit(self) -> AccountQuerySet:
        return self.get_queryset().debit()

    def by_user(self, user: User) -> AccountQuerySet:
        return self.get_queryset().by_user(user)

    def by_user_with_related(self, user: User) -> AccountQuerySet:
        return self.get_queryset().by_user_with_related(user)

    def by_currency(self, currency: str) -> AccountQuerySet:
        return self.get_queryset().by_currency(currency)

    def by_type(self, type_account: str) -> AccountQuerySet:
        return self.get_queryset().by_type(type_account)

    def available_for_operations(self) -> AccountQuerySet:
        return self.get_queryset().available_for_operations()

    def available_for_regular_operations(self) -> AccountQuerySet:
        return self.get_queryset().available_for_regular_operations()

    def create(self, **kwargs: object) -> 'Account':
        if kwargs.get('type_account') == constants.ACCOUNT_TYPE_DEPOSIT:
            raise ValidationError(
                _('Счёт вклада можно создать только через сервис вкладов.'),
            )
        return super().create(**kwargs)

    def create_deposit(self, **kwargs: object) -> 'Account':
        kwargs['type_account'] = constants.ACCOUNT_TYPE_DEPOSIT
        return super().create(**kwargs)


class TimeStampedModel(models.Model):
    """
    Abstract base class with created_at and updated_at timestamps.
    """

    created_at = models.DateTimeField(
        auto_now_add=True,
        null=True,
        blank=True,
        verbose_name=_('Дата и время создания'),
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        null=True,
        blank=True,
        verbose_name=_('Дата и время обновления'),
    )

    class Meta:
        abstract = True


class Account(TimeStampedModel):
    """
    Represents a user's financial account, which can be a credit/debit
    account, card, or cash.
    Stores balance, currency, type, and credit-related fields.
    Provides methods for money transfer and credit card debt calculations.
    """

    TYPE_ACCOUNT_LIST: ClassVar[list[tuple[str, str | Promise]]] = list(
        constants.ACCOUNT_TYPE_CHOICES,
    )

    user = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='finance_account_users',
    )
    name_account = models.CharField(
        max_length=constants.TWO_HUNDRED_FIFTY,
        default=_('Основной счёт'),
    )
    type_account = models.CharField(
        max_length=20,
        choices=TYPE_ACCOUNT_LIST,
        default=TYPE_ACCOUNT_LIST[1][0],
        verbose_name=_('Тип счёта'),
    )
    bank = models.ForeignKey(
        'Bank',
        on_delete=models.PROTECT,
        verbose_name=_('Банк'),
        help_text=_('Банк, выпустивший карту или обслуживающий счёт'),
        default=_get_default_bank_pk,
    )
    account_number = models.CharField(
        max_length=constants.TWENTY,
        null=True,
        blank=True,
        unique=True,
        validators=[
            RegexValidator(
                rf'^\d{{{constants.TWENTY}}}$',
                _('Номер счёта должен состоять из 20 цифр'),
            ),
        ],
        error_messages={'unique': _('Номер счёта уже используется')},
        verbose_name=_('Номер счёта'),
        help_text=_('20 цифр, как в выписке банка'),
    )
    balance = models.DecimalField(
        max_digits=constants.TWENTY,
        decimal_places=2,
        default=0,
    )
    currency = models.CharField(
        max_length=3,
        choices=currency_choices('ru'),
        default=get_default_currency,
        verbose_name=_('Валюта'),
        help_text=_('Валюта счёта (например, {})').format(
            ', '.join([choice[1] for choice in currency_choices('ru')]),
        ),
    )
    low_balance_threshold = models.DecimalField(
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal('0.00'))],
        verbose_name=_('Порог уведомления о низком остатке'),
        help_text=_(
            'Если остаток опустится ниже, придёт уведомление. '
            'Оставьте пустым, чтобы не отслеживать.',
        ),
    )
    limit_credit = models.DecimalField(
        max_digits=constants.TWENTY,
        decimal_places=2,
        default=0,
        verbose_name=_('Кредитный лимит'),
        null=True,
        blank=True,
        help_text=_('Только для кредитных карт и кредитных счетов'),
    )
    payment_due_date = models.DateField(
        verbose_name=_('Дата платежа'),
        null=True,
        blank=True,
        help_text=_('Только для кредитных карт и кредитных счетов'),
    )
    grace_period_days = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name=_('Длительность льготного периода (дней)'),
        help_text=_(
            'Для кредитных карт: сколько дней длится беспроцентный период '
            '(например, 120)',
        ),
    )
    archived_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name=_('Дата архивации'),
    )
    last_reconciled_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Дата последней сверки'),
    )

    objects = AccountManager()

    class Meta(TimeStampedModel.Meta):
        db_table = 'account'
        verbose_name = _('Счёт')
        verbose_name_plural = _('Счета')
        ordering: ClassVar[list[str]] = ['name_account']
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=['name_account']),
            models.Index(fields=['user']),
            models.Index(fields=['type_account']),
            models.Index(fields=['currency']),
        ]

    def __str__(self) -> str:
        """
        Returns the string representation of the account (its name).
        """
        return f'{self.name_account}'

    def get_absolute_url(self) -> str:
        """
        Returns the absolute URL to edit this account in the admin or UI.
        """
        return reverse('finance_account:change', args=[self.pk])

    @property
    def is_deposit(self) -> bool:
        return self.type_account == constants.ACCOUNT_TYPE_DEPOSIT

    @property
    def is_archived(self) -> bool:
        return self.archived_at is not None

    def has_movements(self) -> bool:
        """Whether anything is already posted to or from this account."""
        return any(
            getattr(self, relation).exists()
            for relation in (
                'transactions',
                'from_account',
                'to_account',
                'receipt_accounts',
                'loan_accounts',
                'payment_make_loan_accounts',
                'bankstatementupload_set',
                'receipt_processing_logs',
            )
        )


class StatementPeriodCoverage(models.Model):
    """Confirmed statement period for an account.

    Coverage is an independent confirmation: it never resolves statement
    rows and never proves a balance check.
    """

    # ADR-0018 coverage actuality and revision reason are part of the
    # coverage measurement only: they never resolve rows or prove balance.
    class RevisionReason(models.TextChoices):
        PERIOD_REVISED = (
            'period_revised',
            _('Период пересмотрен повторным разбором'),
        )
        MANUAL_REVOKED = ('manual_revoked', _('Ручное подтверждение отозвано'))

    class Source(models.TextChoices):
        BANK_STATEMENT = 'bank_statement', _('Период банковской выписки')
        MANUAL_CONFIRMATION = (
            'manual_confirmation',
            _('Ручное подтверждение'),
        )

    account = models.ForeignKey(
        Account,
        on_delete=models.CASCADE,
        related_name='statement_period_coverages',
    )
    upload = models.ForeignKey(
        'users.BankStatementUpload',
        on_delete=models.SET_NULL,
        related_name='period_coverages',
        blank=True,
        null=True,
    )
    period_start = models.DateField(verbose_name=_('Начало периода'))
    period_end = models.DateField(verbose_name=_('Конец периода'))
    source = models.CharField(max_length=32, choices=Source.choices)
    is_actual = models.BooleanField(default=True)
    revision_reason = models.CharField(
        max_length=40,
        choices=RevisionReason.choices,
        blank=True,
        default='',
    )
    author = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name='statement_period_coverages',
        blank=True,
        null=True,
    )
    revoked_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        related_name='revoked_statement_period_coverages',
        blank=True,
        null=True,
    )
    revoked_at = models.DateTimeField(blank=True, null=True)
    revocation_note = models.CharField(
        max_length=constants.TWO_HUNDRED_FIFTY,
        blank=True,
        default='',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['period_start', 'pk']
        verbose_name = _('Покрытие периода выписки')
        verbose_name_plural = _('Покрытия периодов выписок')
        constraints = [
            models.CheckConstraint(
                condition=models.Q(period_end__gte=models.F('period_start')),
                name='stmt_coverage_period_order',
            ),
            models.UniqueConstraint(
                fields=['account', 'period_start', 'period_end'],
                condition=models.Q(
                    source='manual_confirmation',
                    is_actual=True,
                ),
                name='uniq_manual_stmt_coverage',
            ),
            models.UniqueConstraint(
                fields=['account', 'upload', 'period_start', 'period_end'],
                condition=models.Q(source='bank_statement'),
                name='uniq_stmt_coverage_upload',
            ),
        ]
        indexes = [
            models.Index(
                fields=['account', 'period_start', 'period_end'],
                name='fa_stmt_coverage_period_idx',
            ),
        ]

    def __str__(self) -> str:
        """Return the covered period of the account."""
        return f'{self.account_id}: {self.period_start}..{self.period_end}'


class TransferMoneyLogQuerySet(models.QuerySet['TransferMoneyLog']):
    """
    Custom QuerySet for TransferMoneyLog model with common filters.
    """

    def by_user(self, user: 'User') -> 'TransferMoneyLogQuerySet':
        """Return transfer logs for the given user."""
        return self.filter(user=user)

    def by_date_range(
        self,
        start: date,
        end: date,
    ) -> 'TransferMoneyLogQuerySet':
        """Return transfer logs within the specified date range (inclusive)."""
        return self.filter(
            exchange_date__date__gte=start,
            exchange_date__date__lte=end,
        )


class TransferMoneyLogManager(models.Manager['TransferMoneyLog']):
    """
    Custom manager for TransferMoneyLog model, exposing common
    filters via QuerySet.
    """

    def get_queryset(self) -> TransferMoneyLogQuerySet:
        return TransferMoneyLogQuerySet(self.model, using=self._db)

    def by_user(self, user: 'User') -> TransferMoneyLogQuerySet:
        return self.get_queryset().by_user(user)

    def by_date_range(
        self,
        start: 'date',
        end: 'date',
    ) -> TransferMoneyLogQuerySet:
        return self.get_queryset().by_date_range(start, end)


class TransferMoneyLog(TimeStampedModel):
    """
    Stores logs of money transfers between accounts, including user,
    source, destination, amount, and notes.
    Used for auditing and tracking account movements.
    """

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='transfer_money',
    )
    from_account = models.ForeignKey(
        Account,
        related_name='from_account',
        on_delete=models.SET_NULL,
        null=True,
    )
    to_account = models.ForeignKey(
        Account,
        related_name='to_account',
        on_delete=models.SET_NULL,
        null=True,
    )
    amount = models.DecimalField(
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
    )
    exchange_date = models.DateTimeField()
    notes = models.TextField(
        blank=True,
        verbose_name=_('Примечания'),
        help_text=_('Дополнительная информация о переводе'),
    )
    deposit_principal_event = models.OneToOneField(
        'deposits.DepositPrincipalEvent',
        on_delete=models.PROTECT,
        related_name='transfer_log',
        null=True,
        blank=True,
        verbose_name=_('Событие тела вклада'),
    )
    # Safe technical provenance of a statement-origin bank copy. It stays
    # after cleanup and is never a guess from a weak reference or amount.
    source_fingerprint = models.CharField(
        max_length=64,
        blank=True,
        default='',
    )
    source_fingerprint_key_version = models.CharField(
        max_length=32,
        blank=True,
        default='',
    )
    source_fingerprint_format_version = models.PositiveIntegerField(
        default=0,
    )
    source_format_version = models.PositiveIntegerField(default=0)
    source_file_hash = models.CharField(
        max_length=64,
        blank=True,
        null=True,
    )
    source_row_position = models.PositiveIntegerField(
        blank=True,
        null=True,
    )

    objects = TransferMoneyLogManager.from_queryset(TransferMoneyLogQuerySet)()

    class Meta(TimeStampedModel.Meta):
        verbose_name = _('Лог перевода денег')
        verbose_name_plural = _('Логи переводов денег')
        ordering: ClassVar[list[str]] = ['-exchange_date']
        indexes: ClassVar[list[models.Index]] = [
            models.Index(fields=['user']),
            models.Index(fields=['from_account']),
            models.Index(fields=['to_account']),
            models.Index(fields=['exchange_date']),
        ]

    def __str__(self) -> str:
        """
        Returns a human-readable string describing the transfer log entry.
        """
        return str(
            _(
                '{date}. Перевод суммы {amount} со счёта '
                '"{from_account}" на счёт "{to_account}". ',
            ).format(
                date=self.exchange_date.strftime('%d-%m-%Y %H:%M'),
                amount=self.amount,
                from_account=self.from_account,
                to_account=self.to_account,
            ),
        )

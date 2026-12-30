"""Django models for user management.

This module contains models for users and user-related features,
including dashboard widgets and admin configurations.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from django.contrib import admin
from django.contrib.auth.models import AbstractUser, Group
from django.contrib.postgres.indexes import GinIndex, OpClass
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db.models import (
    CASCADE,
    SET_NULL,
    BooleanField,
    CharField,
    CheckConstraint,
    DateField,
    DateTimeField,
    DecimalField,
    FileField,
    ForeignKey,
    GenericIPAddressField,
    Index,
    IntegerField,
    JSONField,
    Model,
    OneToOneField,
    PositiveBigIntegerField,
    PositiveIntegerField,
    PositiveSmallIntegerField,
    Q,
    TextChoices,
    TextField,
    UniqueConstraint,
    UUIDField,
)
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money.constants import (
    DEFAULT_TIMEZONE_NAME,
    STATEMENT_RETENTION_DAYS,
    STATEMENT_RETENTION_DAYS_MAX,
    STATEMENT_RETENTION_DAYS_MIN,
    USER_SESSION_MAX_UA_LENGTH,
)
from hasta_la_vista_money.core.upload_paths import bank_statement_upload_to


def bank_statement_expires_at(days: int | None = None) -> datetime:
    """Return a reconciliation deadline ``days`` ahead of now.

    Args:
        days: Retention length fixed for one upload. ``None`` keeps the
            project default.

    Returns:
        The deadline fixed for the upload.
    """
    retention = STATEMENT_RETENTION_DAYS if days is None else days
    return timezone.now() + timedelta(days=retention)


class User(AbstractUser):
    """Extended user model with theme support.

    Extends Django's AbstractUser to add theme preference
    for the user interface.

    Attributes:
        theme: User's preferred theme (default: 'auto').
        statement_retention_days: How long bank statement data is kept
            after a new upload (default: 30 days).
    """

    theme: CharField[Any, Any] = CharField(max_length=10, default='auto')
    timezone_name: CharField[Any, Any] = CharField(
        max_length=64,
        default=DEFAULT_TIMEZONE_NAME,
    )
    statement_retention_days: int = PositiveSmallIntegerField(  # type: ignore[assignment]
        default=STATEMENT_RETENTION_DAYS,
        validators=[
            MinValueValidator(STATEMENT_RETENTION_DAYS_MIN),
            MaxValueValidator(STATEMENT_RETENTION_DAYS_MAX),
        ],
        verbose_name=_('Срок хранения банковских данных, дни'),
    )
    sessions_valid_after = DateTimeField(null=True, blank=True)
    tokens_valid_after = DateTimeField(null=True, blank=True)
    first_login_at = DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        """Return string representation of the user.

        Returns:
            str: The username.
        """
        return str(self.username)


class DashboardWidget(Model):
    """Model for storing user dashboard widget settings.

    Stores configuration for dashboard widgets including position,
    size, visibility, and custom configuration data.

    Attributes:
        user: Foreign key to the User who owns this widget.
        widget_type: Type identifier of the widget.
        position: Position order of the widget on the dashboard.
        width: Width of the widget in grid units.
        height: Height of the widget in pixels.
        config: JSON field for widget-specific configuration.
        is_visible: Whether the widget is currently visible.
        created_at: Timestamp when the widget was created.
        updated_at: Timestamp when the widget was last updated.
    """

    user = ForeignKey(User, on_delete=CASCADE, related_name='dashboard_widgets')
    widget_type = CharField(max_length=50)
    position = PositiveIntegerField(default=0)
    width = PositiveIntegerField(default=6)
    height = PositiveIntegerField(default=300)
    config = JSONField(default=dict)
    is_visible = BooleanField(default=True)
    created_at = DateTimeField(auto_now_add=True)
    updated_at = DateTimeField(auto_now=True)

    class Meta:
        ordering = ['position', 'created_at']
        verbose_name = _('Виджет дашборда')
        verbose_name_plural = _('Виджеты дашборда')

    def __str__(self) -> str:
        """Return string representation of the widget.

        Returns:
            str: Formatted string with username and widget type.
        """
        return f'{self.user.username} - {self.widget_type}'


class DashboardWidgetState(Model):
    """Per-user flag marking the default widget set as applied."""

    user = OneToOneField(
        User,
        on_delete=CASCADE,
        related_name='dashboard_widget_state',
    )
    initialized = BooleanField(default=False)


class BankStatementUpload(Model):
    """Model for tracking bank statement upload and processing status.

    Attributes:
        user: Foreign key to the User who uploaded the statement.
        account: Foreign key to the Account associated with the statement.
        pdf_file: Path to the uploaded PDF file.
        status: Current processing status (pending, processing, completed,
            failed).
        progress: Progress percentage (0-100).
        total_transactions: Total number of transactions found.
        processed_transactions: Number of transactions processed so far.
        income_count: Number of income transactions created.
        expense_count: Number of expense transactions created.
        error_message: Error message if processing failed.
        celery_task_id: Celery task ID for tracking.
        created_at: Timestamp when the upload was created.
        updated_at: Timestamp when the upload was last updated.
    """

    class Status(TextChoices):
        PENDING = 'pending', _('В очереди')
        PROCESSING = 'processing', _('Обрабатывается')
        AWAITING_CONFIRMATION = (
            'awaiting_confirmation',
            _('Ожидает подтверждения'),
        )
        COMPLETED = 'completed', _('Завершено')
        COMPLETED_WITH_UNRESOLVED = (
            'completed_with_unresolved',
            _('Завершено с нерешёнными строками'),
        )
        FAILED = 'failed', _('Ошибка')

    class BalanceResult(TextChoices):
        NOT_CHECKED = 'not_checked', _('Не проверено')
        MATCHED = 'matched', _('Совпадает')
        DISCREPANCY = 'discrepancy', _('Расхождение')

    class BalanceType(TextChoices):
        UNKNOWN = 'unknown', _('Тип остатка не подтверждён')
        EXACT_MOMENT = 'exact_moment', _('Остаток на точный момент')
        CLOSING_DAY = 'closing_day', _('Исходящий остаток на конец дня')

    class BalanceParse(TextChoices):
        UNKNOWN = 'unknown', _('Результат разбора остатка неизвестен')
        EXTRACTED = 'extracted', _('Остаток извлечён')
        ABSENT = 'absent', _('Остатка нет в выписке')
        UNRECOGNISED = 'unrecognised', _('Формат остатка не распознан')

    class BalanceReason(TextChoices):
        MISSING_BALANCE = 'missing_balance', _('Остаток не указан')
        MISSING_MOMENT = 'missing_moment', _('Момент остатка не указан')
        MISSING_SEMANTICS = (
            'missing_semantics',
            _('Банковская семантика остатка не подтверждена'),
        )
        MISSING_CURRENCY = 'missing_currency', _('Валюта не указана')
        CURRENCY_MISMATCH = (
            'currency_mismatch',
            _('Валюта выписки не совпадает с валютой счёта'),
        )
        MONEY_OR_DATE_CHANGED = (
            'money_or_date_changed',
            _('Изменились сумма или дата движения'),
        )
        CURRENCY_CHANGED = 'currency_changed', _('Изменилась валюта счёта')
        BANK_DATA_CLEANED = (
            'bank_data_cleaned',
            _('Банковские данные очищены'),
        )
        ACCOUNTING_REOPENED = (
            'accounting_reopened',
            _('Учёт переоткрыт'),
        )
        UNRESOLVED_ROWS = (
            'unresolved_rows',
            _('Есть нерешённые строки выписки'),
        )

    class ExplanationCode(TextChoices):
        BANK_POSTING_DATE_DIFFERENCE = (
            'BANK_POSTING_DATE_DIFFERENCE',
            _('Подтверждённое различие дат отражения'),
        )
        CONSCIOUS_INCOMPLETE_ACCOUNTING = (
            'CONSCIOUS_INCOMPLETE_ACCOUNTING',
            _('Осознанно неполный учёт'),
        )

    class ProcessingMode(TextChoices):
        IMPORT = 'import', _('Импорт')
        RECONCILIATION = 'reconciliation', _('Сверка')

    class LegacyReviewState(TextChoices):
        NOT_REQUIRED = 'not_required', _('Проверка не требуется')
        REQUIRES_REVIEW = 'requires_review', _('Требует проверки')

    class LegacyReviewReason(TextChoices):
        NO_ROW_EVIDENCE = (
            'no_row_evidence',
            _('Нет построчных доказательств обработки'),
        )
        LEGACY_SKIPPED_ROWS = (
            'legacy_skipped_rows',
            _('Легаси-пропуски без подтверждённой причины'),
        )

    user = ForeignKey(
        User,
        on_delete=CASCADE,
        related_name='bank_statement_uploads',
    )
    account = ForeignKey('finance_account.Account', on_delete=CASCADE)
    pdf_file = FileField(upload_to=bank_statement_upload_to)
    file_hash = CharField(max_length=64, blank=True, default='')
    status = CharField(
        max_length=25,
        choices=Status.choices,
        default=Status.PENDING,
    )
    processing_mode = CharField(
        max_length=20,
        choices=ProcessingMode.choices,
        default=ProcessingMode.IMPORT,
    )
    statement_bank = CharField(max_length=20, blank=True, default='')
    statement_period_from = DateField(blank=True, null=True)
    statement_period_to = DateField(blank=True, null=True)
    progress = IntegerField(default=0)
    total_transactions = IntegerField(default=0)
    processed_transactions = IntegerField(default=0)
    income_count = IntegerField(default=0)
    expense_count = IntegerField(default=0)
    skipped_count = IntegerField(default=0)
    imported_count = IntegerField(default=0)
    linked_count = IntegerField(default=0)
    awaiting_decision_count = IntegerField(default=0)
    needs_transfer_count = IntegerField(default=0)
    expired_count = IntegerField(default=0)
    failed_count = IntegerField(default=0)
    statement_closing_balance = DecimalField(
        max_digits=20,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name=_('Остаток по выписке'),
    )
    account_balance_after = DecimalField(
        max_digits=20,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name=_('Остаток в приложении после импорта'),
    )
    balance_discrepancy = DecimalField(
        max_digits=20,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name=_('Расхождение баланса'),
    )
    balance_type = CharField(
        max_length=20,
        choices=BalanceType.choices,
        default=BalanceType.UNKNOWN,
    )
    balance_moment = DateTimeField(
        blank=True,
        null=True,
        verbose_name=_('Момент остатка по выписке'),
    )
    balance_bank_date = DateField(
        blank=True,
        null=True,
        verbose_name=_('Дата остатка по выписке'),
    )
    balance_currency = CharField(max_length=3, blank=True, default='')
    closing_balance_parse = CharField(
        max_length=20,
        choices=BalanceParse.choices,
        default=BalanceParse.UNKNOWN,
    )
    balance_result = CharField(
        max_length=20,
        choices=BalanceResult.choices,
        default=BalanceResult.NOT_CHECKED,
    )
    balance_checked_at = DateTimeField(blank=True, null=True)
    balance_is_actual = BooleanField(default=False)
    balance_reason = CharField(
        max_length=40,
        choices=BalanceReason.choices,
        blank=True,
        default='',
    )
    balance_explanation_code = CharField(
        max_length=40,
        choices=ExplanationCode.choices,
        blank=True,
        default='',
    )
    balance_explained_at = DateTimeField(blank=True, null=True)
    balance_explained_by = ForeignKey(
        User,
        on_delete=SET_NULL,
        related_name='statement_balance_explanations',
        blank=True,
        null=True,
    )
    error_message = TextField(blank=True, default='')
    celery_task_id = CharField(max_length=255, blank=True, default='')
    legacy_review_state = CharField(
        max_length=20,
        choices=LegacyReviewState.choices,
        default=LegacyReviewState.NOT_REQUIRED,
    )
    legacy_review_reason = CharField(
        max_length=40,
        choices=LegacyReviewReason.choices,
        blank=True,
        default='',
    )
    expires_at = DateTimeField(default=bank_statement_expires_at)
    retention_cleaned_at = DateTimeField(blank=True, null=True)
    # Paths whose bank data is already cleaned. Deletion is retried after
    # a storage failure without restoring the statement.
    retention_pending_pdf_paths = JSONField(default=list, blank=True)
    created_at = DateTimeField(auto_now_add=True)
    updated_at = DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = _('Загрузка банковской выписки')
        verbose_name_plural = _('Загрузки банковских выписок')
        constraints = [
            UniqueConstraint(
                fields=['account', 'file_hash'],
                condition=~Q(file_hash=''),
                name='uniq_statement_account_file_hash',
            ),
        ]

    def __str__(self) -> str:
        """Return string representation of the upload.

        Returns:
            str: Formatted string with username and status.
        """
        return f'{self.user.username} - {self.status} - {self.created_at}'


class BankStatementRow(Model):
    """Parsed statement row awaiting a reconciliation decision."""

    class Decision(TextChoices):
        PENDING = 'pending', _('Ожидает решения')
        LINKED = 'linked', _('Уже учтена')
        NEW = 'new', _('Новая операция')
        NEEDS_TRANSFER = 'needs_transfer', _('Нужен перевод')
        TRANSFERRED = 'transferred', _('Уже учтена')
        NOT_A_PAYMENT = 'not_a_payment', _('Не погашение')
        EXPIRED = 'expired', _('Срок решения истёк')
        AWAITING_MARKUP = 'awaiting_markup', _('Ждёт разметки')
        MUTUAL_CANCEL = 'mutual_cancel', _('Взаимная отмена')
        SKIPPED = 'skipped', _('Пропущена')
        DUPLICATE = 'duplicate', _('Точный дубль')
        ALREADY_RECORDED = 'already_recorded', _('Уже учтена')

    class TransactionType(TextChoices):
        INCOME = 'income', _('Доход')
        EXPENSE = 'expense', _('Расход')

    class ExclusionCode(TextChoices):
        NON_FINANCIAL_BANK_RECORD = (
            'NON_FINANCIAL_BANK_RECORD',
            _('Нефинансовая запись банка'),
        )
        CONSCIOUS_ACCOUNTING_OMISSION = (
            'CONSCIOUS_ACCOUNTING_OMISSION',
            _('Осознанно не включаю операцию в учёт'),
        )

    upload = ForeignKey(
        BankStatementUpload,
        on_delete=CASCADE,
        related_name='statement_rows',
    )
    transaction_type = CharField(
        max_length=10,
        choices=TransactionType.choices,
        blank=True,
        null=True,
    )
    transaction_date = DateTimeField(blank=True, null=True)
    amount = DecimalField(
        max_digits=20,
        decimal_places=2,
        blank=True,
        null=True,
    )
    description = CharField(max_length=250, blank=True, default='')
    candidate_description = CharField(max_length=250, blank=True, default='')
    suggested_category = CharField(max_length=250, blank=True, default='')
    source_ref = CharField(max_length=64, blank=True, null=True)
    source_ref_strength = CharField(max_length=10, blank=True, default='weak')
    source_fingerprint = CharField(max_length=64, blank=True, default='')
    source_fingerprint_key_version = CharField(
        max_length=32,
        blank=True,
        default='',
    )
    source_fingerprint_format_version = PositiveIntegerField(default=0)
    source_format_version = PositiveIntegerField(default=0)
    source_row_position = PositiveIntegerField(blank=True, null=True)
    canonical_row = ForeignKey(
        'self',
        on_delete=SET_NULL,
        related_name='repeat_observations',
        blank=True,
        null=True,
    )
    match_calendar_date = BooleanField(default=False)
    # RosDorBankRowKind of a row awaiting markup.
    kind = CharField(max_length=10, blank=True, default='')
    # The row was decided on the markup page, so it returns there when its
    # movement is deleted.
    markup_origin = BooleanField(default=False)
    merchant_key = CharField(max_length=250, blank=True, default='')
    counterparty_account = CharField(max_length=20, blank=True, default='')
    candidate = ForeignKey(
        'transactions.Transaction',
        on_delete=SET_NULL,
        related_name='statement_candidates',
        blank=True,
        null=True,
    )
    transaction = ForeignKey(
        'transactions.Transaction',
        on_delete=SET_NULL,
        related_name='statement_rows',
        blank=True,
        null=True,
    )
    transfer = ForeignKey(
        'finance_account.TransferMoneyLog',
        on_delete=SET_NULL,
        related_name='statement_rows',
        blank=True,
        null=True,
    )
    receipt = ForeignKey(
        'receipts.Receipt',
        on_delete=SET_NULL,
        related_name='statement_rows',
        blank=True,
        null=True,
    )
    decision = CharField(
        max_length=20,
        choices=Decision.choices,
        default=Decision.PENDING,
    )
    exclusion_code = CharField(
        max_length=40,
        choices=ExclusionCode.choices,
        blank=True,
        default='',
    )
    created_at = DateTimeField(auto_now_add=True)
    decided_at = DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ['transaction_date', 'pk']
        constraints = [
            UniqueConstraint(
                fields=['upload', 'source_row_position'],
                name='unique_statement_upload_row',
            ),
            UniqueConstraint(
                fields=['transfer', 'transaction_type'],
                condition=Q(transfer__isnull=False),
                name='unique_statement_row_transfer',
            ),
            UniqueConstraint(
                fields=['transaction'],
                condition=Q(transaction__isnull=False),
                name='unique_statement_row_transaction',
            ),
            UniqueConstraint(
                fields=['receipt'],
                condition=Q(receipt__isnull=False),
                name='unique_statement_row_receipt',
            ),
        ]
        indexes = [
            Index(
                fields=['upload', 'decision'],
                name='users_statement_decision_idx',
            ),
            Index(
                fields=['upload', 'decision', 'exclusion_code'],
                name='users_statement_exclusion_idx',
            ),
            Index(
                fields=['source_fingerprint'],
                name='stmt_row_fp_idx',
            ),
        ]


class BankStatementCandidate(Model):
    """Financial movement matching a statement row."""

    row = ForeignKey(
        BankStatementRow,
        on_delete=CASCADE,
        related_name='candidates',
    )
    transaction = ForeignKey(
        'transactions.Transaction',
        on_delete=SET_NULL,
        related_name='statement_candidate_links',
        blank=True,
        null=True,
    )
    transfer = ForeignKey(
        'finance_account.TransferMoneyLog',
        on_delete=SET_NULL,
        related_name='statement_candidate_links',
        blank=True,
        null=True,
    )
    description = CharField(max_length=250)
    rank = PositiveIntegerField(default=0)

    class Meta:
        ordering = ['rank', 'pk']
        constraints = [
            UniqueConstraint(
                fields=['row', 'transaction'],
                name='unique_statement_row_candidate',
            ),
            UniqueConstraint(
                fields=['row', 'transfer'],
                condition=Q(transfer__isnull=False),
                name='unique_statement_row_transfer_candidate',
            ),
        ]


class MerchantCategory(Model):
    """Category the user last chose for a statement merchant key."""

    class Mode(TextChoices):
        REMEMBER = 'remember', _('Запоминать')
        ALWAYS_ASK = 'always_ask', _('Всегда спрашивать')

    user = ForeignKey(
        User,
        on_delete=CASCADE,
        related_name='merchant_categories',
    )
    merchant_key = CharField(max_length=250)
    transaction_type = CharField(
        max_length=10,
        choices=BankStatementRow.TransactionType.choices,
    )
    category = ForeignKey(
        'transactions.Category',
        on_delete=CASCADE,
        related_name='merchant_categories',
        blank=True,
        null=True,
    )
    mode = CharField(
        max_length=10,
        choices=Mode.choices,
        default=Mode.REMEMBER,
    )
    updated_at = DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=['user', 'merchant_key', 'transaction_type'],
                name='unique_merchant_category',
            ),
            CheckConstraint(
                condition=(
                    Q(mode='remember', category__isnull=False)
                    | Q(mode='always_ask', category__isnull=True)
                ),
                name='merchant_category_mode_matches_category',
            ),
        ]
        indexes = [
            GinIndex(
                OpClass(Lower('merchant_key'), name='gin_trgm_ops'),
                name='merchant_category_key_trgm',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.merchant_key} -> {self.category_id}'


class BankStatementDecisionAudit(Model):
    """Immutable audit entry for a statement reconciliation decision."""

    row = ForeignKey(
        BankStatementRow,
        on_delete=CASCADE,
        related_name='decision_audits',
    )
    actor = ForeignKey(
        User,
        on_delete=SET_NULL,
        related_name='statement_decision_audits',
        blank=True,
        null=True,
    )
    decision = CharField(
        max_length=20,
        choices=BankStatementRow.Decision.choices,
    )
    previous_decision = CharField(
        max_length=20,
        choices=BankStatementRow.Decision.choices,
        blank=True,
        default='',
    )
    exclusion_code = CharField(
        max_length=40,
        choices=BankStatementRow.ExclusionCode.choices,
        blank=True,
        default='',
    )
    previous_transaction = ForeignKey(
        'transactions.Transaction',
        on_delete=SET_NULL,
        related_name='previous_statement_decision_audits',
        blank=True,
        null=True,
    )
    previous_transfer = ForeignKey(
        'finance_account.TransferMoneyLog',
        on_delete=SET_NULL,
        related_name='previous_statement_decision_audits',
        blank=True,
        null=True,
    )
    transaction = ForeignKey(
        'transactions.Transaction',
        on_delete=SET_NULL,
        related_name='statement_decision_audits',
        blank=True,
        null=True,
    )
    transfer = ForeignKey(
        'finance_account.TransferMoneyLog',
        on_delete=SET_NULL,
        related_name='statement_decision_audits',
        blank=True,
        null=True,
    )
    # Keep the internal movement identifier when deletion clears its FK.
    previous_transaction_pk = PositiveBigIntegerField(blank=True, null=True)
    previous_transfer_pk = PositiveBigIntegerField(blank=True, null=True)
    # The delete operation that released this row: it proves which audit
    # deletion snapshot holds this row's bank copy, so a reused primary
    # key never reaches an unrelated snapshot.
    release_operation_id = UUIDField(blank=True, null=True)
    created_at = DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'pk']


class FamilyGroupMembership(Model):
    """User role inside a shared family finance group."""

    class Role(TextChoices):
        OWNER = 'owner', _('Владелец')
        VIEWER = 'viewer', _('Просмотр')

    group = ForeignKey(
        Group,
        on_delete=CASCADE,
        related_name='family_memberships',
    )
    user = ForeignKey(
        User,
        on_delete=CASCADE,
        related_name='family_memberships',
    )
    role = CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.VIEWER,
    )
    created_at = DateTimeField(auto_now_add=True)
    updated_at = DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            UniqueConstraint(
                fields=['group', 'user'],
                name='unique_family_group_membership',
            ),
        ]
        verbose_name = _('Участник семейной группы')
        verbose_name_plural = _('Участники семейных групп')

    def __str__(self) -> str:
        return f'{self.group.name}: {self.user.username} ({self.role})'


class FamilyInvite(Model):
    """Share link for joining a family finance group."""

    group = ForeignKey(
        Group,
        on_delete=CASCADE,
        related_name='family_invites',
    )
    created_by = ForeignKey(
        User,
        on_delete=CASCADE,
        related_name='created_family_invites',
    )
    token = CharField(max_length=64, unique=True)
    role = CharField(
        max_length=20,
        choices=FamilyGroupMembership.Role.choices,
        default=FamilyGroupMembership.Role.VIEWER,
    )
    is_active = BooleanField(default=True)
    expires_at = DateTimeField(null=True, blank=True)
    created_at = DateTimeField(auto_now_add=True)
    updated_at = DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = _('Семейное приглашение')
        verbose_name_plural = _('Семейные приглашения')

    def __str__(self) -> str:
        return f'{self.group.name}: {self.role}'


class UserSession(Model):
    """Active and recently revoked user authentication session."""

    class Channel(TextChoices):
        WEB = 'web', _('Веб')
        API = 'api', _('API')

    class RevokedReason(TextChoices):
        LOGOUT = 'logout', _('Выход из аккаунта')
        REVOKED_BY_USER = 'revoked_by_user', _('Завершена пользователем')
        REVOKED_ALL = 'revoked_all', _('Завершены все остальные')
        PASSWORD_CHANGED = 'password_changed', _('Изменён пароль')
        PASSWORD_RESET = 'password_reset', _('Сброс пароля')
        EXPIRED = 'expired', _('Истёк срок действия')

    sid = UUIDField(default=uuid4, unique=True, editable=False)
    user = ForeignKey(
        User,
        on_delete=CASCADE,
        related_name='sessions',
    )
    channel = CharField(
        max_length=16,
        choices=Channel.choices,
        default=Channel.WEB,
    )
    session_key = CharField(
        max_length=128,
        blank=True,
        default='',
        db_index=True,
    )
    refresh_jti = CharField(
        max_length=255,
        blank=True,
        default='',
        db_index=True,
    )
    user_agent = CharField(
        max_length=USER_SESSION_MAX_UA_LENGTH,
        blank=True,
        default='',
    )
    browser = CharField(max_length=64, blank=True, default='')
    os = CharField(max_length=64, blank=True, default='')
    device_label = CharField(max_length=128, blank=True, default='')
    ip_address = GenericIPAddressField(null=True, blank=True)
    ip_subnet = CharField(max_length=64, blank=True, default='')
    created_at = DateTimeField(default=timezone.now)
    last_seen_at = DateTimeField(default=timezone.now)
    revoked_at = DateTimeField(null=True, blank=True)
    revoked_reason = CharField(
        max_length=32,
        choices=RevokedReason.choices,
        blank=True,
        default='',
    )

    class Meta:
        ordering = ['-last_seen_at', '-id']
        constraints = [
            UniqueConstraint(
                fields=['session_key'],
                condition=Q(channel='web') & ~Q(session_key=''),
                name='unique_web_user_session_key',
            ),
        ]
        indexes = [
            Index(
                fields=['user', 'revoked_at', '-last_seen_at'],
                name='users_sess_user_rev_seen_idx',
            ),
        ]
        verbose_name = _('Сессия пользователя')
        verbose_name_plural = _('Сессии пользователей')

    def __str__(self) -> str:
        return f'{self.user.username} ({self.channel}, {self.sid})'


class TokenAdmin(admin.ModelAdmin[Any]):
    """Admin configuration for token model.

    Provides search functionality for tokens by key and username.
    """

    search_fields = ('key', 'user__username')

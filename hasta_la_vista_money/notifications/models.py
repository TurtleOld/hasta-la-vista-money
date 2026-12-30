from datetime import datetime
from typing import ClassVar

from django.contrib.auth.models import Group
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.users.models import User

HOURS_IN_DAY = 24
HOURS_IN_DAY_MAX = HOURS_IN_DAY - 1
WEEKDAYS_MAX = 6
REMIND_DAYS_MAX = 365
CASHFLOW_HORIZON_DAYS_MIN = 1
CASHFLOW_HORIZON_DAYS_MAX = 365


def _hour_validators() -> list[MinValueValidator | MaxValueValidator]:
    return [MinValueValidator(0), MaxValueValidator(HOURS_IN_DAY_MAX)]


class Notification(models.Model):
    class Kind(models.TextChoices):
        CREDIT_CARD_GRACE = 'credit_card_grace', _('Льготный период')
        LOAN_PAYMENT = 'loan_payment', _('Платёж по кредиту')
        DEPOSIT_MATURITY = 'deposit_maturity', _('Окончание вклада')
        DEPOSIT_INTEREST = 'deposit_interest', _('Проценты по вкладу')
        RECURRING_OPERATION = 'recurring_operation', _('Регулярная операция')
        CASHFLOW_GAP = 'cashflow_gap', _('Кассовый разрыв')
        BUDGET_LIMIT = 'budget_limit', _('Лимит бюджета')
        EXPENSE_ANOMALY = 'expense_anomaly', _('Аномалия расходов')
        STATEMENT_ISSUE = 'statement_issue', _('Проблема выписки')
        LOW_BALANCE = 'low_balance', _('Низкий остаток')
        RECEIPT_ERROR = 'receipt_error', _('Ошибка чека')
        NEW_LOGIN = 'new_login', _('Новый вход в аккаунт')

    class Severity(models.TextChoices):
        INFO = 'info', _('Информация')
        WARNING = 'warning', _('Предупреждение')
        DANGER = 'danger', _('Критично')

    class Status(models.TextChoices):
        ACTIVE = 'active', _('Актуально')
        READ = 'read', _('Прочитано')
        SNOOZED = 'snoozed', _('Отложено')
        DISMISSED = 'dismissed', _('Скрыто')
        RESOLVED = 'resolved', _('Закрыто')

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='notifications',
        verbose_name=_('Пользователь'),
    )
    kind = models.CharField(
        max_length=32,
        choices=Kind.choices,
        verbose_name=_('Категория'),
    )
    severity = models.CharField(
        max_length=16,
        choices=Severity.choices,
        default=Severity.INFO,
        verbose_name=_('Важность'),
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.ACTIVE,
        verbose_name=_('Статус'),
    )
    occurrence_version = models.PositiveIntegerField(
        default=1,
        verbose_name=_('Версия возникновения'),
    )
    dedup_key = models.CharField(
        max_length=255,
        verbose_name=_('Ключ дедупликации'),
    )
    title = models.CharField(
        max_length=255,
        verbose_name=_('Заголовок'),
    )
    message = models.TextField(verbose_name=_('Сообщение'))
    masked_message = models.TextField(
        blank=True,
        default='',
        verbose_name=_('Сообщение без сумм'),
    )
    action_url = models.CharField(
        max_length=500,
        blank=True,
        default='',
        verbose_name=_('Ссылка действия'),
    )
    action_label = models.CharField(
        max_length=120,
        blank=True,
        default='',
        verbose_name=_('Текст действия'),
    )
    currency = models.CharField(
        max_length=3,
        blank=True,
        default='',
        verbose_name=_('Валюта'),
    )
    snoozed_until = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Отложено до'),
    )
    read_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Прочитано'),
    )
    resolved_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Закрыто'),
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name=_('Дата создания'),
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name=_('Дата обновления'),
    )
    payload = models.JSONField(
        default=dict,
        blank=True,
        verbose_name=_('Служебные данные'),
    )

    class Meta:
        verbose_name = _('Уведомление')
        verbose_name_plural = _('Уведомления')
        ordering: ClassVar[list[str]] = ['-created_at', '-pk']
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=['user', 'dedup_key'],
                name='unique_notification_dedup_key_per_user',
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=['user', 'status', '-created_at'],
                name='notif_user_status_created_idx',
            ),
            models.Index(
                fields=['user', 'dedup_key'],
                name='notif_user_dedup_idx',
            ),
            models.Index(
                fields=['status', 'snoozed_until'],
                name='notif_status_snoozed_idx',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.kind}: {self.title}'

    def effective_status(self, now: datetime | None = None) -> str:
        current = now or timezone.now()
        if self.status == self.Status.SNOOZED and (
            self.snoozed_until is None or self.snoozed_until <= current
        ):
            return self.Status.ACTIVE
        return self.status

    @property
    def effective_status_label(self) -> str | Promise:
        return self.Status(self.effective_status()).label

    @property
    def is_effectively_active(self) -> bool:
        return self.effective_status() == self.Status.ACTIVE


class NotificationPreference(models.Model):
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='notification_preference',
        verbose_name=_('Пользователь'),
    )
    in_app_enabled = models.BooleanField(
        default=True,
        verbose_name=_('Уведомления в приложении'),
    )
    email_enabled = models.BooleanField(
        default=False,
        verbose_name=_('Уведомления по Email'),
    )
    telegram_enabled = models.BooleanField(
        default=False,
        verbose_name=_('Уведомления в Telegram'),
    )
    daily_digest_enabled = models.BooleanField(
        default=True,
        verbose_name=_('Ежедневная сводка'),
    )
    daily_digest_hour = models.PositiveSmallIntegerField(
        default=9,
        validators=_hour_validators(),
        verbose_name=_('Час ежедневной сводки'),
    )
    quiet_hours_enabled = models.BooleanField(
        default=True,
        verbose_name=_('Тихие часы'),
    )
    quiet_hours_start = models.PositiveSmallIntegerField(
        default=22,
        validators=_hour_validators(),
        verbose_name=_('Начало тихих часов'),
    )
    quiet_hours_end = models.PositiveSmallIntegerField(
        default=8,
        validators=_hour_validators(),
        verbose_name=_('Конец тихих часов'),
    )
    weekly_summary_enabled = models.BooleanField(
        default=True,
        verbose_name=_('Еженедельная сводка'),
    )
    weekly_summary_weekday = models.PositiveSmallIntegerField(
        default=6,
        validators=[MinValueValidator(0), MaxValueValidator(WEEKDAYS_MAX)],
        verbose_name=_('День недели сводки'),
    )
    weekly_summary_hour = models.PositiveSmallIntegerField(
        default=19,
        validators=_hour_validators(),
        verbose_name=_('Час еженедельной сводки'),
    )
    notify_credit_cards = models.BooleanField(
        default=True,
        verbose_name=_('Кредитные карты'),
    )
    notify_loans = models.BooleanField(
        default=True,
        verbose_name=_('Кредиты'),
    )
    notify_deposits = models.BooleanField(
        default=True,
        verbose_name=_('Вклады'),
    )
    notify_recurring = models.BooleanField(
        default=True,
        verbose_name=_('Регулярные операции'),
    )
    notify_cashflow_gap = models.BooleanField(
        default=True,
        verbose_name=_('Кассовый разрыв'),
    )
    notify_budget = models.BooleanField(
        default=True,
        verbose_name=_('Бюджет'),
    )
    notify_anomalies = models.BooleanField(
        default=True,
        verbose_name=_('Аномалии расходов'),
    )
    notify_statements = models.BooleanField(
        default=True,
        verbose_name=_('Банковские выписки'),
    )
    notify_low_balance = models.BooleanField(
        default=True,
        verbose_name=_('Низкий остаток'),
    )
    notify_receipts = models.BooleanField(
        default=True,
        verbose_name=_('Чеки'),
    )
    grace_remind_days = models.PositiveSmallIntegerField(
        default=7,
        validators=[MinValueValidator(0), MaxValueValidator(REMIND_DAYS_MAX)],
        verbose_name=_('Напомнить о льготном периоде, дней'),
    )
    loan_remind_days = models.PositiveSmallIntegerField(
        default=3,
        validators=[MinValueValidator(0), MaxValueValidator(REMIND_DAYS_MAX)],
        verbose_name=_('Напомнить о платеже по кредиту, дней'),
    )
    deposit_remind_days = models.PositiveSmallIntegerField(
        default=7,
        validators=[MinValueValidator(0), MaxValueValidator(REMIND_DAYS_MAX)],
        verbose_name=_('Напомнить о вкладе, дней'),
    )
    recurring_remind_days = models.PositiveSmallIntegerField(
        default=2,
        validators=[MinValueValidator(0), MaxValueValidator(REMIND_DAYS_MAX)],
        verbose_name=_('Напомнить о регулярной операции, дней'),
    )
    cashflow_horizon_days = models.PositiveSmallIntegerField(
        default=14,
        validators=[
            MinValueValidator(CASHFLOW_HORIZON_DAYS_MIN),
            MaxValueValidator(CASHFLOW_HORIZON_DAYS_MAX),
        ],
        verbose_name=_('Горизонт прогноза кассовых разрывов, дней'),
    )
    include_family_critical = models.BooleanField(
        default=False,
        verbose_name=_('Критичные напоминания по семье'),
    )
    hide_amounts_external = models.BooleanField(
        default=False,
        verbose_name=_('Скрывать суммы в Email и Telegram'),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _('Настройки уведомлений')
        verbose_name_plural = _('Настройки уведомлений')

    def __str__(self) -> str:
        return f'NotificationPreference({self.user.pk})'


class NotificationDeliveryLog(models.Model):
    class Channel(models.TextChoices):
        EMAIL = 'email', _('Email')
        TELEGRAM = 'telegram', _('Telegram')

    class DeliveryKind(models.TextChoices):
        INSTANT = 'instant', _('Мгновенное')
        DAILY_DIGEST = 'daily_digest', _('Утренняя сводка')
        WEEKLY_SUMMARY = 'weekly_summary', _('Еженедельный итог')

    class Status(models.TextChoices):
        PENDING = 'pending', _('В очереди')
        SENT = 'sent', _('Отправлено')
        FAILED = 'failed', _('Ошибка')
        SKIPPED = 'skipped', _('Пропущено')

    notification = models.ForeignKey(
        Notification,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='delivery_logs',
        verbose_name=_('Уведомление'),
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='notification_delivery_logs',
        verbose_name=_('Пользователь'),
    )
    channel = models.CharField(
        max_length=16,
        choices=Channel.choices,
        verbose_name=_('Канал'),
    )
    delivery_kind = models.CharField(
        max_length=24,
        choices=DeliveryKind.choices,
        verbose_name=_('Тип доставки'),
    )
    period_key = models.CharField(
        max_length=32,
        blank=True,
        default='',
        verbose_name=_('Ключ периода'),
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        verbose_name=_('Статус'),
    )
    error_message = models.TextField(
        blank=True,
        default='',
        verbose_name=_('Ошибка'),
    )
    sent_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Отправлено'),
    )
    next_retry_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Следующая попытка'),
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name=_('Дата создания'),
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name=_('Дата обновления'),
    )

    class Meta:
        verbose_name = _('Лог доставки уведомления')
        verbose_name_plural = _('Логи доставки уведомлений')
        ordering: ClassVar[list[str]] = ['-created_at', '-pk']
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=[
                    'user',
                    'notification',
                    'channel',
                    'delivery_kind',
                    'period_key',
                ],
                condition=models.Q(
                    delivery_kind='instant',
                    notification__isnull=False,
                ),
                name='uniq_notif_delivery_instant',
            ),
            models.UniqueConstraint(
                fields=['user', 'channel', 'delivery_kind', 'period_key'],
                condition=models.Q(
                    delivery_kind__in=('daily_digest', 'weekly_summary'),
                    notification__isnull=True,
                ),
                name='uniq_notif_delivery_period',
            ),
        ]
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=['user', 'channel', 'delivery_kind', '-created_at'],
                name='notif_deliv_user_ch_kind_idx',
            ),
            models.Index(
                fields=['notification', 'channel'],
                name='notif_deliv_notif_ch_idx',
            ),
        ]

    def __str__(self) -> str:
        target = self.notification_id or self.period_key
        return (
            f'NotificationDeliveryLog({self.user_id}, {self.channel}, '
            f'{self.delivery_kind}, {target}, {self.status})'
        )


class TelegramConnection(models.Model):
    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='telegram_connection',
        verbose_name=_('Пользователь'),
    )
    chat_id = models.BigIntegerField(
        unique=True,
        null=True,
        blank=True,
        verbose_name=_('ID чата Telegram'),
    )
    telegram_username = models.CharField(
        max_length=constants.TELEGRAM_USERNAME_MAX_LENGTH,
        blank=True,
        default='',
        verbose_name=_('Имя пользователя Telegram'),
    )
    is_active = models.BooleanField(
        default=True,
        verbose_name=_('Активно'),
    )
    connected_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Дата подключения'),
    )
    default_account = models.ForeignKey(
        Account,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='telegram_default_connections',
        verbose_name=_('Счёт по умолчанию для Telegram'),
    )
    last_receipt_account = models.ForeignKey(
        Account,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='telegram_receipt_connections',
        verbose_name=_('Последний счёт для чеков в Telegram'),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _('Привязка Telegram')
        verbose_name_plural = _('Привязки Telegram')

    def __str__(self) -> str:
        return f'TelegramConnection({self.user_id}, active={self.is_active})'


class TelegramLinkToken(models.Model):
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='telegram_link_tokens',
        verbose_name=_('Пользователь'),
    )
    token_hash = models.CharField(
        max_length=64,
        unique=True,
        verbose_name=_('Хеш токена'),
    )
    expires_at = models.DateTimeField(verbose_name=_('Истекает'))
    used_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Использован'),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _('Токен привязки Telegram')
        verbose_name_plural = _('Токены привязки Telegram')
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=['user', 'expires_at'],
                name='tg_link_tok_user_exp_idx',
            ),
        ]

    def __str__(self) -> str:
        used = self.used_at is not None
        return f'TelegramLinkToken({self.user_id}, used={used})'


class TelegramCallbackEvent(models.Model):
    callback_query_id = models.CharField(
        max_length=128,
        unique=True,
        verbose_name=_('ID callback-запроса Telegram'),
    )
    chat_id = models.BigIntegerField(verbose_name=_('ID чата Telegram'))
    notification = models.ForeignKey(
        Notification,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='telegram_callback_events',
        verbose_name=_('Уведомление'),
    )
    action = models.CharField(
        max_length=32,
        verbose_name=_('Действие'),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _('Событие кнопки Telegram')
        verbose_name_plural = _('События кнопок Telegram')

    def __str__(self) -> str:
        return f'TelegramCallbackEvent({self.callback_query_id}, {self.action})'


class FamilyTelegramChat(models.Model):
    group = models.OneToOneField(
        Group,
        on_delete=models.CASCADE,
        related_name='telegram_chat',
        verbose_name=_('Семейная группа'),
    )
    chat_id = models.BigIntegerField(
        unique=True,
        verbose_name=_('ID группового чата Telegram'),
    )
    chat_title = models.CharField(
        max_length=constants.TELEGRAM_FAMILY_CHAT_TITLE_MAX_LENGTH,
        blank=True,
        default='',
        verbose_name=_('Название чата'),
    )
    connected_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='connected_family_telegram_chats',
        verbose_name=_('Подключил'),
    )
    send_family_alerts = models.BooleanField(
        default=False,
        verbose_name=_('Слать критичные семейные уведомления'),
    )
    send_new_login_alerts = models.BooleanField(
        default=False,
        verbose_name=_('Уведомлять о входах с новых устройств'),
    )
    is_active = models.BooleanField(
        default=True,
        verbose_name=_('Активно'),
    )
    connected_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name=_('Дата подключения'),
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _('Семейный чат Telegram')
        verbose_name_plural = _('Семейные чаты Telegram')

    def __str__(self) -> str:
        return (
            f'FamilyTelegramChat(group={self.group_id}, '
            f'chat_id={self.chat_id}, active={self.is_active})'
        )


class FamilyTelegramLinkToken(models.Model):
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        related_name='telegram_link_tokens',
        verbose_name=_('Семейная группа'),
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='family_telegram_link_tokens',
        verbose_name=_('Создал'),
    )
    token_hash = models.CharField(
        max_length=64,
        unique=True,
        verbose_name=_('Хеш токена'),
    )
    expires_at = models.DateTimeField(verbose_name=_('Истекает'))
    used_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Использован'),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _('Токен привязки семейного чата Telegram')
        verbose_name_plural = _('Токены привязки семейного чата Telegram')
        indexes: ClassVar[list[models.Index]] = [
            models.Index(
                fields=['group', 'expires_at'],
                name='tg_fam_tok_grp_exp_idx',
            ),
        ]

    def __str__(self) -> str:
        used = self.used_at is not None
        return f'FamilyTelegramLinkToken(group={self.group_id}, used={used})'


class FamilyTelegramAlertLog(models.Model):
    family_chat = models.ForeignKey(
        FamilyTelegramChat,
        on_delete=models.CASCADE,
        related_name='alert_logs',
        verbose_name=_('Семейный чат'),
    )
    dedup_key = models.CharField(
        max_length=255,
        verbose_name=_('Ключ дедупликации'),
    )
    kind = models.CharField(
        max_length=32,
        choices=Notification.Kind.choices,
        verbose_name=_('Категория'),
    )
    status = models.CharField(
        max_length=16,
        choices=NotificationDeliveryLog.Status.choices,
        default=NotificationDeliveryLog.Status.PENDING,
        verbose_name=_('Статус'),
    )
    error_message = models.TextField(
        blank=True,
        default='',
        verbose_name=_('Ошибка'),
    )
    sent_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Отправлено'),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _('Лог семейного алерта Telegram')
        verbose_name_plural = _('Логи семейных алертов Telegram')
        constraints: ClassVar[list[models.BaseConstraint]] = [
            models.UniqueConstraint(
                fields=['family_chat', 'dedup_key'],
                name='uniq_tg_family_alert_dedup',
            ),
        ]

    def __str__(self) -> str:
        return (
            f'FamilyTelegramAlertLog(chat={self.family_chat_id}, '
            f'key={self.dedup_key}, status={self.status})'
        )

from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import structlog
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.timezones import local_date, user_timezone
from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationDeliveryLog,
    NotificationPreference,
)
from hasta_la_vista_money.notifications.services.loan_obligations import (
    build_loan_installments,
)
from hasta_la_vista_money.notifications.services.rules.periods import (
    local_month_bounds,
    month_start,
)
from hasta_la_vista_money.notifications.types import (
    DailyDigestPayload,
    DeliveryResult,
    DigestGroup,
    DigestItem,
    UpcomingObligation,
    WeeklyBudgetStatus,
    WeeklyCurrencyTotal,
    WeeklySummaryPayload,
)
from hasta_la_vista_money.transactions.models import TransactionType
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.groups import readable_users

if TYPE_CHECKING:
    from core.protocols.services import AccountServiceProtocol
    from hasta_la_vista_money.notifications.protocols import (
        FamilyTelegramChatServiceProtocol,
        NotificationChannelProtocol,
    )
    from hasta_la_vista_money.notifications.repositories import (
        NotificationDeliveryLogRepository,
        NotificationPreferenceRepository,
        NotificationRepository,
        NotificationSummaryRepository,
        ObligationsRepository,
        SpendingRuleRepository,
    )

logger = structlog.get_logger(__name__)

_SEVERITY_ORDER = (
    (Notification.Severity.DANGER, _('Критично')),
    (Notification.Severity.WARNING, _('Предупреждение')),
    (Notification.Severity.INFO, _('Информация')),
)
_MASKED_FALLBACK_TEXT = _(
    'Откройте приложение, чтобы посмотреть детали уведомления.',
)
_CONTROL_CHAR_EXCLUSIVE_MAX = 32
_DELETE_CONTROL_CHAR = 127
_SENSITIVE_QUERY_KEYS = frozenset({'amount'})


def is_in_quiet_hours(
    preference: NotificationPreference,
    local_hour: int,
) -> bool:
    if not preference.quiet_hours_enabled:
        return False
    start = preference.quiet_hours_start
    end = preference.quiet_hours_end
    if start == end:
        return False
    if start < end:
        return start <= local_hour < end
    return local_hour >= start or local_hour < end


def _local_datetime(user: User, moment: datetime) -> datetime:
    value = (
        moment
        if not timezone.is_naive(moment)
        else moment.replace(
            tzinfo=UTC,
        )
    )
    return value.astimezone(user_timezone(user))


def _safe_action_url(action_url: str, *, hide_amounts: bool) -> str:
    fallback = reverse('notifications:list')
    if not action_url:
        return fallback
    if any(
        ord(ch) < _CONTROL_CHAR_EXCLUSIVE_MAX or ord(ch) == _DELETE_CONTROL_CHAR
        for ch in action_url
    ):
        return fallback
    if not action_url.startswith('/') or action_url.startswith(('//', '/\\')):
        return fallback
    if not hide_amounts:
        return action_url
    parts = urlsplit(action_url)
    if not parts.query:
        return action_url
    filtered = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in _SENSITIVE_QUERY_KEYS
    ]
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(filtered), ''),
    )


def _safe_external_text(
    notification: Notification,
    *,
    hide_amounts: bool,
) -> str:
    if not hide_amounts:
        return notification.message
    masked = notification.masked_message.strip()
    return masked or str(_MASKED_FALLBACK_TEXT)


def _iso_week_key(day: date) -> str:
    iso = day.isocalendar()
    return f'{iso.year}-W{iso.week:02d}'


def _digest_date_from_key(period_key: str | None, fallback: date) -> date:
    if not period_key:
        return fallback
    try:
        return date.fromisoformat(period_key)
    except ValueError:
        return fallback


def _truncate_error(message: str) -> str:
    return message[: constants.NOTIFICATION_DELIVERY_ERROR_MAX_LENGTH]


class NotificationDispatchService:
    def __init__(
        self,
        *,
        notification_repository: 'NotificationRepository',
        preference_repository: 'NotificationPreferenceRepository',
        delivery_log_repository: 'NotificationDeliveryLogRepository',
        summary_repository: 'NotificationSummaryRepository',
        spending_repository: 'SpendingRuleRepository',
        obligations_repository: 'ObligationsRepository',
        account_service: 'AccountServiceProtocol',
        channels: Sequence['NotificationChannelProtocol'],
        family_chat_service: 'FamilyTelegramChatServiceProtocol | None' = None,
    ) -> None:
        self.notification_repository = notification_repository
        self.preference_repository = preference_repository
        self.delivery_log_repository = delivery_log_repository
        self.summary_repository = summary_repository
        self.spending_repository = spending_repository
        self.obligations_repository = obligations_repository
        self.account_service = account_service
        self.channels = tuple(channels)
        self.family_chat_service = family_chat_service

    def dispatch_pending(
        self,
        *,
        batch_size: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, int]:
        stats = {
            'users': 0,
            'failed_users': 0,
            'instant_sent': 0,
            'digest_sent': 0,
            'weekly_sent': 0,
            'failed_deliveries': 0,
        }
        if not any(channel.is_configured() for channel in self.channels):
            return stats
        current = now if now is not None else timezone.now()
        self.delivery_log_repository.fail_stale_pending(now=current)
        size = batch_size or constants.NOTIFICATION_DISPATCH_BATCH_SIZE
        last_pk = 0
        while True:
            users = self.preference_repository.active_user_batch(
                last_pk,
                size,
            )
            if not users:
                break
            last_pk = users[-1].pk
            for user in users:
                try:
                    user_stats = self.dispatch_for_user(user, now=now)
                    stats['users'] += 1
                    for key in (
                        'instant_sent',
                        'digest_sent',
                        'weekly_sent',
                        'failed_deliveries',
                    ):
                        stats[key] += user_stats[key]
                except Exception:
                    stats['failed_users'] += 1
                    logger.exception(
                        'notification_dispatch_user_failed',
                        user_id=user.pk,
                    )
        if self.family_chat_service is not None:
            try:
                stats['instant_sent'] += (
                    self.family_chat_service.dispatch_family_alerts()
                )
            except Exception:
                logger.exception('family_telegram_alert_dispatch_failed')
        return stats

    def dispatch_for_user(
        self,
        user: User,
        *,
        now: datetime | None = None,
    ) -> dict[str, int]:
        stats = {
            'instant_sent': 0,
            'digest_sent': 0,
            'weekly_sent': 0,
            'failed_deliveries': 0,
        }
        current = now if now is not None else timezone.now()
        self.delivery_log_repository.fail_stale_pending(
            user=user,
            now=current,
        )
        preference = self.preference_repository.get_existing(user)
        if preference is None:
            return stats
        active_channels = [
            channel
            for channel in self.channels
            if channel.is_configured()
            and channel.is_enabled_for(user, preference)
        ]
        if not active_channels:
            return stats

        local_now = _local_datetime(user, current)
        local_hour = local_now.hour
        today = local_date(user, current)
        accessible_family_ids = {
            member.pk for member in readable_users(user, constants.FAMILY_SCOPE)
        }
        active_notifications = list(
            self.notification_repository.list_active_for_delivery(
                user,
                now=current,
                accessible_family_ids=accessible_family_ids,
            ),
        )

        if not is_in_quiet_hours(preference, local_hour):
            self._dispatch_instant_batch(
                stats=stats,
                channels=active_channels,
                user=user,
                notifications=active_notifications,
                now_override=now,
                current=current,
            )

        daily_in_window = (
            preference.daily_digest_enabled
            and local_hour == preference.daily_digest_hour
            and bool(active_notifications)
        )
        if preference.daily_digest_enabled and active_notifications:
            self._run_period_dispatch(
                delivery_kind=NotificationDeliveryLog.DeliveryKind.DAILY_DIGEST,
                in_window=daily_in_window,
                current_period_key=today.isoformat(),
                user=user,
                active_channels=active_channels,
                current=current,
                dispatch_fn=lambda chs, key, ref_moment, *, retry_only: (
                    self._dispatch_daily_digest(
                        stats=stats,
                        channels=chs,
                        user=user,
                        today=local_date(user, ref_moment),
                        period_key=key,
                        now_override=now,
                        current=current,
                        retry_only=retry_only,
                    )
                ),
            )

        weekly_in_window = (
            preference.weekly_summary_enabled
            and local_now.weekday() == preference.weekly_summary_weekday
            and local_hour == preference.weekly_summary_hour
        )
        if preference.weekly_summary_enabled:
            self._run_period_dispatch(
                delivery_kind=(
                    NotificationDeliveryLog.DeliveryKind.WEEKLY_SUMMARY
                ),
                in_window=weekly_in_window,
                current_period_key=_iso_week_key(today),
                user=user,
                active_channels=active_channels,
                current=current,
                dispatch_fn=lambda chs, key, ref_moment, *, retry_only: (
                    self._dispatch_weekly_summary(
                        stats=stats,
                        channels=chs,
                        user=user,
                        reference_moment=ref_moment,
                        period_key=key,
                        now_override=now,
                        current=current,
                        retry_only=retry_only,
                    )
                ),
            )

        return stats

    def _run_period_dispatch(
        self,
        *,
        delivery_kind: str,
        in_window: bool,
        current_period_key: str,
        user: User,
        active_channels: Sequence['NotificationChannelProtocol'],
        current: datetime,
        dispatch_fn: Any,
    ) -> None:
        channels_by_name = {ch.channel_name: ch for ch in active_channels}
        due_retries = self.delivery_log_repository.due_period_retries(
            user,
            delivery_kind,
            now=current,
        )
        current_retry_moments = {
            channel_name: created_at
            for channel_name, period_key, created_at in due_retries
            if period_key == current_period_key
        }
        if in_window:
            fresh_channels = tuple(
                ch
                for ch in active_channels
                if ch.channel_name not in current_retry_moments
            )
            if fresh_channels:
                dispatch_fn(
                    fresh_channels,
                    current_period_key,
                    current,
                    retry_only=False,
                )
        for channel_name, retry_period_key, attempt_created_at in due_retries:
            retry_channel = channels_by_name.get(channel_name)
            if retry_channel is None:
                continue
            dispatch_fn(
                (retry_channel,),
                retry_period_key,
                attempt_created_at,
                retry_only=True,
            )

    def _refresh_send_context(
        self,
        user: User,
        channel: 'NotificationChannelProtocol',
    ) -> tuple[NotificationPreference, set[int]] | None:
        preference = self.preference_repository.get_existing(user)
        if preference is None:
            return None
        if not channel.is_configured() or not channel.is_enabled_for(
            user,
            preference,
        ):
            return None
        accessible_family_ids = {
            member.pk for member in readable_users(user, constants.FAMILY_SCOPE)
        }
        return preference, accessible_family_ids

    def _skip_delivery(self, log_id: int, reason: str) -> str:
        self.delivery_log_repository.mark_finished(
            log_id,
            status=NotificationDeliveryLog.Status.SKIPPED,
            error_message=_truncate_error(reason),
        )
        return NotificationDeliveryLog.Status.SKIPPED

    def _release_delivery(
        self,
        log_id: int,
        *,
        retry_only: bool = False,
        now: datetime | None = None,
    ) -> None:
        if retry_only:
            self.delivery_log_repository.mark_finished(
                log_id,
                status=NotificationDeliveryLog.Status.FAILED,
                error_message='retryable:deferred',
                next_retry_at=now if now is not None else timezone.now(),
            )
            return
        self.delivery_log_repository.release_pending(log_id)

    def _dispatch_instant_batch(
        self,
        *,
        stats: dict[str, int],
        channels: Sequence['NotificationChannelProtocol'],
        user: User,
        notifications: Sequence[Notification],
        now_override: datetime | None,
        current: datetime,
    ) -> None:
        critical_notifications = [
            item
            for item in notifications
            if isinstance(item.payload, dict)
            and item.payload.get('is_critical') is True
        ]
        for notification in critical_notifications:
            for channel in channels:
                moment = (
                    now_override if now_override is not None else timezone.now()
                )
                refreshed = self._refresh_send_context(user, channel)
                if refreshed is None:
                    continue
                preference, accessible_family_ids = refreshed
                if is_in_quiet_hours(
                    preference,
                    _local_datetime(user, moment).hour,
                ):
                    return
                fresh_notification = (
                    self.notification_repository.get_active_for_delivery(
                        user,
                        notification.pk,
                        now=moment,
                        accessible_family_ids=accessible_family_ids,
                    )
                )
                if fresh_notification is None:
                    break
                if (
                    not isinstance(fresh_notification.payload, dict)
                    or fresh_notification.payload.get('is_critical') is not True
                ):
                    break
                status = self._deliver_instant(
                    channel=channel,
                    user=user,
                    notification=fresh_notification,
                    now_override=now_override,
                    current=moment if now_override is None else current,
                )
                if status == NotificationDeliveryLog.Status.SENT:
                    stats['instant_sent'] += 1
                elif status == NotificationDeliveryLog.Status.FAILED:
                    stats['failed_deliveries'] += 1

    def _dispatch_daily_digest(
        self,
        *,
        stats: dict[str, int],
        channels: Sequence['NotificationChannelProtocol'],
        user: User,
        today: date,
        period_key: str,
        now_override: datetime | None,
        current: datetime,
        retry_only: bool,
    ) -> None:
        for channel in channels:
            precheck = self._refresh_send_context(user, channel)
            if precheck is None or not precheck[0].daily_digest_enabled:
                continue
            log = self.delivery_log_repository.claim_period(
                user,
                channel.channel_name,
                NotificationDeliveryLog.DeliveryKind.DAILY_DIGEST,
                period_key,
                now=current,
                retry_only=retry_only,
            )
            if log is None:
                continue
            moment = (
                now_override if now_override is not None else timezone.now()
            )
            refreshed = self._refresh_send_context(user, channel)
            if refreshed is None:
                self._release_delivery(
                    log.pk,
                    retry_only=retry_only,
                    now=current,
                )
                continue
            preference, accessible_family_ids = refreshed
            if not preference.daily_digest_enabled:
                self._release_delivery(
                    log.pk,
                    retry_only=retry_only,
                    now=current,
                )
                continue
            fresh_notifications = list(
                self.notification_repository.list_active_for_delivery(
                    user,
                    now=moment,
                    accessible_family_ids=accessible_family_ids,
                ),
            )
            if not fresh_notifications:
                self._release_delivery(
                    log.pk,
                    retry_only=retry_only,
                    now=current,
                )
                continue
            digest = self._build_daily_digest(
                today=today,
                notifications=fresh_notifications,
                hide_amounts=preference.hide_amounts_external,
                period_key=period_key,
            )
            status = self._execute_and_finalize(
                log_id=log.pk,
                now_override=now_override,
                sender=lambda ch=channel, pref=preference, payload=digest: (
                    ch.send_daily_digest(
                        user,
                        pref,
                        payload,
                    )
                ),
            )
            if status == NotificationDeliveryLog.Status.SENT:
                stats['digest_sent'] += 1
            elif status == NotificationDeliveryLog.Status.FAILED:
                stats['failed_deliveries'] += 1

    def _refresh_weekly_preference(
        self,
        user: User,
        channel: 'NotificationChannelProtocol',
    ) -> NotificationPreference | None:
        refreshed = self._refresh_send_context(user, channel)
        if refreshed is None or not refreshed[0].weekly_summary_enabled:
            return None
        return refreshed[0]

    def _dispatch_weekly_summary(
        self,
        *,
        stats: dict[str, int],
        channels: Sequence['NotificationChannelProtocol'],
        user: User,
        reference_moment: datetime,
        period_key: str,
        now_override: datetime | None,
        current: datetime,
        retry_only: bool,
    ) -> None:
        reference_today = local_date(user, reference_moment)
        for channel in channels:
            if self._refresh_weekly_preference(user, channel) is None:
                continue
            log = self.delivery_log_repository.claim_period(
                user,
                channel.channel_name,
                NotificationDeliveryLog.DeliveryKind.WEEKLY_SUMMARY,
                period_key,
                now=current,
                retry_only=retry_only,
            )
            if log is None:
                continue
            preference = self._refresh_weekly_preference(user, channel)
            if preference is None:
                self._release_delivery(
                    log.pk,
                    retry_only=retry_only,
                    now=current,
                )
                continue
            summary = self._build_weekly_summary(
                user=user,
                today=reference_today,
                current=reference_moment,
                period_key=period_key,
                hide_amounts=preference.hide_amounts_external,
            )
            latest = self._refresh_weekly_preference(user, channel)
            if latest is None:
                self._release_delivery(
                    log.pk,
                    retry_only=retry_only,
                    now=current,
                )
                continue
            if latest.hide_amounts_external and not summary.hide_amounts:
                summary = self._build_weekly_summary(
                    user=user,
                    today=reference_today,
                    current=reference_moment,
                    period_key=period_key,
                    hide_amounts=True,
                )
            status = self._execute_and_finalize(
                log_id=log.pk,
                now_override=now_override,
                sender=lambda ch=channel, pref=latest, payload=summary: (
                    ch.send_weekly_summary(user, pref, payload)
                ),
            )
            if status == NotificationDeliveryLog.Status.SENT:
                stats['weekly_sent'] += 1
            elif status == NotificationDeliveryLog.Status.FAILED:
                stats['failed_deliveries'] += 1

    def _deliver_instant(
        self,
        *,
        channel: 'NotificationChannelProtocol',
        user: User,
        notification: Notification,
        now_override: datetime | None,
        current: datetime,
    ) -> str | None:
        claimed_occurrence = notification.occurrence_version
        log = self.delivery_log_repository.claim_instant(
            user,
            notification,
            channel.channel_name,
            now=current,
        )
        if log is None:
            return None
        moment = now_override if now_override is not None else timezone.now()
        refreshed = self._refresh_send_context(user, channel)
        if refreshed is None:
            self._release_delivery(log.pk)
            return None
        preference, accessible_family_ids = refreshed
        fresh_notification = (
            self.notification_repository.get_active_for_delivery(
                user,
                notification.pk,
                now=moment,
                accessible_family_ids=accessible_family_ids,
            )
        )
        if (
            is_in_quiet_hours(preference, _local_datetime(user, moment).hour)
            or fresh_notification is None
            or not isinstance(fresh_notification.payload, dict)
            or fresh_notification.payload.get('is_critical') is not True
        ):
            self._release_delivery(log.pk)
            return None
        if fresh_notification.occurrence_version != claimed_occurrence:
            return self._skip_delivery(log.pk, 'occurrence_changed')
        hide_amounts = preference.hide_amounts_external
        text = _safe_external_text(
            fresh_notification,
            hide_amounts=hide_amounts,
        )
        action_url = _safe_action_url(
            fresh_notification.action_url,
            hide_amounts=hide_amounts,
        )
        return self._execute_and_finalize(
            log_id=log.pk,
            now_override=now_override,
            sender=lambda: channel.send_instant(
                user,
                preference,
                fresh_notification,
                text=text,
                action_url=action_url,
                hide_amounts=hide_amounts,
            ),
        )

    def _execute_and_finalize(
        self,
        *,
        log_id: int,
        now_override: datetime | None,
        sender: Any,
    ) -> str:
        next_retry_at: datetime | None = None
        retry_after: int | None = None
        try:
            result: DeliveryResult = sender()
            status = result.status
            error_message = _truncate_error(result.error_message)
            retry_after = result.retry_after
        except Exception as exc:
            logger.exception(
                'notification_delivery_send_failed',
                delivery_log_id=log_id,
            )
            status = NotificationDeliveryLog.Status.FAILED
            error_message = _truncate_error(str(exc))
        finished_at = (
            now_override if now_override is not None else timezone.now()
        )
        if (
            status == NotificationDeliveryLog.Status.FAILED
            and error_message.startswith('retryable:')
            and retry_after is not None
        ):
            next_retry_at = finished_at + timedelta(
                seconds=max(retry_after, 0),
            )
        sent_at = (
            finished_at
            if status == NotificationDeliveryLog.Status.SENT
            else None
        )
        self.delivery_log_repository.mark_finished(
            log_id,
            status=status,
            error_message=error_message,
            sent_at=sent_at,
            next_retry_at=next_retry_at,
        )
        return status

    def _build_daily_digest(
        self,
        *,
        today: date,
        notifications: Sequence[Notification],
        hide_amounts: bool,
        period_key: str | None = None,
    ) -> DailyDigestPayload:
        by_severity: dict[str, list[DigestItem]] = defaultdict(list)
        for notification in notifications:
            by_severity[notification.severity].append(
                DigestItem(
                    notification_id=notification.pk,
                    kind=notification.kind,
                    severity=notification.severity,
                    title=notification.title,
                    text=_safe_external_text(
                        notification,
                        hide_amounts=hide_amounts,
                    ),
                    action_url=_safe_action_url(
                        notification.action_url,
                        hide_amounts=hide_amounts,
                    ),
                    action_label=notification.action_label,
                ),
            )
        groups = tuple(
            DigestGroup(
                severity=severity,
                label=str(label),
                items=tuple(by_severity[severity]),
            )
            for severity, label in _SEVERITY_ORDER
            if by_severity.get(severity)
        )
        resolved_key = period_key or today.isoformat()
        digest_date = _digest_date_from_key(period_key, today)
        return DailyDigestPayload(
            period_key=resolved_key,
            digest_date=digest_date,
            hide_amounts=hide_amounts,
            total_count=len(notifications),
            groups=groups,
        )

    def _build_weekly_summary(
        self,
        *,
        user: User,
        today: date,
        current: datetime,
        period_key: str,
        hide_amounts: bool,
    ) -> WeeklySummaryPayload:
        tz = user_timezone(user)
        week_start = today - timedelta(
            days=constants.NOTIFICATION_WEEKLY_SUMMARY_DAYS - 1,
        )
        start_dt = datetime.combine(week_start, time.min, tzinfo=tz).astimezone(
            UTC,
        )
        current_utc = (
            current.astimezone(UTC)
            if not timezone.is_naive(current)
            else current.replace(tzinfo=UTC)
        )
        end_dt = min(
            datetime.combine(
                today + timedelta(days=1),
                time.min,
                tzinfo=tz,
            ).astimezone(UTC),
            current_utc,
        )
        currency_totals: tuple[WeeklyCurrencyTotal, ...] = ()
        if not hide_amounts:
            raw_totals = self.summary_repository.totals_by_currency(
                user,
                start_dt,
                end_dt,
            )
            currency_totals = tuple(
                WeeklyCurrencyTotal(
                    currency=currency,
                    expense_total=expense_total,
                    income_total=income_total,
                )
                for currency, (
                    expense_total,
                    income_total,
                ) in raw_totals.items()
            )
        budget_status = self._budget_status(user, today)
        upcoming_obligations = self._upcoming_obligations(
            user=user,
            today=today,
            current=current,
            hide_amounts=hide_amounts,
        )
        return WeeklySummaryPayload(
            period_key=period_key,
            week_start=week_start,
            week_end=today,
            hide_amounts=hide_amounts,
            currency_totals=currency_totals,
            budget_status=budget_status,
            upcoming_obligations=upcoming_obligations,
        )

    def _budget_status(self, user: User, today: date) -> WeeklyBudgetStatus:
        period = month_start(today)
        budgets = list(self.spending_repository.budgets([user], [period]))
        if not budgets:
            return WeeklyBudgetStatus(
                near_limit_count=0,
                exceeded_count=0,
                total_checked=0,
            )
        start_dt, end_dt = local_month_bounds(user, period)
        overall_fact: dict[str, Decimal] = defaultdict(lambda: Decimal(0))
        category_fact: dict[tuple[str, int], Decimal] = defaultdict(
            lambda: Decimal(0),
        )
        for tx in self.spending_repository.expense_transactions(
            [user],
            start_dt,
            end_dt,
        ):
            currency = tx.account.currency
            overall_fact[currency] += tx.amount
            category = tx.category
            root_id = category.parent_category_id or category.pk
            category_fact[(currency, root_id)] += tx.amount
        near_limit = 0
        exceeded = 0
        checked = 0
        for budget in budgets:
            if budget.amount_limit <= 0:
                continue
            checked += 1
            fact = (
                overall_fact[budget.currency]
                if budget.category_id is None
                else category_fact[(budget.currency, budget.category_id)]
            )
            percent = (
                fact
                / budget.amount_limit
                * Decimal(
                    constants.ONE_HUNDRED,
                )
            )
            if percent >= Decimal(constants.ONE_HUNDRED):
                exceeded += 1
            elif percent >= Decimal(budget.alert_threshold):
                near_limit += 1
        return WeeklyBudgetStatus(
            near_limit_count=near_limit,
            exceeded_count=exceeded,
            total_checked=checked,
        )

    def _upcoming_obligations(
        self,
        *,
        user: User,
        today: date,
        current: datetime,
        hide_amounts: bool,
    ) -> tuple[UpcomingObligation, ...]:
        horizon = today + timedelta(
            days=constants.NOTIFICATION_WEEKLY_SUMMARY_DAYS,
        )
        items: list[UpcomingObligation] = []
        for card in self.obligations_repository.credit_cards([user]):
            for (
                obligation
            ) in self.account_service.get_credit_card_grace_obligations(
                card,
                today=today,
            ):
                amount = Decimal(str(obligation.amount))
                if amount <= Decimal(0) or not (
                    today <= obligation.due_date <= horizon
                ):
                    continue
                items.append(
                    UpcomingObligation(
                        kind=Notification.Kind.CREDIT_CARD_GRACE,
                        label=card.name_account,
                        due_date=obligation.due_date,
                        amount=None if hide_amounts else amount,
                        currency='' if hide_amounts else obligation.currency,
                        action_url=_safe_action_url(
                            reverse('finance_account:list'),
                            hide_amounts=hide_amounts,
                        ),
                    ),
                )
        installments = build_loan_installments(
            self.obligations_repository.loan_schedules([user]),
            self.obligations_repository.loan_payments([user]),
            now=current,
            today=today,
        )
        for installment in installments:
            if installment.outstanding <= Decimal(0) or not (
                today <= installment.due_date <= horizon
            ):
                continue
            schedule = installment.schedule
            items.append(
                UpcomingObligation(
                    kind=Notification.Kind.LOAN_PAYMENT,
                    label=str(
                        _('Кредит №%(loan)s') % {'loan': schedule.loan_id},
                    ),
                    due_date=installment.due_date,
                    amount=None if hide_amounts else installment.outstanding,
                    currency=(
                        '' if hide_amounts else schedule.loan.account.currency
                    ),
                    action_url=_safe_action_url(
                        reverse('loan:list'),
                        hide_amounts=hide_amounts,
                    ),
                ),
            )
        items.extend(
            UpcomingObligation(
                kind=Notification.Kind.RECURRING_OPERATION,
                label=planned.recurring.name,
                due_date=planned.due_date,
                amount=None if hide_amounts else Decimal(str(planned.amount)),
                currency='' if hide_amounts else planned.snapshot_currency,
                action_url=_safe_action_url(
                    reverse('recurring:list'),
                    hide_amounts=hide_amounts,
                ),
            )
            for planned in (
                self.obligations_repository.expected_planned_operations(
                    [user],
                    due_from=today,
                    due_to=horizon,
                    operation_type=TransactionType.EXPENSE,
                )
            )
        )
        for term in self.obligations_repository.active_deposit_terms([user]):
            if term.opened_on > today:
                continue
            if not (today <= term.matures_on <= horizon):
                continue
            deposit = term.deposit
            items.append(
                UpcomingObligation(
                    kind=Notification.Kind.DEPOSIT_MATURITY,
                    label=deposit.name,
                    due_date=term.matures_on,
                    amount=(
                        None
                        if hide_amounts
                        else Decimal(str(deposit.account.balance))
                    ),
                    currency=('' if hide_amounts else deposit.account.currency),
                    action_url=_safe_action_url(
                        deposit.get_absolute_url(),
                        hide_amounts=hide_amounts,
                    ),
                ),
            )
        items.sort(key=lambda item: (item.due_date, item.kind, item.label))
        return tuple(items)

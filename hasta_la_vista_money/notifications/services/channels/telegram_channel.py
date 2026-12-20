from collections.abc import Sequence
from html import escape
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlsplit

from django.conf import settings
from django.urls import reverse
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationDeliveryLog,
    NotificationPreference,
)
from hasta_la_vista_money.notifications.obligation_messages import format_money
from hasta_la_vista_money.notifications.services.telegram_client import (
    TelegramBotAPIError,
    format_delivery_error,
)
from hasta_la_vista_money.notifications.types import DeliveryResult

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.protocols.telegram import (
        TelegramBotClientProtocol,
    )
    from hasta_la_vista_money.notifications.repositories.telegram_repository import (  # noqa: E501
        TelegramConnectionRepository,
    )
    from hasta_la_vista_money.notifications.types import (
        DailyDigestPayload,
        WeeklySummaryPayload,
    )
    from hasta_la_vista_money.users.models import User


def _bot_token() -> str:
    return str(getattr(settings, 'TELEGRAM_BOT_TOKEN', '') or '').strip()


def _https_base_url() -> str | None:
    base_url = str(getattr(settings, 'BASE_URL', '') or '').strip()
    if not base_url:
        return None
    try:
        parsed = urlsplit(base_url)
        _ = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() != 'https' or not parsed.hostname:
        return None
    return base_url if base_url.endswith('/') else f'{base_url}/'


def _https_absolute_url(path: str) -> str:
    base_url = _https_base_url()
    if not base_url or not path.startswith('/'):
        return ''
    return urljoin(base_url, path.lstrip('/'))


def _truncate_plain(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return '…'
    return f'{text[: limit - 1]}…'


def _join_html_lines(
    lines: Sequence[str],
    *,
    limit: int | None = None,
) -> str:
    max_len = limit or constants.TELEGRAM_MAX_MESSAGE_LENGTH
    suffix = '\n…'
    kept: list[str] = []
    used = 0
    truncated = False
    for line in lines:
        extra = len(line) if not kept else len(line) + 1
        if used + extra <= max_len:
            kept.append(line)
            used += extra
        else:
            truncated = True
            break
    if not truncated:
        return '\n'.join(kept)
    while kept and used + len(suffix) > max_len:
        removed = kept.pop()
        used -= len(removed) + (1 if kept else 0)
    if not kept:
        return '…'
    return f'{"\n".join(kept)}{suffix}'


class TelegramNotificationChannel:
    channel_name: str = NotificationDeliveryLog.Channel.TELEGRAM

    def __init__(
        self,
        *,
        connection_repository: 'TelegramConnectionRepository',
        bot_client: 'TelegramBotClientProtocol',
    ) -> None:
        self.connection_repository = connection_repository
        self.bot_client = bot_client

    def is_configured(self) -> bool:
        return bool(_bot_token())

    def is_enabled_for(
        self,
        user: 'User',
        preference: NotificationPreference,
    ) -> bool:
        if not preference.telegram_enabled:
            return False
        return self.connection_repository.get_active_by_user(user) is not None

    def _deliver(
        self,
        *,
        user: 'User',
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> DeliveryResult:
        if not self.is_configured():
            return DeliveryResult(
                status=NotificationDeliveryLog.Status.SKIPPED,
                error_message='telegram_not_configured',
            )
        connection = self.connection_repository.get_active_by_user(user)
        if connection is None or connection.chat_id is None:
            return DeliveryResult(
                status=NotificationDeliveryLog.Status.SKIPPED,
                error_message='telegram_not_connected',
            )
        chat_id = connection.chat_id
        try:
            self.bot_client.send_message(
                chat_id,
                text,
                reply_markup=reply_markup,
            )
        except TelegramBotAPIError as exc:
            if exc.is_permanent_blocked:
                self.connection_repository.deactivate_by_chat_id(chat_id)
            return DeliveryResult(
                status=NotificationDeliveryLog.Status.FAILED,
                error_message=format_delivery_error(exc),
                retry_after=exc.retry_after if exc.retryable else None,
            )
        return DeliveryResult(status=NotificationDeliveryLog.Status.SENT)

    def send_instant(
        self,
        user: 'User',
        preference: NotificationPreference,
        notification: Notification,
        *,
        text: str,
        action_url: str,
        hide_amounts: bool,
    ) -> DeliveryResult:
        del preference, hide_amounts
        max_len = constants.TELEGRAM_MAX_MESSAGE_LENGTH
        title_html = (
            f'<b>{escape(_truncate_plain(notification.title, 256))}</b>'
        )
        body_budget = max(max_len - len(title_html) - 1, 1)
        body_raw = text
        while True:
            body_html = escape(body_raw)
            if len(body_html) <= body_budget:
                break
            next_len = max(
                len(body_raw) - max(len(body_html) - body_budget, 1),
                1,
            )
            body_raw = _truncate_plain(body_raw, next_len)
        message = f'{title_html}\n{body_html}'
        rows: list[list[dict[str, str]]] = [
            [
                {
                    'text': str(_('Прочитано')),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_READ}'
                        f'{notification.pk}'
                    ),
                },
                {
                    'text': str(_('Отложить на завтра')),
                    'callback_data': (
                        f'{constants.TELEGRAM_CALLBACK_PREFIX_SNOOZE}'
                        f'{notification.pk}'
                    ),
                },
            ],
        ]
        open_url = _https_absolute_url(action_url)
        if open_url:
            rows.append([{'text': str(_('Открыть')), 'url': open_url}])
        return self._deliver(
            user=user,
            text=message,
            reply_markup={'inline_keyboard': rows},
        )

    def send_daily_digest(
        self,
        user: 'User',
        preference: NotificationPreference,
        digest: 'DailyDigestPayload',
    ) -> DeliveryResult:
        del preference
        date_str = digest.digest_date.strftime(constants.STATEMENT_DATE_FORMAT)
        lines: list[str] = [
            f'<b>{escape(str(_("Утренняя сводка")))} — {escape(date_str)}</b>',
        ]
        for group in digest.groups:
            lines.append(f'\n<b>{escape(group.label)}</b>')
            lines.extend(
                f'• <b>{escape(item.title)}</b>: {escape(item.text)}'
                for item in group.items
            )
        open_url = _https_absolute_url(reverse('notifications:list'))
        markup = (
            {
                'inline_keyboard': [
                    [{'text': str(_('Открыть')), 'url': open_url}],
                ],
            }
            if open_url
            else None
        )
        return self._deliver(
            user=user,
            text=_join_html_lines(lines),
            reply_markup=markup,
        )

    def send_weekly_summary(
        self,
        user: 'User',
        preference: NotificationPreference,
        summary: 'WeeklySummaryPayload',
    ) -> DeliveryResult:
        del preference
        lines: list[str] = [
            (
                f'<b>{escape(str(_("Еженедельный итог")))} '
                f'({escape(summary.period_key)})</b>'
            ),
        ]
        if not summary.hide_amounts and summary.currency_totals:
            lines.append('')
            for total in summary.currency_totals:
                expense = format_money(total.expense_total, total.currency)
                income = format_money(total.income_total, total.currency)
                lines.append(
                    escape(
                        str(
                            _('Доходы: %(income)s | Расходы: %(expense)s')
                            % {'income': income, 'expense': expense},
                        ),
                    ),
                )
        budget = summary.budget_status
        if budget.total_checked:
            lines.append(
                '\n'
                + escape(
                    str(
                        _(
                            'Бюджеты: превышено %(exceeded)s, '
                            'у лимита %(near)s из %(total)s',
                        )
                        % {
                            'exceeded': budget.exceeded_count,
                            'near': budget.near_limit_count,
                            'total': budget.total_checked,
                        },
                    ),
                ),
            )
        if summary.upcoming_obligations:
            lines.append(f'\n<b>{escape(str(_("Ближайшие платежи")))}</b>')
            for item in summary.upcoming_obligations:
                due_str = item.due_date.strftime(
                    constants.STATEMENT_DATE_FORMAT,
                )
                if not summary.hide_amounts and item.amount is not None:
                    amount_str = format_money(item.amount, item.currency)
                    lines.append(
                        f'• {escape(due_str)} — {escape(item.label)}: '
                        f'{escape(amount_str)}',
                    )
                else:
                    lines.append(f'• {escape(due_str)} — {escape(item.label)}')
        open_url = _https_absolute_url(reverse('notifications:list'))
        markup = (
            {
                'inline_keyboard': [
                    [{'text': str(_('Открыть')), 'url': open_url}],
                ],
            }
            if open_url
            else None
        )
        return self._deliver(
            user=user,
            text=_join_html_lines(lines),
            reply_markup=markup,
        )

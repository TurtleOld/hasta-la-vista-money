import smtplib
import socket
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlsplit

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationDeliveryLog,
    NotificationPreference,
)
from hasta_la_vista_money.notifications.obligation_messages import (
    format_money,
)
from hasta_la_vista_money.notifications.types import DeliveryResult

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.types import (
        DailyDigestPayload,
        WeeklySummaryPayload,
    )
    from hasta_la_vista_money.users.models import User


_RETRYABLE_SMTP_ERRORS = (
    ConnectionRefusedError,
    socket.gaierror,
    smtplib.SMTPConnectError,
    smtplib.SMTPAuthenticationError,
    smtplib.SMTPHeloError,
    smtplib.SMTPSenderRefused,
    smtplib.SMTPRecipientsRefused,
)


def _email_host() -> str:
    return str(getattr(settings, 'EMAIL_HOST', '') or '').strip()


def _valid_base_url() -> str | None:
    base_url = str(getattr(settings, 'BASE_URL', '') or '').strip()
    if not base_url:
        return None
    try:
        parsed = urlsplit(base_url)
        _ = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme.lower() not in constants.PASSWORD_RESET_URL_SCHEMES
        or not parsed.hostname
    ):
        return None
    return base_url if base_url.endswith('/') else f'{base_url}/'


def _absolute_url(base_url: str, path: str) -> str:
    clean_path = path.lstrip('/') if path.startswith('/') else ''
    return urljoin(base_url, clean_path)


def _from_email() -> str:
    return (
        str(getattr(settings, 'DEFAULT_FROM_EMAIL', '') or '').strip()
        or str(getattr(settings, 'EMAIL_HOST_USER', '') or '').strip()
        or constants.RESET_LINK_FROM_EMAIL_FALLBACK
    )


class EmailNotificationChannel:
    channel_name: str = NotificationDeliveryLog.Channel.EMAIL

    def is_configured(self) -> bool:
        return bool(_email_host() and _valid_base_url())

    def is_enabled_for(
        self,
        user: 'User',
        preference: NotificationPreference,
    ) -> bool:
        return bool(
            preference.email_enabled
            and (getattr(user, 'email', '') or '').strip(),
        )

    def _send_email(
        self,
        *,
        user: 'User',
        subject: str,
        template_prefix: str,
        context: Mapping[str, Any],
    ) -> DeliveryResult:
        base_url = _valid_base_url()
        recipient = (getattr(user, 'email', '') or '').strip()
        if not _email_host() or not base_url or not recipient:
            return DeliveryResult(
                status=NotificationDeliveryLog.Status.SKIPPED,
                error_message='email_not_configured_or_missing_recipient',
            )
        preferences_url = _absolute_url(
            base_url,
            f'{reverse("users:profile", args=[user.pk])}?tab=notifications',
        )
        full_context = {
            **context,
            'user': user,
            'notifications_url': _absolute_url(
                base_url,
                reverse('notifications:list'),
            ),
            'preferences_url': preferences_url,
        }
        text_body = render_to_string(f'{template_prefix}.txt', full_context)
        html_body = render_to_string(f'{template_prefix}.html', full_context)
        message = EmailMultiAlternatives(
            subject=subject,
            body=text_body,
            from_email=_from_email(),
            to=[recipient],
        )
        message.attach_alternative(html_body, 'text/html')
        try:
            message.send(fail_silently=False)
        except _RETRYABLE_SMTP_ERRORS as exc:
            return DeliveryResult(
                status=NotificationDeliveryLog.Status.FAILED,
                error_message=f'retryable: {exc}',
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
    ) -> 'DeliveryResult':
        del preference
        base_url = _valid_base_url() or ''
        subject = str(_('Срочное уведомление: %(title)s')) % {
            'title': notification.title,
        }
        return self._send_email(
            user=user,
            subject=subject,
            template_prefix='notifications/email/instant',
            context={
                'notification': notification,
                'text': text,
                'action_absolute_url': (
                    _absolute_url(base_url, action_url) if base_url else ''
                ),
                'hide_amounts': hide_amounts,
            },
        )

    def send_daily_digest(
        self,
        user: 'User',
        preference: NotificationPreference,
        digest: 'DailyDigestPayload',
    ) -> 'DeliveryResult':
        del preference
        base_url = _valid_base_url() or ''
        groups = [
            {
                'severity': group.severity,
                'label': group.label,
                'items': [
                    {
                        'title': item.title,
                        'text': item.text,
                        'action_label': item.action_label,
                        'action_absolute_url': (
                            _absolute_url(base_url, item.action_url)
                            if base_url
                            else ''
                        ),
                    }
                    for item in group.items
                ],
            }
            for group in digest.groups
        ]
        subject = str(_('Утренняя финансовая сводка за %(date)s')) % {
            'date': digest.digest_date.strftime(
                constants.STATEMENT_DATE_FORMAT,
            ),
        }
        return self._send_email(
            user=user,
            subject=subject,
            template_prefix='notifications/email/daily_digest',
            context={
                'digest': digest,
                'groups': groups,
            },
        )

    def send_weekly_summary(
        self,
        user: 'User',
        preference: NotificationPreference,
        summary: 'WeeklySummaryPayload',
    ) -> 'DeliveryResult':
        del preference
        base_url = _valid_base_url() or ''
        currency_totals = [
            {
                'currency': item.currency,
                'expense_display': format_money(
                    item.expense_total,
                    item.currency,
                ),
                'income_display': format_money(
                    item.income_total,
                    item.currency,
                ),
            }
            for item in summary.currency_totals
        ]
        obligations = [
            {
                'label': item.label,
                'due_date': item.due_date,
                'amount_display': (
                    format_money(item.amount, item.currency)
                    if item.amount is not None and not summary.hide_amounts
                    else ''
                ),
                'action_absolute_url': (
                    _absolute_url(base_url, item.action_url) if base_url else ''
                ),
            }
            for item in summary.upcoming_obligations
        ]
        subject = str(_('Еженедельный финансовый итог (%(period)s)')) % {
            'period': summary.period_key,
        }
        return self._send_email(
            user=user,
            subject=subject,
            template_prefix='notifications/email/weekly_summary',
            context={
                'summary': summary,
                'currency_totals': currency_totals,
                'obligations': obligations,
            },
        )

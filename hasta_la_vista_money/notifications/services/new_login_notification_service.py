"""Immediate in-app and Telegram alerts for new-device logins."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import urljoin

import structlog
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money.core.timezones import user_timezone
from hasta_la_vista_money.notifications.models import Notification
from hasta_la_vista_money.users.services.password_reset import valid_base_url

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.protocols import (
        FamilyTelegramChatServiceProtocol,
        NotificationServiceProtocol,
    )
    from hasta_la_vista_money.notifications.services.channels.telegram_new_login_channel import (  # noqa: E501
        TelegramNewLoginChannel,
    )
    from hasta_la_vista_money.users.models import User, UserSession

logger = structlog.get_logger(__name__)


def _format_time(user: User, moment: datetime) -> str:
    value = (
        moment if not timezone.is_naive(moment) else moment.replace(tzinfo=UTC)
    )
    return value.astimezone(user_timezone(user)).strftime('%d.%m.%Y %H:%M')


def _sessions_url() -> str | None:
    base_url = valid_base_url()
    if base_url is None:
        return None
    path = reverse('users:sessions')
    return urljoin(f'{base_url.rstrip("/")}/', path.lstrip('/'))


def _device_label(session: UserSession) -> str:
    return session.device_label or str(_('Неизвестное устройство'))


def _channel_label(session: UserSession) -> str:
    return str(session.get_channel_display())


def _ip_label(session: UserSession) -> str:
    return session.ip_address or '—'


def _member_display(user: User) -> str:
    full_name = user.get_full_name().strip()
    if full_name:
        return f'{full_name} ({user.username})'
    return user.username


class NewLoginNotificationService:
    """Creates in-app alerts and sends immediate Telegram notifications."""

    def __init__(
        self,
        *,
        notification_service: NotificationServiceProtocol,
        personal_channel: TelegramNewLoginChannel,
        family_chat_service: FamilyTelegramChatServiceProtocol,
    ) -> None:
        self._notification_service = notification_service
        self._personal_channel = personal_channel
        self._family_chat_service = family_chat_service

    def notify_new_login(
        self,
        user: User,
        session: UserSession,
    ) -> Notification:
        device = _device_label(session)
        channel = _channel_label(session)
        ip_address = _ip_label(session)
        moment = _format_time(user, session.created_at)
        message = str(
            _(
                'Новый вход в аккаунт: %(device)s, канал %(channel)s, '
                'IP %(ip)s, %(time)s.',
            ),
        ) % {
            'device': device,
            'channel': channel,
            'ip': ip_address,
            'time': moment,
        }
        notification = self._notification_service.upsert_notification(
            user=user,
            kind=Notification.Kind.NEW_LOGIN,
            severity=Notification.Severity.WARNING,
            dedup_key=f'new_login:{session.sid}',
            title=str(_('Новый вход в аккаунт')),
            message=message,
            masked_message=message,
            action_url=reverse('users:sessions'),
            action_label=str(_('Активные сессии')),
            payload={'session_sid': str(session.sid)},
        )
        transaction.on_commit(
            lambda: self._send_personal(
                user=user,
                session=session,
                device=device,
                channel=channel,
                ip_address=ip_address,
                moment=moment,
            ),
        )
        transaction.on_commit(
            lambda: self._send_family(
                user=user,
                session=session,
                device=device,
                channel=channel,
                ip_address=ip_address,
                moment=moment,
            ),
        )
        return notification

    def _send_personal(
        self,
        *,
        user: User,
        session: UserSession,
        device: str,
        channel: str,
        ip_address: str,
        moment: str,
    ) -> None:
        lines = [
            str(_('Новый вход в аккаунт')),
            '',
            str(_('Устройство: %(device)s')) % {'device': device},
            str(_('Канал: %(channel)s')) % {'channel': channel},
            str(_('IP: %(ip)s')) % {'ip': ip_address},
            str(_('Время: %(time)s')) % {'time': moment},
        ]
        sessions_url = _sessions_url()
        if sessions_url is not None:
            lines.extend(
                [
                    '',
                    str(
                        _(
                            'Если это были не вы, завершите сессию в разделе '
                            '«Активные сессии»:',
                        ),
                    ),
                    sessions_url,
                ],
            )
        try:
            self._personal_channel.send_message(
                user=user,
                text='\n'.join(lines),
                reply_markup=None,
            )
        except Exception:
            logger.exception(
                'new_login_telegram_failed',
                user_id=user.pk,
                sid=str(session.sid),
            )

    def _send_family(
        self,
        *,
        user: User,
        session: UserSession,
        device: str,
        channel: str,
        ip_address: str,
        moment: str,
    ) -> None:
        lines = [
            str(_('Новый вход в аккаунт участника семьи')),
            '',
            str(_('Член семьи: %(member)s'))
            % {'member': _member_display(user)},
            str(_('Устройство: %(device)s')) % {'device': device},
            str(_('Канал: %(channel)s')) % {'channel': channel},
            str(_('IP: %(ip)s')) % {'ip': ip_address},
            str(_('Время: %(time)s')) % {'time': moment},
        ]
        try:
            self._family_chat_service.send_new_login_alerts(
                user,
                text='\n'.join(lines),
                dedup_key=f'new_login:{session.sid}',
            )
        except Exception:
            logger.exception(
                'new_login_family_telegram_failed',
                user_id=user.pk,
                sid=str(session.sid),
            )

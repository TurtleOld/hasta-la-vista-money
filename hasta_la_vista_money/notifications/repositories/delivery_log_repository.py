from datetime import datetime
from typing import TYPE_CHECKING

from django.db import IntegrityError, transaction

from hasta_la_vista_money.notifications.models import (
    Notification,
    NotificationDeliveryLog,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


class NotificationDeliveryLogRepository:
    def _claim(
        self,
        *,
        user: 'User',
        notification: Notification | None,
        channel: str,
        delivery_kind: str,
        period_key: str,
    ) -> NotificationDeliveryLog | None:
        try:
            with transaction.atomic():
                log, created = NotificationDeliveryLog.objects.get_or_create(
                    user=user,
                    notification=notification,
                    channel=channel,
                    delivery_kind=delivery_kind,
                    period_key=period_key,
                    defaults={
                        'status': NotificationDeliveryLog.Status.PENDING,
                    },
                )
                if created:
                    return log
                locked = (
                    NotificationDeliveryLog.objects.select_for_update(
                        of=('self',),
                    )
                    .order_by('pk')
                    .get(pk=log.pk)
                )
                if locked.status == NotificationDeliveryLog.Status.FAILED and (
                    locked.error_message.startswith('retryable:')
                ):
                    locked.status = NotificationDeliveryLog.Status.PENDING
                    locked.error_message = ''
                    locked.save(
                        update_fields=[
                            'status',
                            'error_message',
                            'updated_at',
                        ],
                    )
                    return locked
                return None
        except IntegrityError:
            return None

    def claim_instant(
        self,
        user: 'User',
        notification: Notification,
        channel: str,
    ) -> NotificationDeliveryLog | None:
        return self._claim(
            user=user,
            notification=notification,
            channel=channel,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
            period_key='',
        )

    def claim_period(
        self,
        user: 'User',
        channel: str,
        delivery_kind: str,
        period_key: str,
    ) -> NotificationDeliveryLog | None:
        return self._claim(
            user=user,
            notification=None,
            channel=channel,
            delivery_kind=delivery_kind,
            period_key=period_key,
        )

    def mark_finished(
        self,
        log_id: int,
        *,
        status: str,
        error_message: str = '',
        sent_at: datetime | None = None,
    ) -> None:
        with transaction.atomic():
            log = (
                NotificationDeliveryLog.objects.select_for_update(
                    of=('self',),
                )
                .order_by('pk')
                .get(pk=log_id)
            )
            log.status = status
            log.error_message = error_message
            log.sent_at = sent_at
            log.save(
                update_fields=[
                    'status',
                    'error_message',
                    'sent_at',
                    'updated_at',
                ],
            )

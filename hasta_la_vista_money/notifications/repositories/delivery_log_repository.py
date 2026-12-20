from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from hasta_la_vista_money import constants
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
        now: datetime | None = None,
        retry_only: bool = False,
    ) -> NotificationDeliveryLog | None:
        current = now if now is not None else timezone.now()
        try:
            with transaction.atomic():
                if retry_only:
                    locked = (
                        NotificationDeliveryLog.objects.select_for_update(
                            of=('self',),
                        )
                        .order_by('pk')
                        .filter(
                            user=user,
                            notification=notification,
                            channel=channel,
                            delivery_kind=delivery_kind,
                            period_key=period_key,
                        )
                        .first()
                    )
                    if locked is None:
                        return None
                else:
                    (
                        log,
                        created,
                    ) = NotificationDeliveryLog.objects.get_or_create(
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
                    if (
                        delivery_kind
                        != NotificationDeliveryLog.DeliveryKind.INSTANT
                    ):
                        return None
                    locked = (
                        NotificationDeliveryLog.objects.select_for_update(
                            of=('self',),
                        )
                        .order_by('pk')
                        .get(pk=log.pk)
                    )
                retry_due = (
                    locked.next_retry_at is None
                    or locked.next_retry_at <= current
                )
                if (
                    locked.status == NotificationDeliveryLog.Status.FAILED
                    and locked.error_message.startswith('retryable:')
                    and retry_due
                ):
                    locked.status = NotificationDeliveryLog.Status.PENDING
                    locked.error_message = ''
                    locked.next_retry_at = None
                    locked.save(
                        update_fields=[
                            'status',
                            'error_message',
                            'next_retry_at',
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
        *,
        now: datetime | None = None,
    ) -> NotificationDeliveryLog | None:
        return self._claim(
            user=user,
            notification=notification,
            channel=channel,
            delivery_kind=NotificationDeliveryLog.DeliveryKind.INSTANT,
            period_key=f'occ:{notification.occurrence_version}',
            now=now,
        )

    def fail_stale_pending(
        self,
        *,
        user: 'User | None' = None,
        now: datetime | None = None,
        lease_minutes: int | None = None,
    ) -> int:
        current = now if now is not None else timezone.now()
        minutes = (
            lease_minutes
            if lease_minutes is not None
            else constants.NOTIFICATION_DELIVERY_PENDING_LEASE_MINUTES
        )
        cutoff = current - timedelta(minutes=minutes)
        queryset = NotificationDeliveryLog.objects.filter(
            status=NotificationDeliveryLog.Status.PENDING,
            updated_at__lt=cutoff,
        )
        if user is not None:
            queryset = queryset.filter(user=user)
        return queryset.update(
            status=NotificationDeliveryLog.Status.FAILED,
            error_message=constants.NOTIFICATION_STALE_PENDING_ERROR,
            next_retry_at=None,
            updated_at=current,
        )

    def claim_period(
        self,
        user: 'User',
        channel: str,
        delivery_kind: str,
        period_key: str,
        *,
        now: datetime | None = None,
        retry_only: bool = False,
    ) -> NotificationDeliveryLog | None:
        return self._claim(
            user=user,
            notification=None,
            channel=channel,
            delivery_kind=delivery_kind,
            period_key=period_key,
            now=now,
            retry_only=retry_only,
        )

    def due_period_retries(
        self,
        user: 'User',
        delivery_kind: str,
        *,
        now: datetime | None = None,
    ) -> list[tuple[str, str, datetime]]:
        current = now if now is not None else timezone.now()
        rows = (
            NotificationDeliveryLog.objects.filter(
                user=user,
                notification__isnull=True,
                delivery_kind=delivery_kind,
                status=NotificationDeliveryLog.Status.FAILED,
                error_message__startswith='retryable:',
            )
            .filter(
                Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=current),
            )
            .order_by('period_key', 'channel', 'pk')
            .values_list('channel', 'period_key', 'created_at')
        )
        return list(rows)

    def mark_finished(
        self,
        log_id: int,
        *,
        status: str,
        error_message: str = '',
        sent_at: datetime | None = None,
        next_retry_at: datetime | None = None,
    ) -> bool:
        updated = NotificationDeliveryLog.objects.filter(
            pk=log_id,
            status=NotificationDeliveryLog.Status.PENDING,
        ).update(
            status=status,
            error_message=error_message,
            sent_at=sent_at,
            next_retry_at=next_retry_at,
            updated_at=timezone.now(),
        )
        return updated > 0

    def release_pending(self, log_id: int) -> bool:
        deleted, _ = NotificationDeliveryLog.objects.filter(
            pk=log_id,
            status=NotificationDeliveryLog.Status.PENDING,
        ).delete()
        return deleted > 0

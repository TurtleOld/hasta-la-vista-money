from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.models import Notification
from hasta_la_vista_money.notifications.types import RuleNotification

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.models import (
        NotificationPreference,
    )
    from hasta_la_vista_money.notifications.repositories.receipt_errors_repository import (  # noqa: E501
        ReceiptErrorsRuleRepository,
    )
    from hasta_la_vista_money.users.models import User


class ReceiptErrorRule:
    kind = Notification.Kind.RECEIPT_ERROR
    preference_flag = 'notify_receipts'
    aggregates_owners = False
    family_enabled = False

    def __init__(
        self,
        receipt_errors_repository: 'ReceiptErrorsRuleRepository',
    ) -> None:
        self.receipt_errors_repository = receipt_errors_repository

    def evaluate(
        self,
        owners: Sequence['User'],
        preference: 'NotificationPreference',
        today: date,
        *,
        now: datetime | None = None,
        is_family: bool = False,
    ) -> list[RuleNotification]:
        del preference, today, is_family
        current = now or timezone.now()
        since = current - timedelta(days=constants.RECEIPT_ERROR_WINDOW_DAYS)
        logs = list(
            self.receipt_errors_repository.recent_failed_logs(
                owners,
                since=since,
                until=current,
            ),
        )
        keys = {log.fiscal_key for log in logs if log.fiscal_key}
        closed = self.receipt_errors_repository.receipt_fiscal_keys(
            owners,
            keys,
        )
        notifications: list[RuleNotification] = []
        for log in logs:
            if log.fiscal_key and (log.user_id, log.fiscal_key) in closed:
                continue
            reason = log.error_message.strip()
            if not reason and log.error_code:
                reason = str(log.get_error_code_display())
            if not reason:
                reason = str(_('Неизвестная ошибка'))
            notifications.append(
                RuleNotification(
                    owner=log.user,
                    kind=self.kind,
                    severity=Notification.Severity.DANGER,
                    dedup_key=f'{self.kind}:{log.pk}',
                    title=str(_('Ошибка чека')),
                    message=_(
                        'Не удалось обработать чек: %(reason)s.',
                    )
                    % {'reason': reason},
                    masked_message=_(
                        'Не удалось обработать чек. Проверьте журнал '
                        'обработки.',
                    ),
                    action_url=reverse('receipts:list'),
                    action_label=str(_('Открыть журнал чеков')),
                    currency=log.account.currency,
                    payload={
                        'log_id': log.pk,
                        'account_id': log.account_id,
                        'fiscal_key': log.fiscal_key or '',
                        'error_code': log.error_code,
                        'is_critical': True,
                    },
                    is_critical=True,
                ),
            )
        return notifications

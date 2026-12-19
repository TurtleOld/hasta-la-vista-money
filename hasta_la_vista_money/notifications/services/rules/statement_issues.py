from collections.abc import Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.timezones import local_date
from hasta_la_vista_money.notifications.models import Notification
from hasta_la_vista_money.notifications.obligation_messages import (
    format_money,
)
from hasta_la_vista_money.notifications.types import RuleNotification
from hasta_la_vista_money.users.models import BankStatementUpload

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.models import (
        NotificationPreference,
    )
    from hasta_la_vista_money.notifications.repositories.statement_issues_repository import (  # noqa: E501
        StatementIssueRuleRepository,
    )
    from hasta_la_vista_money.users.models import (
        BankStatementRow,
        User,
    )
    from hasta_la_vista_money.users.protocols.services import (
        AccountingControlServiceProtocol,
    )


class StatementIssueRule:
    kind = Notification.Kind.STATEMENT_ISSUE
    preference_flag = 'notify_statements'
    aggregates_owners = False
    family_enabled = False

    def __init__(
        self,
        statements_repository: 'StatementIssueRuleRepository',
        accounting_control_service: 'AccountingControlServiceProtocol',
    ) -> None:
        self.statements_repository = statements_repository
        self.accounting_control_service = accounting_control_service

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
        uploads = list(self.statements_repository.uploads(owners))
        upload_ids = [upload.pk for upload in uploads]
        counts = self.statements_repository.row_counts(upload_ids)
        control_cache: dict[
            tuple[int, date, date],
            dict[int, tuple[bool, Decimal | None, str]],
        ] = {}
        notifications: list[RuleNotification] = []
        for upload in uploads:
            account = upload.account
            upload_counts = counts.get(
                upload.pk,
                {
                    'awaiting_markup': 0,
                    'pending': 0,
                    'needs_transfer': 0,
                },
            )
            owner_day = local_date(upload.user, current)
            period_start, period_end = self._upload_period(
                upload,
                owner_day,
            )
            control_url = self._control_url(
                account.pk,
                period_start,
                period_end,
            )
            if upload.status == BankStatementUpload.Status.FAILED:
                notifications.append(
                    self._failed_candidate(
                        upload,
                        account.pk,
                        control_url,
                    ),
                )
                continue
            open_rows = sum(upload_counts.values())
            expired_at = current + timedelta(
                days=constants.STATEMENT_EXPIRY_WARNING_DAYS,
            )
            if (
                upload.expires_at <= expired_at
                and upload.retention_cleaned_at is None
                and open_rows > 0
            ):
                notifications.append(
                    self._expiry_candidate(
                        upload,
                        open_rows,
                        upload_counts['awaiting_markup'],
                    ),
                )
            if (
                upload.balance_result
                == BankStatementUpload.BalanceResult.DISCREPANCY
            ):
                key = (account.pk, period_start, period_end)
                if key not in control_cache:
                    summary = self.accounting_control_service.build(
                        account,
                        period_start,
                        period_end,
                    )
                    control_cache[key] = {
                        check.upload.pk: (
                            bool(check.blocks_final_reconciliation),
                            check.discrepancy,
                            (
                                check.currency
                                or check.upload.balance_currency
                                or account.currency
                            ),
                        )
                        for check in summary.balance_checks
                    }
                state_info = control_cache[key].get(upload.pk)
                if state_info is None:
                    continue
                blocks, discrepancy, currency = state_info
                if blocks:
                    notifications.append(
                        self._discrepancy_candidate(
                            upload,
                            discrepancy,
                            currency,
                            control_url,
                        ),
                    )
        for row in self.statements_repository.pending_repayment_rows(
            owners,
        ):
            decision_moment = row.decided_at or row.created_at
            owner_day = local_date(row.upload.user, current)
            decision_day = local_date(row.upload.user, decision_moment)
            if (
                owner_day - decision_day
            ).days <= constants.STATEMENT_REPAYMENT_OVERDUE_DAYS:
                continue
            notifications.append(
                self._repayment_candidate(row, decision_day),
            )
        return notifications

    @staticmethod
    def _upload_period(
        upload: 'BankStatementUpload',
        owner_day: date,
    ) -> tuple[date, date]:
        start = (
            upload.statement_period_from
            or upload.balance_bank_date
            or owner_day
        )
        end = (
            upload.statement_period_to or upload.balance_bank_date or owner_day
        )
        if end < start:
            return end, start
        return start, end

    @staticmethod
    def _control_url(
        account_id: int,
        period_start: date,
        period_end: date,
    ) -> str:
        query = urlencode(
            {
                'account': account_id,
                'period_start': period_start.isoformat(),
                'period_end': period_end.isoformat(),
            },
        )
        return f'{reverse("finance_account:accounting_control")}?{query}'

    def _failed_candidate(
        self,
        upload: 'BankStatementUpload',
        account_id: int,
        control_url: str,
    ) -> RuleNotification:
        account_name = upload.account.name_account
        reason = upload.error_message.strip() or str(
            _('Не удалось обработать выписку.'),
        )
        return RuleNotification(
            owner=upload.user,
            kind=self.kind,
            severity=Notification.Severity.DANGER,
            dedup_key=f'{self.kind}:failed:{upload.pk}',
            title=str(_('Проблема выписки')),
            message=_(
                'Ошибка обработки выписки по счёту «%(account)s»: %(reason)s.',
            )
            % {'account': account_name, 'reason': reason},
            masked_message=_(
                'Ошибка обработки выписки по счёту «%(account)s».',
            )
            % {'account': account_name},
            action_url=control_url,
            action_label=str(_('Открыть контроль учёта')),
            currency=upload.account.currency,
            payload={
                'upload_id': upload.pk,
                'account_id': account_id,
                'issue': 'failed',
                'is_critical': True,
            },
            is_critical=True,
        )

    def _expiry_candidate(
        self,
        upload: 'BankStatementUpload',
        open_rows: int,
        awaiting_markup: int,
    ) -> RuleNotification:
        account_name = upload.account.name_account
        if awaiting_markup > 0:
            action_url = reverse(
                'finance_account:bank_statement_markup',
                args=[upload.pk],
            )
            action_label = str(_('Разобрать разметку'))
        else:
            action_url = reverse(
                'finance_account:bank_statement_reconciliation',
                args=[upload.pk],
            )
            action_label = str(_('Сверить выписку'))
        return RuleNotification(
            owner=upload.user,
            kind=self.kind,
            severity=Notification.Severity.DANGER,
            dedup_key=f'{self.kind}:expiry:{upload.pk}',
            title=str(_('Проблема выписки')),
            message=_(
                'Срок хранения выписки по счёту «%(account)s» подходит к '
                'концу: не разобрано строк — %(count)s.',
            )
            % {'account': account_name, 'count': open_rows},
            masked_message=_(
                'Срок хранения выписки по счёту «%(account)s» подходит к '
                'концу.',
            )
            % {'account': account_name},
            action_url=action_url,
            action_label=action_label,
            currency=upload.account.currency,
            payload={
                'upload_id': upload.pk,
                'account_id': upload.account.pk,
                'issue': 'expiry',
                'open_rows': open_rows,
                'is_critical': True,
            },
            is_critical=True,
        )

    def _discrepancy_candidate(
        self,
        upload: 'BankStatementUpload',
        discrepancy: Decimal | None,
        currency: str,
        control_url: str,
    ) -> RuleNotification:
        account_name = upload.account.name_account
        if discrepancy is not None:
            amount = format_money(abs(discrepancy), currency)
            message = _(
                'Расхождение остатка по счёту «%(account)s»: %(amount)s. '
                'Объясните или перепроверьте.',
            ) % {'account': account_name, 'amount': amount}
        else:
            message = _(
                'Расхождение остатка по счёту «%(account)s» не объяснено.',
            ) % {'account': account_name}
        return RuleNotification(
            owner=upload.user,
            kind=self.kind,
            severity=Notification.Severity.WARNING,
            dedup_key=f'{self.kind}:discrepancy:{upload.pk}',
            title=str(_('Проблема выписки')),
            message=message,
            masked_message=_(
                'Расхождение остатка по счёту «%(account)s» не объяснено.',
            )
            % {'account': account_name},
            action_url=control_url,
            action_label=str(_('Открыть контроль учёта')),
            currency=currency,
            payload={
                'upload_id': upload.pk,
                'account_id': upload.account.pk,
                'issue': 'discrepancy',
                'discrepancy': (
                    str(discrepancy) if discrepancy is not None else ''
                ),
                'currency': currency,
                'is_critical': False,
            },
            is_critical=False,
        )

    def _repayment_candidate(
        self,
        row_obj: 'BankStatementRow',
        moment_day: date,
    ) -> RuleNotification:
        upload = row_obj.upload
        account = upload.account
        amount = row_obj.amount or Decimal(0)
        money = format_money(amount, account.currency)
        account_name = account.name_account
        return RuleNotification(
            owner=upload.user,
            kind=self.kind,
            severity=Notification.Severity.WARNING,
            dedup_key=f'{self.kind}:repayment:{row_obj.pk}',
            title=str(_('Проблема выписки')),
            message=_(
                'Непроведённое погашение кредитной карты «%(account)s» на '
                '%(amount)s ждёт перевода с %(date)s.',
            )
            % {
                'account': account_name,
                'amount': money,
                'date': moment_day.strftime(constants.STATEMENT_DATE_FORMAT),
            },
            masked_message=_(
                'Непроведённое погашение кредитной карты «%(account)s» ждёт '
                'перевода.',
            )
            % {'account': account_name},
            action_url=reverse('finance_account:list'),
            action_label=str(_('Открыть счёт')),
            currency=account.currency,
            payload={
                'upload_id': upload.pk,
                'row_id': row_obj.pk,
                'account_id': account.pk,
                'issue': 'repayment',
                'amount': str(amount),
                'currency': account.currency,
                'is_critical': False,
            },
            is_critical=False,
        )

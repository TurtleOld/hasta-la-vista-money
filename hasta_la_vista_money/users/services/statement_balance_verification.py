"""Verify a bank statement balance against the shared balance history.

The check compares the statement closing balance with
``BalanceHistoryService.balance_at`` only when the parser supplied a
confirmed currency and a confirmed moment semantics. A bank date without
confirmed closing semantics stays a date; no exact moment, currency or
zero is inferred. Explanations are controlled codes with an actor and an
audit entry; they never change money or make the balances equal.
"""

from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.finance_account.services.protocols import (
    BalanceHistoryServiceProtocol,
)
from hasta_la_vista_money.system.models import AuditLog, AuditOperationKind
from hasta_la_vista_money.system.services.audit_context import (
    audit_operation,
    current_operation_id,
    current_operation_kind,
)
from hasta_la_vista_money.users.models import BankStatementUpload
from hasta_la_vista_money.users.services.statement_completion import (
    has_open_rows,
    is_empty_parse,
)

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User

COMPLETE = 'complete'
INCOMPLETE = 'incomplete'

EXPLANATION_COMPLETENESS: dict[str, str] = {
    BankStatementUpload.ExplanationCode.BANK_POSTING_DATE_DIFFERENCE: COMPLETE,
    BankStatementUpload.ExplanationCode.CONSCIOUS_INCOMPLETE_ACCOUNTING: (
        INCOMPLETE
    ),
}

_CONFIRMED_SEMANTICS = {
    BankStatementUpload.BalanceType.EXACT_MOMENT,
    BankStatementUpload.BalanceType.CLOSING_DAY,
}

_FINISHED_STATUSES: Final = frozenset(
    {
        BankStatementUpload.Status.AWAITING_CONFIRMATION,
        BankStatementUpload.Status.COMPLETED,
        BankStatementUpload.Status.COMPLETED_WITH_UNRESOLVED,
    },
)


@dataclass(frozen=True)
class BalanceVerificationState:
    """One verified statement balance, independent of other measurements."""

    upload: BankStatementUpload
    checked: bool
    actual: bool
    result: str
    reason: str
    label: str
    detail: str
    moment: datetime | None
    type_label: str
    currency: str
    bank_balance: Decimal | None
    ledger_balance: Decimal | None
    discrepancy: Decimal | None
    has_amounts: bool
    can_explain: bool
    explanation_code: str
    explanation_label: str
    completeness: str
    explained_by: 'User | None'
    explained_at: datetime | None
    blocks_final_reconciliation: bool
    data_note: str = ''


class StatementBalanceVerificationService:
    """Compare statement balances and apply controlled explanations."""

    def __init__(
        self,
        balance_history_service: BalanceHistoryServiceProtocol,
    ) -> None:
        """Initialise the service with the shared balance history facade.

        Args:
            balance_history_service: Shared reconstruction of past balances.
        """
        self._balance_history_service = balance_history_service

    @staticmethod
    def _comparison_moment(
        upload: BankStatementUpload,
    ) -> datetime | None:
        """Return a comparison moment only from confirmed bank metadata.

        ``closing_day`` uses the bank's calendar day at end-of-day because
        the parser confirmed that meaning; the moment itself is not stored
        and is not invented for unknown semantics.
        """
        if upload.balance_type == BankStatementUpload.BalanceType.EXACT_MOMENT:
            return upload.balance_moment
        if (
            upload.balance_type == BankStatementUpload.BalanceType.CLOSING_DAY
            and upload.balance_bank_date is not None
        ):
            return timezone.make_aware(
                datetime.combine(upload.balance_bank_date, time.max),
            )
        return None

    @classmethod
    def _comparison_reason(
        cls,
        upload: BankStatementUpload,
        account: Account,
    ) -> str:
        """Return why the closing balance cannot be compared now."""
        checks = (
            (
                has_open_rows(upload),
                BankStatementUpload.BalanceReason.UNRESOLVED_ROWS,
            ),
            (
                upload.statement_closing_balance is None,
                BankStatementUpload.BalanceReason.MISSING_BALANCE,
            ),
            (
                not upload.balance_currency,
                BankStatementUpload.BalanceReason.MISSING_CURRENCY,
            ),
            (
                upload.balance_currency != account.currency,
                BankStatementUpload.BalanceReason.CURRENCY_MISMATCH,
            ),
            (
                upload.balance_type not in _CONFIRMED_SEMANTICS,
                BankStatementUpload.BalanceReason.MISSING_SEMANTICS,
            ),
            (
                cls._comparison_moment(upload) is None,
                BankStatementUpload.BalanceReason.MISSING_MOMENT,
            ),
        )
        for failed, reason in checks:
            if failed:
                return reason
        return ''

    def verify_completed(self, upload: BankStatementUpload) -> None:
        """Check a completed upload with a reported closing balance."""
        if (
            upload.status == BankStatementUpload.Status.COMPLETED
            and upload.statement_closing_balance is not None
        ):
            self.verify(upload)

    def verify(
        self,
        upload: BankStatementUpload,
        *,
        strict: bool = False,
    ) -> BankStatementUpload:
        """Recompute and store the balance result for one upload.

        A failed comparison keeps the last proven result and its amounts,
        marks it stale and records why it cannot be confirmed now. Only an
        upload without a proven result becomes ``NOT_CHECKED`` with no
        amounts. The account currency is never copied into the statement
        currency.

        Args:
            upload: Statement upload whose closing balance is checked.
            strict: Raise ``ValidationError`` when bank data was cleaned.

        Returns:
            The refreshed upload with its stored verification.
        """
        with transaction.atomic():
            upload = (
                BankStatementUpload.objects.select_for_update(of=('self',))
                .select_related('balance_explained_by')
                .get(pk=upload.pk)
            )
            if upload.retention_cleaned_at is not None:
                if strict:
                    raise ValidationError(
                        _(
                            'Банковские данные очищены: проверка недоступна.',
                        ),
                    )
                return upload
            account = Account.objects.select_for_update().get(
                pk=upload.account_id,
            )
            upload.account = account
            return self._verify_locked(upload, account)

    def _verify_locked(
        self,
        upload: BankStatementUpload,
        account: Account,
    ) -> BankStatementUpload:
        """Compute and store a result while upload and account are locked."""
        now = timezone.now()
        closing = upload.statement_closing_balance
        currency = upload.balance_currency
        moment = self._comparison_moment(upload)
        reason = self._comparison_reason(upload, account)
        explanation_code = upload.balance_explanation_code
        explained_at = upload.balance_explained_at
        explained_by = upload.balance_explained_by
        if reason:
            # An impossible comparison is not evidence that a proven result
            # vanished: keep the snapshot, mark it stale and record the cause.
            result = upload.balance_result
            proven = result != BankStatementUpload.BalanceResult.NOT_CHECKED
            ledger = upload.account_balance_after if proven else None
            discrepancy = upload.balance_discrepancy if proven else None
            explanation_code = upload.balance_explanation_code if proven else ''
            explained_at = upload.balance_explained_at if proven else None
            explained_by = upload.balance_explained_by if proven else None
        elif closing is not None and currency and moment is not None:
            ledger = self._balance_history_service.balance_at(
                account,
                moment,
            )
            discrepancy = closing - ledger
            result = (
                BankStatementUpload.BalanceResult.MATCHED
                if discrepancy == Decimal(0)
                else BankStatementUpload.BalanceResult.DISCREPANCY
            )
            if (
                result != BankStatementUpload.BalanceResult.DISCREPANCY
                or discrepancy != upload.balance_discrepancy
            ):
                explanation_code = ''
                explained_at = None
                explained_by = None
        else:
            result = BankStatementUpload.BalanceResult.NOT_CHECKED
            ledger = None
            discrepancy = None
            explanation_code = ''
            explained_at = None
            explained_by = None

        checked_at = (
            upload.balance_checked_at
            if reason
            and upload.balance_result
            != BankStatementUpload.BalanceResult.NOT_CHECKED
            else now
        )
        actual = (
            not reason
            and result != BankStatementUpload.BalanceResult.NOT_CHECKED
        )
        BankStatementUpload.objects.filter(pk=upload.pk).update(
            balance_result=result,
            # A failed recheck keeps the date of the last confirmed
            # comparison instead of the time of the failed attempt.
            balance_checked_at=checked_at,
            balance_is_actual=actual,
            balance_reason=reason,
            account_balance_after=ledger,
            balance_discrepancy=discrepancy,
            balance_explanation_code=explanation_code,
            balance_explained_at=explained_at,
            balance_explained_by=explained_by,
        )
        upload.balance_result = result
        upload.balance_checked_at = checked_at
        upload.balance_is_actual = actual
        upload.balance_reason = reason
        upload.account_balance_after = ledger
        upload.balance_discrepancy = discrepancy
        upload.balance_explanation_code = explanation_code
        upload.balance_explained_at = explained_at
        upload.balance_explained_by = explained_by
        return upload

    def inspect_actuality(
        self,
        upload: BankStatementUpload,
    ) -> BankStatementUpload:
        """Evaluate staleness in memory without writing or locking.

        Used on GET views so inspecting accounting control never opens a
        write transaction or contends for the account lock.
        """
        if not upload.balance_is_actual:
            return upload
        reason = self._stale_reason(upload, upload.account)
        if reason:
            upload.balance_is_actual = False
            upload.balance_reason = reason
        return upload

    def refresh_actuality(
        self,
        upload: BankStatementUpload,
    ) -> BankStatementUpload:
        """Mark a stored result stale if money, date or currency changed.

        The comparison is recomputed through the shared balance history
        facade, so a category-only edit leaves the result actual.

        Args:
            upload: Statement upload to inspect.

        Returns:
            The upload, refreshed after any staleness update.
        """
        if not upload.balance_is_actual:
            return upload
        # A read never locks the account or the upload: the write
        # transaction starts only when the stored result is really stale.
        reason = self._stale_reason(upload, upload.account)
        if not reason:
            return upload
        with transaction.atomic():
            upload = (
                BankStatementUpload.objects.select_for_update(of=('self',))
                .select_related('account', 'balance_explained_by')
                .get(pk=upload.pk)
            )
            if not upload.balance_is_actual:
                return upload
            account = Account.objects.select_for_update().get(
                pk=upload.account_id,
            )
            upload.account = account
            reason = self._stale_reason(upload, account)
            if reason:
                BankStatementUpload.objects.filter(pk=upload.pk).update(
                    balance_is_actual=False,
                    balance_reason=reason,
                )
                upload.balance_is_actual = False
                upload.balance_reason = reason
            return upload

    def _stale_reason(
        self,
        upload: BankStatementUpload,
        account: Account,
    ) -> str:
        """Return why a stored actual result is no longer current."""
        if (
            upload.balance_result
            == BankStatementUpload.BalanceResult.NOT_CHECKED
            or not upload.balance_currency
            or upload.balance_type not in _CONFIRMED_SEMANTICS
            or upload.account_balance_after is None
        ):
            return ''
        moment = self._comparison_moment(upload)
        if moment is None:
            return ''
        if upload.balance_currency != account.currency:
            return BankStatementUpload.BalanceReason.CURRENCY_CHANGED
        ledger = self._balance_history_service.balance_at(account, moment)
        if ledger != upload.account_balance_after:
            return BankStatementUpload.BalanceReason.MONEY_OR_DATE_CHANGED
        return ''

    def explain(
        self,
        upload: BankStatementUpload,
        user: 'User',
        code: str,
    ) -> BankStatementUpload:
        """Explain an actual discrepancy with an approved code.

        The explanation keeps its actor and time, writes an audit entry and
        never changes the balances or creates a movement. The upload and
        account are locked in the same order as statement markup so a
        concurrent movement edit cannot make an old snapshot actual.

        Args:
            upload: Statement upload with the unexplained discrepancy.
            user: Account owner recording the explanation.
            code: One of ``BankStatementUpload.ExplanationCode``.

        Returns:
            The upload with the recorded explanation.

        Raises:
            PermissionDenied: If the user does not own the account.
            ValidationError: If the code, result, actuality or source state
                does not allow an explanation.
        """
        if code not in BankStatementUpload.ExplanationCode.values:
            raise ValidationError(
                _('Объяснение допускается только утверждённым кодом.'),
            )
        with transaction.atomic():
            upload = (
                BankStatementUpload.objects.select_for_update(of=('self',))
                .select_related('account')
                .get(pk=upload.pk)
            )
            account = Account.objects.select_for_update().get(
                pk=upload.account_id,
            )
            upload.account = account
            if account.user_id != user.pk:
                raise PermissionDenied(
                    _('Расхождение объясняет только владелец счёта.'),
                )
            if upload.retention_cleaned_at is not None:
                raise ValidationError(
                    _('Банковские данные очищены: объяснение недоступно.'),
                )
            if upload.status == BankStatementUpload.Status.FAILED or (
                upload.error_message
            ):
                raise ValidationError(
                    _('Неразрешённая структурная ошибка файла не объясняется.'),
                )
            if is_empty_parse(upload):
                raise ValidationError(
                    _('Пустой разбор не объясняет расхождение остатка.'),
                )
            reason = self._stale_reason(upload, account)
            if reason or not upload.balance_is_actual:
                raise ValidationError(
                    _('Результат проверки устарел: перепроверьте остаток.'),
                )
            if (
                upload.balance_result
                != BankStatementUpload.BalanceResult.DISCREPANCY
            ):
                raise ValidationError(
                    _('Объяснение допускается только для расхождения остатка.'),
                )

            now = timezone.now()
            completeness = EXPLANATION_COMPLETENESS[code]
            with audit_operation(
                kind=AuditOperationKind.STATEMENT_IMPORT_RESOLUTION,
            ):
                BankStatementUpload.objects.filter(pk=upload.pk).update(
                    balance_explanation_code=code,
                    balance_explained_at=now,
                    balance_explained_by=user,
                )
                AuditLog.objects.create(
                    user=user,
                    model_name='users.BankStatementUpload',
                    object_pk=str(upload.pk),
                    object_name=account.name_account,
                    action=AuditLog.Action.UPDATE,
                    diff={
                        'explanation_code': code,
                        'completeness': completeness,
                    },
                    operation_id=current_operation_id(),
                    kind=current_operation_kind(),
                )
        return BankStatementUpload.objects.select_related(
            'account',
            'balance_explained_by',
        ).get(pk=upload.pk)

    @classmethod
    def _data_note(cls, upload: BankStatementUpload) -> str:
        """Explain an unverified balance by what the parse said about it.

        The note follows the stored parse outcome instead of guessing from
        the stored fields: a statement that never mentions a balance keeps
        none, a statement that prints one without a readable amount is a
        parser gap another statement or a parser update can close, and an
        upload whose outcome is unknown stays neutral. An unfinished parse
        has nothing to report yet.
        """
        if upload.retention_cleaned_at is not None:
            return ''
        if (
            upload.statement_closing_balance is not None
            and upload.balance_currency
            and upload.balance_type in _CONFIRMED_SEMANTICS
            and cls._comparison_moment(upload) is not None
        ):
            return ''
        if (
            upload.status not in _FINISHED_STATUSES
            and upload.status != BankStatementUpload.Status.FAILED
        ):
            return ''
        parse_state = upload.closing_balance_parse
        if parse_state == BankStatementUpload.BalanceParse.UNRECOGNISED:
            return str(
                _(
                    'Разбор не распознал остаток в выписке: остаток не '
                    'проверен. Нужна другая выписка или обновление парсера.',
                ),
            )
        if parse_state != BankStatementUpload.BalanceParse.ABSENT:
            return str(
                _(
                    'Остаток не проверен: разбор выписки не подтвердил '
                    'реквизиты остатка.',
                ),
            )
        missing: list[str] = []
        if upload.statement_closing_balance is None:
            missing.append(str(_('остаток по выписке')))
        if not upload.balance_currency:
            missing.append(str(_('валюта остатка')))
        if upload.balance_type not in _CONFIRMED_SEMANTICS:
            missing.append(str(_('тип остатка')))
        elif cls._comparison_moment(upload) is None:
            missing.append(str(_('момент остатка')))
        return str(
            _('В выписке нет: %(missing)s. Остаток не проверен.')
            % {'missing': ', '.join(missing)},
        )

    @staticmethod
    def _detail_parts(upload: BankStatementUpload) -> list[str]:
        """Return confirmed moment/currency/date details for display."""
        parts: list[str] = []
        if upload.balance_bank_date is not None:
            parts.append(
                _('Дата остатка: %(date)s')
                % {'date': upload.balance_bank_date.strftime('%d.%m.%Y')},
            )
        if upload.balance_moment is not None:
            parts.append(
                _('Момент: %(moment)s')
                % {
                    'moment': timezone.localtime(
                        upload.balance_moment,
                    ).strftime('%d.%m.%Y %H:%M'),
                },
            )
        if upload.balance_currency:
            parts.append(
                _('Валюта: %(currency)s')
                % {'currency': upload.balance_currency},
            )
        if upload.balance_checked_at is not None:
            parts.append(
                _('Последняя проверка: %(checked)s')
                % {
                    'checked': timezone.localtime(
                        upload.balance_checked_at,
                    ).strftime('%d.%m.%Y %H:%M'),
                },
            )
        return parts

    def describe(
        self,
        upload: BankStatementUpload,
    ) -> BalanceVerificationState:
        """Describe one stored verification for the accounting control.

        Args:
            upload: Statement upload whose actuality has been refreshed.

        Returns:
            A user-facing state of the balance measurement.
        """
        checked = (
            upload.balance_result
            != BankStatementUpload.BalanceResult.NOT_CHECKED
        )
        actual = upload.balance_is_actual
        result = upload.balance_result
        explanation_code = upload.balance_explanation_code
        explanation_label = (
            str(upload.get_balance_explanation_code_display())
            if explanation_code
            else ''
        )
        completeness = EXPLANATION_COMPLETENESS.get(explanation_code, '')
        if not checked:
            label = _('Не проверено')
        elif not actual:
            label = _('Требует перепроверки')
        elif result == BankStatementUpload.BalanceResult.MATCHED:
            label = _('Совпадает')
        elif explanation_code:
            label = _('Расхождение объяснено')
        else:
            label = _('Расхождение')
        reason_label = (
            str(upload.get_balance_reason_display())
            if upload.balance_reason
            else ''
        )
        detail_parts = self._detail_parts(upload)
        if reason_label:
            detail_parts.append(reason_label)
        if explanation_label:
            detail_parts.append(explanation_label)
        blocks = result == BankStatementUpload.BalanceResult.DISCREPANCY and (
            not explanation_code
            or (
                not actual
                and upload.balance_reason
                != BankStatementUpload.BalanceReason.BANK_DATA_CLEANED
            )
        )
        return BalanceVerificationState(
            upload=upload,
            checked=checked,
            actual=actual,
            result=result,
            reason=upload.balance_reason,
            label=str(label),
            detail=' · '.join(str(part) for part in detail_parts),
            moment=upload.balance_moment,
            type_label=str(upload.get_balance_type_display()),
            currency=upload.balance_currency,
            bank_balance=upload.statement_closing_balance,
            ledger_balance=upload.account_balance_after,
            discrepancy=upload.balance_discrepancy,
            has_amounts=(
                upload.statement_closing_balance is not None
                and upload.account_balance_after is not None
            ),
            can_explain=(
                actual
                and result == BankStatementUpload.BalanceResult.DISCREPANCY
                and not explanation_code
                and upload.retention_cleaned_at is None
                and upload.status != BankStatementUpload.Status.FAILED
                and not upload.error_message
                and not is_empty_parse(upload)
            ),
            explanation_code=explanation_code,
            explanation_label=explanation_label,
            completeness=completeness,
            explained_by=upload.balance_explained_by,
            explained_at=upload.balance_explained_at,
            blocks_final_reconciliation=blocks,
            data_note=self._data_note(upload),
        )

"""Service for credit card calculation operations."""

from calendar import monthrange
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, cast

from dateutil.relativedelta import relativedelta
from django.db.models import DecimalField, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.constants import (
    RECEIPT_OPERATION_PURCHASE,
    RECEIPT_OPERATION_RETURN,
)
from hasta_la_vista_money.core.timezones import local_date
from hasta_la_vista_money.finance_account.bank_constants import (
    BANK_RAIFFEISENBANK,
)
from hasta_la_vista_money.finance_account.models import (
    Account,
    TransferMoneyLog,
)
from hasta_la_vista_money.finance_account.services.credit_debt import (
    split_withdrawal_total,
)
from hasta_la_vista_money.finance_account.services.types import (
    CreditCardGraceObligation,
    PaymentScheduleStatementDict,
    RaiffeisenbankScheduleDict,
)
from hasta_la_vista_money.transactions.models import TransactionType

if TYPE_CHECKING:
    from hasta_la_vista_money.finance_account.repositories import (
        TransferMoneyLogRepository,
    )
    from hasta_la_vista_money.receipts.repositories import ReceiptRepository
    from hasta_la_vista_money.transactions.repositories.transaction_repository import (  # noqa: E501
        TransactionRepository,
    )


@dataclass(frozen=True)
class _DebtEvent:
    moment: datetime
    local_date: date
    amount: Decimal
    is_payment: bool
    is_grace: bool = True


@dataclass
class _DebtLot:
    period_key: str
    month: str
    created_on: date
    due_date: date
    remaining: Decimal


class CreditCalculationService:
    """Service for credit card debt and grace period calculations.

    Handles calculations for credit card debt, grace periods,
    and payment schedules for different banks.
    """

    def __init__(
        self,
        transaction_repository: 'TransactionRepository',
        receipt_repository: 'ReceiptRepository',
        transfer_money_log_repository: 'TransferMoneyLogRepository',
    ) -> None:
        """Initialize CreditCalculationService.

        Args:
            transaction_repository: Repository for transaction data access.
            receipt_repository: Repository for receipt data access.
            transfer_money_log_repository: Repository for transfer logs.
        """
        self.transaction_repository = transaction_repository
        self.receipt_repository = receipt_repository
        self.transfer_money_log_repository = transfer_money_log_repository

    def get_credit_card_debt(
        self,
        account: Account,
        start_date: date | datetime | None = None,
        end_date: date | datetime | None = None,
    ) -> Decimal | None:
        """Calculate credit card debt for a given period.

        Calculates the period-scoped debt by summing expenses and receipts
        (purchases) and subtracting income and returns within the period.
        This is not the total card debt: that is the credit limit minus the
        account balance (see ``card_debt_for_balance``).
        Optimized to use single aggregation query where possible.

        Args:
            account: Account instance. Must be credit card or credit type.
            start_date: Optional start date for the period.
            end_date: Optional end date for the period.

        Returns:
            Decimal debt amount if account is credit type, None otherwise.
        """
        if account.type_account not in constants.CREDIT_ACCOUNT_TYPES:
            return None

        start_date_dt, end_date_dt = self._period_bounds(start_date, end_date)

        expenses_queryset = self.transaction_repository.filter(
            account=account,
            type=TransactionType.EXPENSE,
        )
        income_queryset = self.transaction_repository.filter(
            account=account,
            type=TransactionType.INCOME,
        )
        receipts_queryset = self.receipt_repository.filter(account=account)

        if start_date_dt and end_date_dt:
            expenses_queryset = expenses_queryset.filter(
                date__range=(start_date_dt, end_date_dt),
            )
            income_queryset = income_queryset.filter(
                date__range=(start_date_dt, end_date_dt),
            )
            receipts_queryset = receipts_queryset.filter(
                receipt_date__range=(start_date_dt, end_date_dt),
            )

        total_expense = (
            expenses_queryset.aggregate(total=Sum('amount'))['total'] or 0
        )
        total_income = (
            income_queryset.aggregate(total=Sum('amount'))['total'] or 0
        )

        receipt_aggregation = receipts_queryset.aggregate(
            total_expense=Coalesce(
                Sum(
                    'total_sum',
                    filter=Q(operation_type=RECEIPT_OPERATION_PURCHASE),
                ),
                0,
                output_field=DecimalField(),
            ),
            total_return=Coalesce(
                Sum(
                    'total_sum',
                    filter=Q(operation_type=RECEIPT_OPERATION_RETURN),
                ),
                0,
                output_field=DecimalField(),
            ),
        )
        total_receipt_expense = receipt_aggregation['total_expense'] or 0
        total_receipt_return = receipt_aggregation['total_return'] or 0

        transfer_payments_queryset = TransferMoneyLog.objects.filter(
            to_account=account,
        )
        if start_date_dt and end_date_dt:
            transfer_payments_queryset = transfer_payments_queryset.filter(
                exchange_date__range=(start_date_dt, end_date_dt),
            )
        total_transfer_payments = (
            transfer_payments_queryset.aggregate(total=Sum('amount'))['total']
            or 0
        )

        grace_withdrawals, cash_debt = self._split_withdrawals(
            account,
            start_date_dt,
            end_date_dt,
        )
        # Repayments close the cash debt first: it accrues interest at once.
        repaid_purchases = max(
            Decimal(str(total_income + total_transfer_payments)) - cash_debt,
            Decimal(str(constants.ZERO)),
        )
        result = (
            total_expense
            + total_receipt_expense
            + grace_withdrawals
            - total_receipt_return
            - repaid_purchases
        )
        return max(Decimal(str(result)), Decimal(str(constants.ZERO)))

    @staticmethod
    def _period_bounds(
        start_date: date | datetime | None,
        end_date: date | datetime | None,
    ) -> tuple[datetime | None, datetime | None]:
        start_date_dt: datetime | None = None
        end_date_dt: datetime | None = None
        if start_date and end_date:
            if isinstance(start_date, datetime):
                start_date_dt = start_date
            elif isinstance(start_date, date):
                start_date_dt = timezone.make_aware(
                    datetime.combine(start_date, time.min),
                )
            if isinstance(end_date, datetime):
                end_date_dt = end_date
            elif isinstance(end_date, date):
                end_date_dt = timezone.make_aware(
                    datetime.combine(end_date, time.max),
                )
        return start_date_dt, end_date_dt

    def _split_withdrawals(
        self,
        account: Account,
        start_date_dt: datetime | None,
        end_date_dt: datetime | None,
    ) -> tuple[Decimal, Decimal]:
        """Split withdrawals into (in grace period, cash debt)."""
        queryset = self.transfer_money_log_repository.filter(
            from_account=account,
        )
        if start_date_dt and end_date_dt:
            queryset = queryset.filter(
                exchange_date__range=(start_date_dt, end_date_dt),
            )
        total = Decimal(
            str(queryset.aggregate(total=Sum('amount'))['total'] or 0),
        )
        return split_withdrawal_total(account.bank.code, total)

    def get_credit_card_payments(
        self,
        account: Account,
        start_date: date | datetime | None = None,
        end_date: date | datetime | None = None,
    ) -> Decimal:
        """Calculate total payments (repayments) made to a credit card.

        Sums transfers to account, income transactions, and receipt returns
        for the specified period. Used to calculate how much debt has been
        repaid within the grace period.

        Args:
            account: Credit card account.
            start_date: Optional start date for the period.
            end_date: Optional end date for the period.

        Returns:
            Total payments amount as Decimal.
        """
        start_date_dt: datetime | None = None
        end_date_dt: datetime | None = None

        if start_date and end_date:
            if isinstance(start_date, datetime):
                start_date_dt = start_date
            elif isinstance(start_date, date):
                start_date_dt = timezone.make_aware(
                    datetime.combine(start_date, time.min),
                )
            if isinstance(end_date, datetime):
                end_date_dt = end_date
            elif isinstance(end_date, date):
                end_date_dt = timezone.make_aware(
                    datetime.combine(end_date, time.max),
                )

        income_queryset = self.transaction_repository.filter(
            account=account,
            type=TransactionType.INCOME,
        )
        receipts_queryset = self.receipt_repository.filter(account=account)
        transfer_queryset = TransferMoneyLog.objects.filter(to_account=account)

        if start_date_dt and end_date_dt:
            income_queryset = income_queryset.filter(
                date__range=(start_date_dt, end_date_dt),
            )
            receipts_queryset = receipts_queryset.filter(
                receipt_date__range=(start_date_dt, end_date_dt),
            )
            transfer_queryset = transfer_queryset.filter(
                exchange_date__range=(start_date_dt, end_date_dt),
            )

        total_income = (
            income_queryset.aggregate(total=Sum('amount'))['total'] or 0
        )
        total_return = (
            receipts_queryset.aggregate(
                total=Coalesce(
                    Sum(
                        'total_sum',
                        filter=Q(operation_type=RECEIPT_OPERATION_RETURN),
                    ),
                    0,
                    output_field=DecimalField(),
                ),
            )['total']
            or 0
        )
        total_transfers = (
            transfer_queryset.aggregate(total=Sum('amount'))['total'] or 0
        )

        return Decimal(str(total_income + total_return + total_transfers))

    def _receipt_debt_events(
        self,
        account: Account,
    ) -> list[tuple[datetime, Decimal, bool]]:
        rows: list[tuple[datetime, Decimal, bool]] = []
        for receipt_row in self.receipt_repository.filter(
            account=account,
        ).values('receipt_date', 'operation_type', 'total_sum'):
            if receipt_row['operation_type'] == RECEIPT_OPERATION_PURCHASE:
                rows.append(
                    (
                        receipt_row['receipt_date'],
                        Decimal(str(receipt_row['total_sum'])),
                        False,
                    ),
                )
            elif receipt_row['operation_type'] == RECEIPT_OPERATION_RETURN:
                rows.append(
                    (
                        receipt_row['receipt_date'],
                        Decimal(str(receipt_row['total_sum'])),
                        True,
                    ),
                )
        return rows

    def _card_debt_events(
        self,
        account: Account,
        today: date,
    ) -> list[_DebtEvent]:
        events: list[_DebtEvent] = []

        def add(
            moment: datetime,
            amount: Decimal,
            *,
            is_payment: bool,
            is_grace: bool = True,
        ) -> None:
            event_day = local_date(account.user, moment)
            if event_day > today or amount <= constants.ZERO:
                return
            events.append(
                _DebtEvent(
                    moment=moment,
                    local_date=event_day,
                    amount=amount,
                    is_payment=is_payment,
                    is_grace=is_grace,
                ),
            )

        for expense_row in self.transaction_repository.filter(
            account=account,
            type=TransactionType.EXPENSE,
        ).values('date', 'amount'):
            add(
                expense_row['date'],
                Decimal(str(expense_row['amount'])),
                is_payment=False,
            )
        for income_row in self.transaction_repository.filter(
            account=account,
            type=TransactionType.INCOME,
        ).values('date', 'amount'):
            add(
                income_row['date'],
                Decimal(str(income_row['amount'])),
                is_payment=True,
            )
        for moment, amount, is_payment in self._receipt_debt_events(account):
            add(moment, amount, is_payment=is_payment)
        for transfer_in in TransferMoneyLog.objects.filter(
            to_account=account,
        ).values('exchange_date', 'amount'):
            add(
                transfer_in['exchange_date'],
                Decimal(str(transfer_in['amount'])),
                is_payment=True,
            )
        withdrawal_grace = account.bank.code == BANK_RAIFFEISENBANK
        for transfer_out in TransferMoneyLog.objects.filter(
            from_account=account,
        ).values('exchange_date', 'amount'):
            amount = Decimal(str(transfer_out['amount']))
            if withdrawal_grace:
                grace_amount, cash_amount = split_withdrawal_total(
                    account.bank.code,
                    amount,
                )
                add(
                    transfer_out['exchange_date'],
                    grace_amount,
                    is_payment=False,
                    is_grace=True,
                )
                add(
                    transfer_out['exchange_date'],
                    cash_amount,
                    is_payment=False,
                    is_grace=False,
                )
                continue
            add(
                transfer_out['exchange_date'],
                amount,
                is_payment=False,
                is_grace=False,
            )
        events.sort(
            key=lambda event: (event.moment, 0 if event.is_payment else 1),
        )
        return events

    @staticmethod
    def _pre_signed_debt(
        account: Account,
        events: list[_DebtEvent],
    ) -> Decimal:
        limit = Decimal(account.limit_credit or 0)
        current_signed = limit - Decimal(account.balance)
        total_purchases = sum(
            (event.amount for event in events if not event.is_payment),
            constants.ZERO,
        )
        total_payments = sum(
            (event.amount for event in events if event.is_payment),
            constants.ZERO,
        )
        return current_signed + total_payments - total_purchases

    @staticmethod
    def _apply_payment_to_lots(
        lots: list[_DebtLot],
        amount: Decimal,
    ) -> Decimal:
        left = amount
        ordered_lots = sorted(
            lots,
            key=lambda lot: (lot.due_date, lot.created_on),
        )
        for lot in ordered_lots:
            if left <= constants.ZERO:
                break
            if lot.remaining <= constants.ZERO:
                continue
            applied = min(left, lot.remaining)
            lot.remaining -= applied
            left -= applied
        return left

    @staticmethod
    def _sberbank_month_lot(
        lots_by_month: dict[date, _DebtLot],
        month_start: date,
    ) -> _DebtLot:
        lot = lots_by_month.get(month_start)
        if lot is not None:
            return lot
        grace_month = month_start + relativedelta(
            months=constants.GRACE_PERIOD_MONTHS_SBERBANK,
        )
        due_date = grace_month.replace(
            day=monthrange(grace_month.year, grace_month.month)[1],
        )
        lot = _DebtLot(
            period_key=month_start.strftime('%m.%Y'),
            month=month_start.strftime('%m.%Y'),
            created_on=month_start,
            due_date=due_date,
            remaining=Decimal(0),
        )
        lots_by_month[month_start] = lot
        return lot

    def _sberbank_obligations(
        self,
        account: Account,
        events: list[_DebtEvent],
        pre_signed: Decimal,
        evaluation_day: date,
    ) -> list[CreditCardGraceObligation]:
        initial_debt = max(pre_signed, Decimal(0))
        credit_balance = max(-pre_signed, Decimal(0))
        cash_debt = Decimal(0)
        lots_by_month: dict[date, _DebtLot] = {}
        for event in events:
            if event.is_payment:
                left = self._apply_payment_to_lots(
                    list(lots_by_month.values()),
                    event.amount,
                )
                if left > constants.ZERO and initial_debt > constants.ZERO:
                    applied = min(left, initial_debt)
                    initial_debt -= applied
                    left -= applied
                if left > constants.ZERO and cash_debt > constants.ZERO:
                    applied = min(left, cash_debt)
                    cash_debt -= applied
                    left -= applied
                if left > constants.ZERO:
                    credit_balance += left
                continue
            purchase = event.amount
            if credit_balance > constants.ZERO:
                applied = min(credit_balance, purchase)
                credit_balance -= applied
                purchase -= applied
            if purchase <= constants.ZERO:
                continue
            if not event.is_grace:
                cash_debt += purchase
                continue
            month_start = event.local_date.replace(day=1)
            lot = self._sberbank_month_lot(lots_by_month, month_start)
            if initial_debt > constants.ZERO:
                lot.remaining += initial_debt
                initial_debt = Decimal(0)
            lot.remaining += purchase
        return [
            CreditCardGraceObligation(
                account_id=account.pk,
                owner_id=account.user_id,
                card_name=account.name_account,
                currency=account.currency,
                period_key=lot.period_key,
                month=lot.month,
                amount=lot.remaining,
                due_date=lot.due_date,
                evaluation_date=evaluation_day,
            )
            for lot in lots_by_month.values()
            if lot.remaining > constants.ZERO
        ]

    def _raiffeisen_cycle_start(
        self,
        events: list[_DebtEvent],
        pre_signed: Decimal,
    ) -> tuple[date | None, Decimal]:
        cycle_start: date | None = (
            events[constants.ZERO].local_date
            if pre_signed > constants.ZERO
            else None
        )
        cycle_debt = max(pre_signed, Decimal(0))
        own_funds = max(-pre_signed, Decimal(0))
        cash_debt = Decimal(0)
        for event in events:
            if event.is_payment:
                amount = event.amount
                if cycle_debt > constants.ZERO:
                    applied = min(amount, cycle_debt)
                    cycle_debt -= applied
                    amount -= applied
                    if cycle_debt <= constants.ZERO:
                        cycle_debt = Decimal(0)
                        cycle_start = None
                if amount > constants.ZERO and cash_debt > constants.ZERO:
                    applied = min(amount, cash_debt)
                    cash_debt -= applied
                    amount -= applied
                own_funds += amount
                continue
            amount = event.amount
            if own_funds > constants.ZERO:
                applied = min(own_funds, amount)
                own_funds -= applied
                amount -= applied
            if amount <= constants.ZERO:
                continue
            if not event.is_grace:
                cash_debt += amount
                continue
            if cycle_debt <= constants.ZERO:
                cycle_start = event.local_date
            cycle_debt += amount
        return cycle_start, cycle_debt

    def _raiffeisen_obligations(
        self,
        account: Account,
        events: list[_DebtEvent],
        pre_signed: Decimal,
        evaluation_day: date,
    ) -> list[CreditCardGraceObligation]:
        if not events:
            return []
        cycle_start, cycle_debt = self._raiffeisen_cycle_start(
            events,
            pre_signed,
        )
        if cycle_start is None or cycle_debt <= constants.ZERO:
            return []
        due_date = cycle_start + timedelta(
            days=constants.GRACE_PERIOD_DAYS_RAIFFEISENBANK,
        )
        month = cycle_start.strftime('%m.%Y')
        return [
            CreditCardGraceObligation(
                account_id=account.pk,
                owner_id=account.user_id,
                card_name=account.name_account,
                currency=account.currency,
                period_key=f'cycle:{cycle_start.isoformat()}',
                month=month,
                amount=cycle_debt,
                due_date=due_date,
                evaluation_date=evaluation_day,
            ),
        ]

    def get_credit_card_grace_obligations(
        self,
        account: Account,
        *,
        today: date | None = None,
    ) -> list[CreditCardGraceObligation]:
        """Current outstanding grace debt with the bank's due dates."""
        if account.type_account not in constants.CREDIT_ACCOUNT_TYPES:
            return []
        if Decimal(account.limit_credit or 0) <= constants.ZERO:
            return []
        evaluation_day = today or local_date(account.user)
        events = self._card_debt_events(account, evaluation_day)
        if not events:
            return []
        pre_signed = self._pre_signed_debt(account, events)
        if account.bank.code == BANK_RAIFFEISENBANK:
            return self._raiffeisen_obligations(
                account,
                events,
                pre_signed,
                evaluation_day,
            )
        return self._sberbank_obligations(
            account,
            events,
            pre_signed,
            evaluation_day,
        )

    def _batch_card_debt_events(
        self,
        credit_cards: list[Account],
        eval_days: dict[int, date],
    ) -> dict[int, list[_DebtEvent]]:
        card_ids = [card.pk for card in credit_cards]
        events_by_card: dict[int, list[_DebtEvent]] = {
            card.pk: [] for card in credit_cards
        }
        cards_by_id = {card.pk: card for card in credit_cards}

        def add_for_card(
            account_id: int,
            moment: datetime,
            amount: Decimal,
            *,
            is_payment: bool,
            is_grace: bool = True,
        ) -> None:
            card = cards_by_id[account_id]
            event_day = local_date(card.user, moment)
            if event_day > eval_days[account_id] or amount <= constants.ZERO:
                return
            events_by_card[account_id].append(
                _DebtEvent(
                    moment=moment,
                    local_date=event_day,
                    amount=amount,
                    is_payment=is_payment,
                    is_grace=is_grace,
                ),
            )

        for expense_row in self.transaction_repository.filter(
            account_id__in=card_ids,
            type=TransactionType.EXPENSE,
        ).values('account_id', 'date', 'amount'):
            add_for_card(
                expense_row['account_id'],
                expense_row['date'],
                Decimal(str(expense_row['amount'])),
                is_payment=False,
            )

        for income_row in self.transaction_repository.filter(
            account_id__in=card_ids,
            type=TransactionType.INCOME,
        ).values('account_id', 'date', 'amount'):
            add_for_card(
                income_row['account_id'],
                income_row['date'],
                Decimal(str(income_row['amount'])),
                is_payment=True,
            )

        receipt_kind_is_payment: dict[int | None, bool] = {
            RECEIPT_OPERATION_PURCHASE: False,
            RECEIPT_OPERATION_RETURN: True,
        }
        for receipt_row in self.receipt_repository.filter(
            account_id__in=card_ids,
        ).values(
            'account_id',
            'receipt_date',
            'operation_type',
            'total_sum',
        ):
            is_payment = receipt_kind_is_payment.get(
                receipt_row['operation_type'],
            )
            if is_payment is not None:
                add_for_card(
                    receipt_row['account_id'],
                    receipt_row['receipt_date'],
                    Decimal(str(receipt_row['total_sum'])),
                    is_payment=is_payment,
                )

        for transfer_in in TransferMoneyLog.objects.filter(
            to_account_id__in=card_ids,
        ).values('to_account_id', 'exchange_date', 'amount'):
            add_for_card(
                transfer_in['to_account_id'],
                transfer_in['exchange_date'],
                Decimal(str(transfer_in['amount'])),
                is_payment=True,
            )

        for transfer_out in TransferMoneyLog.objects.filter(
            from_account_id__in=card_ids,
        ).values('from_account_id', 'exchange_date', 'amount'):
            account_id = transfer_out['from_account_id']
            card = cards_by_id[account_id]
            amount = Decimal(str(transfer_out['amount']))
            if card.bank.code == BANK_RAIFFEISENBANK:
                grace_amount, cash_amount = split_withdrawal_total(
                    card.bank.code,
                    amount,
                )
                add_for_card(
                    account_id,
                    transfer_out['exchange_date'],
                    grace_amount,
                    is_payment=False,
                    is_grace=True,
                )
                add_for_card(
                    account_id,
                    transfer_out['exchange_date'],
                    cash_amount,
                    is_payment=False,
                    is_grace=False,
                )
            else:
                add_for_card(
                    account_id,
                    transfer_out['exchange_date'],
                    amount,
                    is_payment=False,
                    is_grace=False,
                )

        return events_by_card

    def get_credit_card_grace_obligations_for_accounts(
        self,
        accounts: Iterable[Account],
        *,
        today: date | None = None,
    ) -> list[CreditCardGraceObligation]:
        """Batch-load all 5 movement sets once for all credit cards."""
        credit_cards = [
            account
            for account in accounts
            if account.type_account in constants.CREDIT_ACCOUNT_TYPES
            and Decimal(account.limit_credit or 0) > constants.ZERO
        ]
        if not credit_cards:
            return []

        eval_days = {
            card.pk: today or local_date(card.user) for card in credit_cards
        }
        events_by_card = self._batch_card_debt_events(credit_cards, eval_days)

        obligations: list[CreditCardGraceObligation] = []
        for card in credit_cards:
            events = events_by_card[card.pk]
            if not events:
                continue
            events.sort(
                key=lambda event: (event.moment, 0 if event.is_payment else 1),
            )
            pre_signed = self._pre_signed_debt(card, events)
            eval_day = eval_days[card.pk]
            if card.bank.code == BANK_RAIFFEISENBANK:
                obligations.extend(
                    self._raiffeisen_obligations(
                        card,
                        events,
                        pre_signed,
                        eval_day,
                    ),
                )
            else:
                obligations.extend(
                    self._sberbank_obligations(
                        card,
                        events,
                        pre_signed,
                        eval_day,
                    ),
                )
        return obligations

    def _find_first_purchase_in_month(
        self,
        account: Account,
        month_start: datetime,
    ) -> datetime | None:
        """Find first purchase date in month for credit card.

        Searches for the earliest expense or receipt purchase in the
        given month. Optimized to fetch only first record.

        Args:
            account: Account to search purchases for.
            month_start: Start datetime of the month.

        Returns:
            Datetime of first purchase if found, None otherwise.
        """
        month_end = timezone.make_aware(
            datetime.combine(
                month_start.replace(
                    day=monthrange(month_start.year, month_start.month)[1],
                ),
                time.max,
            ),
        )

        first_expense = (
            self.transaction_repository.filter(
                account=account,
                type=TransactionType.EXPENSE,
                date__range=(month_start, month_end),
            )
            .order_by('date')
            .first()
        )

        first_receipt = (
            self.receipt_repository.filter(
                account=account,
                operation_type=RECEIPT_OPERATION_PURCHASE,
                receipt_date__range=(month_start, month_end),
            )
            .order_by('receipt_date')
            .first()
        )
        if first_expense and first_receipt:
            return min(first_expense.date, first_receipt.receipt_date)
        if first_expense:
            return first_expense.date
        if first_receipt:
            return first_receipt.receipt_date
        return None

    def _validate_raiffeisenbank_account(
        self,
        account: Account,
    ) -> bool:
        """Validate if account is eligible for Raiffeisenbank payment schedule.

        Args:
            account: Account to validate.

        Returns:
            True if account is Raiffeisenbank credit card, False otherwise.
        """
        return (
            account.type_account in ('CreditCard', 'Credit')
            and account.bank.code == BANK_RAIFFEISENBANK
        )

    def _calculate_purchase_period_for_raiffeisenbank(
        self,
        purchase_month: date | datetime,
    ) -> tuple[datetime, datetime]:
        """Calculate purchase period for Raiffeisenbank.

        Args:
            purchase_month: Month to calculate period for.

        Returns:
            Tuple of (purchase_start, purchase_end) datetimes.
        """
        if isinstance(purchase_month, datetime):
            purchase_start_date = purchase_month.date().replace(day=1)
        else:
            purchase_start_date = purchase_month.replace(day=1)

        purchase_start = timezone.make_aware(
            datetime.combine(purchase_start_date, time.min),
        )
        last_day_of_month = monthrange(
            purchase_start_date.year,
            purchase_start_date.month,
        )[1]
        purchase_end = timezone.make_aware(
            datetime.combine(
                purchase_start_date.replace(day=last_day_of_month),
                time.max,
            ),
        )
        return purchase_start, purchase_end

    def _calculate_first_statement_date(
        self,
        first_purchase: datetime,
    ) -> datetime:
        """Calculate first statement date for Raiffeisenbank.

        Args:
            first_purchase: Date of first purchase.

        Returns:
            First statement date (2nd day of month after purchase).
        """
        first_statement_date = first_purchase.replace(
            day=constants.STATEMENT_DAY_NUMBER,
        )
        if first_statement_date <= first_purchase:
            first_statement_date = (
                first_statement_date + relativedelta(months=constants.ONE)
            ).replace(day=constants.STATEMENT_DAY_NUMBER)
        return first_statement_date

    def _generate_statement_dates(
        self,
        first_statement_date: datetime,
    ) -> list[datetime]:
        """Generate list of statement dates for 3 months.

        Args:
            first_statement_date: First statement date.

        Returns:
            List of 3 statement dates (monthly intervals).
        """
        statement_dates = []
        current_statement_date = first_statement_date
        for _ in range(constants.STATEMENT_DATES_COUNT):
            statement_dates.append(current_statement_date)
            current_statement_date = current_statement_date + relativedelta(
                months=constants.ONE,
            )
        return statement_dates

    def _calculate_payment_schedule(
        self,
        statement_dates: list[datetime],
        initial_debt: Decimal,
    ) -> tuple[list[PaymentScheduleStatementDict], Decimal]:
        """Calculate payment schedule for each statement.

        Args:
            statement_dates: List of statement dates.
            initial_debt: Initial debt amount.

        Returns:
            Tuple of (payments_schedule, final_debt).
        """
        payments_schedule: list[PaymentScheduleStatementDict] = []
        outstanding_debt = initial_debt

        for i, statement_date in enumerate(statement_dates):
            min_payment = outstanding_debt * Decimal(
                str(constants.MIN_PAYMENT_PERCENTAGE),
            )
            payment_due_date = statement_date + relativedelta(
                days=constants.PAYMENT_DUE_DAYS,
            )

            payments_schedule.append(
                cast(
                    'PaymentScheduleStatementDict',
                    {
                        'statement_date': statement_date,
                        'payment_due_date': payment_due_date,
                        'remaining_debt': outstanding_debt,
                        'min_payment': min_payment,
                        'statement_number': i + 1,
                    },
                ),
            )

            outstanding_debt = outstanding_debt - min_payment

        return payments_schedule, outstanding_debt

    def _calculate_grace_end_date(self, first_purchase: datetime) -> datetime:
        """Calculate grace end date for Raiffeisenbank.

        Args:
            first_purchase: Date of first purchase.

        Returns:
            Grace period end date (110 days after first purchase).
        """
        grace_end = first_purchase + relativedelta(
            days=constants.GRACE_PERIOD_DAYS_RAIFFEISENBANK,
        )
        return timezone.make_aware(
            datetime.combine(grace_end.date(), time.max),
        )

    def calculate_raiffeisenbank_payment_schedule(
        self,
        account: Account,
        purchase_month: date | datetime,
    ) -> RaiffeisenbankScheduleDict:
        """Calculate payment schedule for Raiffeisenbank credit card.

        Args:
            account: Raiffeisenbank credit card account.
            purchase_month: Month to calculate schedule for.

        Returns:
            Dictionary with payment schedule information. Empty dict if
            account is not eligible.
        """
        if not self._validate_raiffeisenbank_account(account):
            return {}

        purchase_start, purchase_end = (
            self._calculate_purchase_period_for_raiffeisenbank(
                purchase_month,
            )
        )

        evaluation_day = local_date(account.user, purchase_end)
        events = self._card_debt_events(account, evaluation_day)
        pre_signed = self._pre_signed_debt(account, events)
        cycle_start, cycle_debt = self._raiffeisen_cycle_start(
            events,
            pre_signed,
        )
        if cycle_start is None:
            first_purchase = self._find_first_purchase_in_month(
                account,
                purchase_start,
            )
            if not first_purchase:
                return {}
            if timezone.is_naive(first_purchase):
                first_purchase = timezone.make_aware(first_purchase)
            cycle_start = local_date(account.user, first_purchase)
        else:
            first_purchase = timezone.make_aware(
                datetime.combine(cycle_start, time.min),
            )

        first_statement_date = self._calculate_first_statement_date(
            first_purchase,
        )
        statement_dates = self._generate_statement_dates(
            first_statement_date,
        )

        initial_debt = (
            self.get_credit_card_debt(
                account,
                purchase_start,
                purchase_end,
            )
            or 0
        )

        payments_schedule, computed_final_debt = (
            self._calculate_payment_schedule(
                statement_dates,
                Decimal(str(initial_debt)),
            )
        )
        final_debt = (
            cycle_debt if cycle_debt > constants.ZERO else computed_final_debt
        )

        grace_end = self._calculate_grace_end_date(first_purchase)

        return {
            'first_purchase_date': first_purchase,
            'grace_end_date': grace_end,
            'total_initial_debt': Decimal(str(initial_debt)),
            'final_debt': final_debt,
            'payments_schedule': payments_schedule,  # type: ignore[typeddict-item]
            'days_until_grace_end': (
                (grace_end.date() - timezone.now().date()).days
                if timezone.now() <= grace_end
                else constants.ZERO
            ),
            'is_overdue': (
                timezone.now() > grace_end and final_debt > constants.ZERO
            ),
        }

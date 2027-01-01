"""Reconstruct an account's balance at a past moment.

Replaces two independent, diverging reconstructions
(`ReceiptProcessingLogRepository.balance_after_receipt` and
`BalanceTrendService._get_balance_at_date`) with a single implementation
that also accounts for domains `finance_account` does not own (currently
just deposits, via `movement_sources`; see ADR-0010).
"""

from collections import defaultdict
from collections.abc import Iterator, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import (
    Account,
    TransferMoneyLog,
)
from hasta_la_vista_money.finance_account.services.protocols import (
    FinancialMovementSourceProtocol,
)
from hasta_la_vista_money.finance_account.services.types import LedgerEvent
from hasta_la_vista_money.receipts.models import Receipt
from hasta_la_vista_money.receipts.services.receipt_creator import (
    receipt_balance_delta,
)
from hasta_la_vista_money.transactions.models import (
    Transaction,
    TransactionType,
)


class BalanceHistoryService:
    """Reconstructs an account's balance as of a past moment."""

    def __init__(
        self,
        movement_sources: list[FinancialMovementSourceProtocol],
    ) -> None:
        self.movement_sources = movement_sources

    def balance_at(self, account: Account, moment: datetime) -> Decimal:
        """Return the account's balance immediately after `moment`.

        Starts from the current balance and undoes every later event this
        service knows about: receipts, transactions, transfers (all
        compared with `moment`'s exact timestamp), and each registered
        movement source's events (compared at day granularity, since those
        events only carry a date — an event on `moment`'s own calendar day
        is treated as already reflected in the balance at `moment` and is
        not undone; only events on later days are).

        Args:
            account: Account to reconstruct the balance for.
            moment: Point in time to reconstruct the balance at.

        Returns:
            The account's balance immediately after `moment`.
        """
        later = sum(
            (
                delta
                for account_id, _day, delta in self._events_after_by_account(
                    [account],
                    moment,
                )
                if account_id == account.pk
            ),
            Decimal(constants.ZERO),
        )
        return account.balance - later

    def balances_at(
        self,
        accounts: Sequence[Account],
        moment: datetime,
    ) -> dict[int, Decimal]:
        """Return balances of `accounts` immediately after `moment`.

        Reads later events once for all accounts instead of per account.
        """
        accounts_list = list(accounts)
        if not accounts_list:
            return {}
        later_by_account: defaultdict[int, Decimal] = defaultdict(
            lambda: Decimal(constants.ZERO),
        )
        for account_id, _day, delta in self._events_after_by_account(
            accounts_list,
            moment,
        ):
            later_by_account[account_id] += delta
        return {
            account.pk: account.balance - later_by_account[account.pk]
            for account in accounts_list
        }

    def daily_balances(
        self,
        accounts: Sequence[Account],
        start: date,
        end: date,
    ) -> dict[date, Decimal]:
        """Return the summed balance of `accounts` at the end of each day.

        Same events as `balance_at`, read once for the whole period and
        undone day by day from the current balances.

        Args:
            accounts: Accounts whose balances are summed.
            start: First day of the series.
            end: Last day of the series.

        Returns:
            Day -> summed end-of-day balance, from `start` to `end`.
        """
        start_moment = timezone.make_aware(datetime.combine(start, time.max))
        by_day: defaultdict[date, Decimal] = defaultdict(Decimal)
        for _account_id, day, delta in self._events_after_by_account(
            accounts,
            start_moment,
        ):
            by_day[day] += delta
        balance = sum(
            (account.balance for account in accounts),
            Decimal(constants.ZERO),
        )
        balance -= sum(
            (delta for day, delta in by_day.items() if day > end),
            Decimal(constants.ZERO),
        )
        balances: dict[date, Decimal] = {}
        day = end
        while day >= start:
            balances[day] = balance
            balance -= by_day[day]
            day -= timedelta(days=1)
        return dict(reversed(balances.items()))

    def events_between(
        self,
        accounts: Sequence[Account],
        start: datetime,
        end: datetime,
    ) -> list[LedgerEvent]:
        """Return signed account movements within the inclusive period."""
        accounts_list = list(accounts)
        account_ids = {account.pk for account in accounts_list}
        if not account_ids:
            return []
        events: list[LedgerEvent] = []
        events.extend(
            self._period_receipt_events(account_ids, start, end),
        )
        events.extend(
            self._period_transaction_events(account_ids, start, end),
        )
        events.extend(
            self._period_transfer_events(account_ids, start, end),
        )
        events.extend(
            self._period_movement_events(accounts_list, start, end),
        )
        return events

    @staticmethod
    def _period_receipt_events(
        account_ids: set[int],
        start: datetime,
        end: datetime,
    ) -> Iterator[LedgerEvent]:
        receipts = (
            Receipt.objects.filter(
                account_id__in=account_ids,
                receipt_date__gte=start,
                receipt_date__lte=end,
            )
            .order_by()
            .values_list(
                'account_id',
                'receipt_date',
                'operation_type',
                'total_sum',
            )
        )
        for account_id, at, operation_type, total_sum in receipts:
            yield LedgerEvent(
                account_id=account_id,
                at=at,
                delta=receipt_balance_delta(operation_type, total_sum),
                source='receipt',
            )

    @staticmethod
    def _period_transaction_events(
        account_ids: set[int],
        start: datetime,
        end: datetime,
    ) -> Iterator[LedgerEvent]:
        transactions = (
            Transaction.objects.filter(
                account_id__in=account_ids,
                date__gte=start,
                date__lte=end,
            )
            .order_by()
            .values_list(
                'account_id',
                'date',
                'type',
                'amount',
                'category_id',
            )
        )
        for (
            account_id,
            at,
            transaction_type,
            amount,
            category_id,
        ) in transactions:
            yield LedgerEvent(
                account_id=account_id,
                at=at,
                delta=(
                    amount
                    if transaction_type == TransactionType.INCOME
                    else -amount
                ),
                source='transaction',
                category_id=category_id,
            )

    @staticmethod
    def _period_transfer_events(
        account_ids: set[int],
        start: datetime,
        end: datetime,
    ) -> Iterator[LedgerEvent]:
        transfers = (
            TransferMoneyLog.objects.filter(
                Q(from_account_id__in=account_ids)
                | Q(to_account_id__in=account_ids),
                exchange_date__gte=start,
                exchange_date__lte=end,
            )
            .order_by()
            .values_list(
                'exchange_date',
                'from_account_id',
                'to_account_id',
                'amount',
            )
        )
        for at, from_id, to_id, amount in transfers:
            if from_id in account_ids:
                yield LedgerEvent(
                    account_id=from_id,
                    at=at,
                    delta=-amount,
                    source='transfer',
                )
            if to_id in account_ids:
                yield LedgerEvent(
                    account_id=to_id,
                    at=at,
                    delta=amount,
                    source='transfer',
                )

    def _period_movement_events(
        self,
        accounts: Sequence[Account],
        start: datetime,
        end: datetime,
    ) -> Iterator[LedgerEvent]:
        account_ids = {account.pk for account in accounts}
        end_day = end.date()
        for source in self.movement_sources:
            for movement in source.list_financial_movements(
                accounts,
                since=start.date(),
            ):
                if movement.effective_on > end_day:
                    continue
                movement_at = timezone.make_aware(
                    datetime.combine(movement.effective_on, time.min),
                )
                if movement.account_id is not None:
                    if movement.account_id in account_ids:
                        yield LedgerEvent(
                            account_id=movement.account_id,
                            at=movement_at,
                            delta=movement.delta,
                            source='movement',
                        )
                    continue
                for account in accounts:
                    yield LedgerEvent(
                        account_id=account.pk,
                        at=movement_at,
                        delta=movement.delta,
                        source='movement',
                    )

    def _events_after_by_account(
        self,
        accounts: Sequence[Account],
        moment: datetime,
    ) -> Iterator[tuple[int, date, Decimal]]:
        """Yield `(account_id, day, balance delta)` of events after `moment`.

        Timestamped events are compared with `moment` exactly; movement
        source events from the day after `moment`'s calendar day.
        """
        accounts_list = list(accounts)
        account_ids = {account.pk for account in accounts_list}
        yield from self._receipt_deltas_after(account_ids, moment)
        yield from self._transaction_deltas_after(account_ids, moment)
        yield from self._transfer_deltas_after(account_ids, moment)
        yield from self._movement_deltas_after(accounts_list, moment)

    @staticmethod
    def _receipt_deltas_after(
        account_ids: set[int],
        moment: datetime,
    ) -> Iterator[tuple[int, date, Decimal]]:
        receipts = (
            Receipt.objects.filter(
                account_id__in=account_ids,
                receipt_date__gt=moment,
            )
            .order_by()
            .values_list(
                'account_id',
                'receipt_date',
                'operation_type',
                'total_sum',
            )
        )
        for account_id, at, operation_type, total_sum in receipts:
            yield (
                account_id,
                timezone.localdate(at),
                receipt_balance_delta(operation_type, total_sum),
            )

    @staticmethod
    def _transaction_deltas_after(
        account_ids: set[int],
        moment: datetime,
    ) -> Iterator[tuple[int, date, Decimal]]:
        transactions = (
            Transaction.objects.filter(
                account_id__in=account_ids,
                date__gt=moment,
            )
            .order_by()
            .values_list('account_id', 'date', 'type', 'amount')
        )
        for account_id, at, transaction_type, amount in transactions:
            yield (
                account_id,
                timezone.localdate(at),
                amount
                if transaction_type == TransactionType.INCOME
                else -amount,
            )

    @staticmethod
    def _transfer_deltas_after(
        account_ids: set[int],
        moment: datetime,
    ) -> Iterator[tuple[int, date, Decimal]]:
        transfers = (
            TransferMoneyLog.objects.filter(
                Q(from_account_id__in=account_ids)
                | Q(to_account_id__in=account_ids),
                exchange_date__gt=moment,
            )
            .order_by()
            .values_list(
                'exchange_date',
                'from_account_id',
                'to_account_id',
                'amount',
            )
        )
        for at, from_id, to_id, amount in transfers:
            day = timezone.localdate(at)
            if from_id in account_ids:
                yield from_id, day, -amount
            if to_id in account_ids:
                yield to_id, day, amount

    def _movement_deltas_after(
        self,
        accounts: Sequence[Account],
        moment: datetime,
    ) -> Iterator[tuple[int, date, Decimal]]:
        account_ids = {account.pk for account in accounts}
        since = moment.date() + timedelta(days=1)
        for source in self.movement_sources:
            movements = source.list_financial_movements(
                accounts,
                since=since,
            )
            if any(movement.account_id is None for movement in movements):
                for account in accounts:
                    for movement in source.list_financial_movements(
                        [account],
                        since=since,
                    ):
                        yield account.pk, movement.effective_on, movement.delta
                continue
            for movement in movements:
                if (
                    movement.account_id is not None
                    and movement.account_id in account_ids
                ):
                    yield (
                        movement.account_id,
                        movement.effective_on,
                        movement.delta,
                    )

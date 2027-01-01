"""Publishes deposit balance-affecting events to finance_account.

`finance_account.BalanceHistoryService` needs to know about deposit body
movements and interest payouts to reconstruct an account's balance at a
past moment, but must not import `deposits` models directly (see
ADR-0010 and `config/containers.py` for how the two containers are wired
together without a circular dependency).
"""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Final

from django.db.models import Q
from django.utils.translation import gettext as _

from hasta_la_vista_money.deposits.models import (
    DepositCapitalizationEvent,
    DepositPrincipalEvent,
)
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.finance_account.services import FinancialMovement

_DEPOSIT_ACCOUNT_INFLOW_TYPES: Final = (
    DepositPrincipalEvent.Type.FUNDING,
    DepositPrincipalEvent.Type.TOP_UP,
)
_DEPOSIT_ACCOUNT_OUTFLOW_TYPES: Final = (
    DepositPrincipalEvent.Type.PLANNED_CLOSURE,
    DepositPrincipalEvent.Type.EARLY_CLOSURE,
)


def _deposit_account_delta(event: DepositPrincipalEvent) -> Decimal:
    """Return the original event's effect on the deposit's own account."""
    if event.type in _DEPOSIT_ACCOUNT_INFLOW_TYPES:
        return event.amount
    if event.type in _DEPOSIT_ACCOUNT_OUTFLOW_TYPES:
        return -event.amount
    return Decimal('0.00')


class DepositMovementSource:
    """Implements `FinancialMovementSourceProtocol` for deposit events."""

    def list_financial_movements(
        self,
        accounts: Sequence[Account],
        since: date,
    ) -> list[FinancialMovement]:
        account_ids = {account.pk for account in accounts}
        return [
            *self._principal_movements(account_ids, since),
            *self._capitalization_movements(account_ids, since),
        ]

    def _principal_movements(
        self,
        account_ids: set[int],
        since: date,
    ) -> list[FinancialMovement]:
        """Publish principal events that no transfer log already records.

        An event that moved money between two owned accounts is recorded as
        a `TransferMoneyLog`, which `BalanceHistoryService` already undoes;
        publishing it here would count it twice. Events without such a
        second owned account — an opening position, or a closure to an
        external recipient — are only visible here.
        """
        events = DepositPrincipalEvent.objects.select_related(
            'deposit',
        ).filter(
            Q(source_account_id__in=account_ids)
            | Q(destination_account_id__in=account_ids)
            | Q(deposit__account_id__in=account_ids),
            effective_on__gte=since,
            transfer_log__isnull=True,
        )
        movements: list[FinancialMovement] = []
        for event in events:
            sign = -1 if event.reversal_of_id else 1
            contributions: list[tuple[int, Decimal]] = []
            if (
                event.source_account_id is not None
                and event.source_account_id in account_ids
            ):
                contributions.append(
                    (event.source_account_id, -event.amount * sign),
                )
            if (
                event.destination_account_id is not None
                and event.destination_account_id in account_ids
            ):
                contributions.append(
                    (event.destination_account_id, event.amount * sign),
                )
            if event.deposit.account_id in account_ids:
                deposit_delta = _deposit_account_delta(event) * sign
                if deposit_delta:
                    contributions.append(
                        (event.deposit.account_id, deposit_delta),
                    )
            for account_id, delta in contributions:
                movements.append(
                    FinancialMovement(
                        effective_on=event.effective_on,
                        delta=delta,
                        description=event.get_type_display(),
                        account_id=account_id,
                    ),
                )
        return movements

    def _capitalization_movements(
        self,
        account_ids: set[int],
        since: date,
    ) -> list[FinancialMovement]:
        capitalized_on_own_account = (
            DepositCapitalizationEvent.objects.select_related('deposit').filter(
                deposit__account_id__in=account_ids,
                destination=(
                    DepositCapitalizationEvent.Destination.CAPITALIZATION
                ),
                posting_on__gte=since,
            )
        )
        paid_to_own_account = DepositCapitalizationEvent.objects.select_related(
            'deposit',
        ).filter(
            destination_account_id__in=account_ids,
            posting_on__gte=since,
        )
        own_movements = [
            FinancialMovement(
                effective_on=event.posting_on,
                delta=-event.net if event.reversal_of_id else event.net,
                description=_('Капитализация процентов'),
                account_id=event.deposit.account_id,
            )
            for event in capitalized_on_own_account
        ]
        paid_movements = [
            FinancialMovement(
                effective_on=event.posting_on,
                delta=-event.net if event.reversal_of_id else event.net,
                description=_('Капитализация процентов'),
                account_id=event.destination_account_id,
            )
            for event in paid_to_own_account
            if event.destination_account_id is not None
        ]
        return [*own_movements, *paid_movements]

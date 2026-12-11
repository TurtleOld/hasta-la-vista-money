"""What a user does to one planned date of a recurring operation.

Fulfilling delegates the money to the transaction service — the balance of
an account only ever moves there — and then closes the date in the same
atomic block. Every entry point locks the planned date first, so a double
click or two simultaneous requests create one movement, not two, and link
one movement to one date, never to two.
"""

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction as db_transaction
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
)
from hasta_la_vista_money.recurring.services.planned_match import (
    local_day,
    plan_category_id,
    score_match,
)
from hasta_la_vista_money.recurring.types import MovementCandidates
from hasta_la_vista_money.system.models import AuditOperationKind
from hasta_la_vista_money.system.services.audit_context import audit_operation
from hasta_la_vista_money.system.services.audit_planned_link import (
    record_planned_link_summary,
)
from hasta_la_vista_money.transactions.commands import (
    CreateTransactionCommand,
)
from hasta_la_vista_money.transactions.models import Transaction

if TYPE_CHECKING:
    from hasta_la_vista_money.finance_account.models import Account
    from hasta_la_vista_money.recurring.repositories import (
        PlannedOperationRepository,
    )
    from hasta_la_vista_money.transactions.models import Category
    from hasta_la_vista_money.transactions.protocols.services import (
        TransactionServiceProtocol,
    )
    from hasta_la_vista_money.users.models import User


class PlannedOperationActionService:
    """Confirm, skip, restore, link and unlink one planned date."""

    def __init__(
        self,
        *,
        planned_repository: 'PlannedOperationRepository',
        transaction_service: 'TransactionServiceProtocol',
    ) -> None:
        self._planned_repository = planned_repository
        self._transaction_service = transaction_service

    def candidates(
        self,
        user: 'User',
        planned_id: int,
        search: str = '',
        page: int = 1,
    ) -> MovementCandidates:
        """One page of the movements the owner may link to this date.

        The list is a display, narrowed by ``search`` and walked by
        ``page``; what may actually be linked is decided under a lock in
        :meth:`link`.
        """
        planned = self._owned(user, planned_id)
        return self._planned_repository.list_unclosed_movements(
            planned,
            search,
            page,
        )

    def confirm(
        self,
        user: 'User',
        planned_id: int,
        values: Mapping[str, Any],
    ) -> PlannedOperation:
        """Create the movement the user confirmed and close the date.

        The transaction service opens its own audit operation around the
        movement and the balance it moves, so the history shows a plain
        income or expense there — nothing extra is written for the date.
        """
        return self._conduct(user, planned_id, values)

    def confirm_matching(
        self,
        user: 'User',
        planned_id: int,
        values: Mapping[str, Any],
    ) -> PlannedOperation:
        """Close a date the composer proposed, if the movement still fits.

        The proposal was made from what the user had typed at that moment;
        the amount, the day or the account may have moved by the time the
        form is saved. A pairing that no longer fits would close a date
        with money that never answered it, so the fit is checked again
        under the same lock that closes the date — the form's stale list
        can never pair anything the matcher would not have proposed.
        """
        return self._conduct(
            user,
            planned_id,
            values,
            require_match=True,
        )

    def _conduct(
        self,
        user: 'User',
        planned_id: int,
        values: Mapping[str, Any],
        *,
        require_match: bool = False,
    ) -> PlannedOperation:
        """Create one movement and close the date, under a row lock."""
        with db_transaction.atomic():
            planned = self._locked(user, planned_id)
            self._ensure_waiting(planned)
            self._ensure_account_active(planned, values['account'])
            self._ensure_category_fits(planned, values['category'])
            if require_match:
                self._ensure_match(planned, values)
            movement = self._transaction_service.add_transaction(
                CreateTransactionCommand(
                    user=user,
                    account=values['account'],
                    category=values['category'],
                    amount=values['amount'],
                    transaction_date=values['date'],
                    type_value=planned.recurring.type,
                    description=values.get('description') or '',
                ),
            )
            planned.transaction = movement
            planned.status = PlannedOperationStatus.FULFILLED
            planned.save(update_fields=['transaction', 'status'])
        return planned

    def skip(self, user: 'User', planned_id: int) -> None:
        """Mark a waiting date as skipped; no money is created."""
        with db_transaction.atomic():
            planned = self._locked(user, planned_id)
            self._ensure_waiting(planned)
            planned.status = PlannedOperationStatus.SKIPPED
            planned.save(update_fields=['status'])

    def restore(self, user: 'User', planned_id: int) -> None:
        """Return a skipped date to waiting."""
        with db_transaction.atomic():
            planned = self._locked(user, planned_id)
            if planned.status != PlannedOperationStatus.SKIPPED:
                raise ValidationError(
                    _('Вернуть в ожидаемые можно только пропущенную операцию.'),
                )
            planned.status = PlannedOperationStatus.EXPECTED
            planned.save(update_fields=['status'])

    def link(
        self,
        user: 'User',
        planned_id: int,
        movement_id: int,
    ) -> PlannedOperation:
        """Close a waiting date with an existing movement, one to one.

        The movement is locked before the planned date, the same order an
        edit of that movement takes when its signal releases a date it no
        longer fits: two orders would let each request hold what the other
        waits for.
        """
        return self._link(user, planned_id, movement_id)

    def link_matching(
        self,
        user: 'User',
        planned_id: int,
        movement_id: int,
    ) -> PlannedOperation:
        """Close a date the matcher proposed, if the movement still fits.

        The statement markup proposes a pairing from what its row will be
        posted as; the row may have been decided differently by the moment
        it is posted. A pairing that no longer fits would close a date with
        money that never answered it, so the rule that proposed the pairing
        decides again under the lock that closes the date.
        """
        return self._link(
            user,
            planned_id,
            movement_id,
            require_match=True,
        )

    def _link(
        self,
        user: 'User',
        planned_id: int,
        movement_id: int,
        *,
        require_match: bool = False,
    ) -> PlannedOperation:
        """Close one date with one movement, under a row lock."""
        with (
            db_transaction.atomic(),
            audit_operation(kind=AuditOperationKind.RECURRING_LINK),
        ):
            movement = self._lock_movement(user, movement_id)
            planned = self._locked(user, planned_id)
            self._ensure_waiting(planned)
            self._ensure_linkable(planned, movement)
            if require_match:
                self._ensure_movement_match(planned, movement)
            planned.transaction = movement
            planned.status = PlannedOperationStatus.FULFILLED
            planned.save(update_fields=['transaction', 'status'])
            record_planned_link_summary(
                planned=planned,
                movement=movement,
                linked=True,
            )
        return planned

    def unlink(self, user: 'User', planned_id: int) -> None:
        """Take the link off a closed date, leaving its movement in place."""
        with (
            db_transaction.atomic(),
            audit_operation(kind=AuditOperationKind.RECURRING_UNLINK),
        ):
            planned = self._locked(user, planned_id)
            if planned.status != PlannedOperationStatus.FULFILLED:
                raise ValidationError(
                    _('Отвязать можно только выполненную плановую операцию.'),
                )
            movement = planned.transaction
            planned.transaction = None
            planned.status = PlannedOperationStatus.EXPECTED
            planned.save(update_fields=['transaction', 'status'])
            record_planned_link_summary(
                planned=planned,
                movement=movement,
                linked=False,
            )

    def _owned(self, user: 'User', planned_id: int) -> PlannedOperation:
        """One planned date of this user, or nothing pretending otherwise."""
        planned = (
            PlannedOperation.objects.filter(
                pk=planned_id,
                recurring__user_id=user.pk,
            )
            .select_related('recurring', 'recurring__account', 'transaction')
            .first()
        )
        if planned is None:
            raise PermissionDenied(
                _('Эта плановая операция вам недоступна.'),
            )
        return planned

    def _locked(self, user: 'User', planned_id: int) -> PlannedOperation:
        """The planned row, locked on its own, for the action to mutate it."""
        planned = (
            PlannedOperation.objects.select_for_update(of=('self',))
            .filter(pk=planned_id)
            .select_related(
                'recurring',
                'recurring__account',
                'recurring__category',
                'recurring__user',
                'account',
                'category',
            )
            .first()
        )
        if planned is None or planned.recurring.user_id != user.pk:
            raise PermissionDenied(
                _('Эта плановая операция вам недоступна.'),
            )
        return planned

    def _lock_movement(
        self,
        user: 'User',
        movement_id: int,
    ) -> Transaction:
        """The movement, locked on its own, never together with its account.

        Locking the account here would deadlock against
        :meth:`TransactionService.update_transaction`, which locks the
        movement and then its accounts: one request would hold the account
        the other needs, and wait for the movement the other holds.
        """
        movement = (
            Transaction.objects.select_for_update(of=('self',))
            .select_related('account', 'category')
            .filter(pk=movement_id)
            .first()
        )
        if movement is None or movement.user_id != user.pk:
            raise ValidationError(_('Операция не найдена.'))
        return movement

    @staticmethod
    def _ensure_waiting(planned: PlannedOperation) -> None:
        if planned.status != PlannedOperationStatus.EXPECTED:
            raise ValidationError(
                _('Эта плановая операция уже выполнена или пропущена.'),
            )

    @staticmethod
    def _ensure_account_active(
        planned: PlannedOperation,
        account: 'Account',
    ) -> None:
        """The account must be the owner's, in the planned date's currency."""
        if account.user_id != planned.recurring.user_id:
            raise PermissionDenied(
                _('У вас нет прав на операции с этим счётом.'),
            )
        if account.is_archived:
            raise ValidationError(
                _(
                    'Счёт в архиве. Выберите действующий счёт, '
                    'чтобы провести плановую операцию.',
                ),
            )
        if account.currency != planned.snapshot_currency:
            raise ValidationError(
                _(
                    'Валюта счёта не совпадает с валютой плановой операции.',
                ),
            )

    @staticmethod
    def _ensure_category_fits(
        planned: PlannedOperation,
        category: 'Category',
    ) -> None:
        """The category has to be of the type the schedule repeats.

        A movement carries one type and one category, and they have to
        agree: a date of an expense schedule confirmed with an income
        category would either create the wrong money or break the pair.
        """
        if category.type != planned.recurring.type:
            raise ValidationError(
                _(
                    'Категория должна быть того же типа, '
                    'что и регулярная операция.',
                ),
            )

    @staticmethod
    def _ensure_match(
        planned: PlannedOperation,
        values: Mapping[str, Any],
    ) -> None:
        """The movement must still be the one the proposal was made for.

        Closing a date the matcher never proposed would let the composer
        answer a 1 ₽ movement for a 5 000 ₽ bill, or a bill two weeks late,
        and still call it the same payment. The same rule that proposed the
        pairing decides here, only under the lock.
        """
        PlannedOperationActionService._ensure_fits(
            planned,
            amount=values['amount'],
            category_id=values['category'].pk,
            day=local_day(values['date']),
            account_id=values['account'].pk,
        )

    @staticmethod
    def _ensure_movement_match(
        planned: PlannedOperation,
        movement: Transaction,
    ) -> None:
        """The recorded movement must still be the one proposed for the date.

        The same rule the markup proposed the pairing by, read off the
        movement that was actually posted: an amount, a day or a category
        that moved away from the date closes nothing.
        """
        PlannedOperationActionService._ensure_fits(
            planned,
            amount=movement.amount,
            category_id=movement.category_id,
            day=local_day(movement.date),
            account_id=movement.account_id,
        )

    @staticmethod
    def _ensure_fits(
        planned: PlannedOperation,
        *,
        amount: Decimal,
        category_id: int | None,
        day: date,
        account_id: int,
    ) -> None:
        """The money must be the payment this date is waiting for."""
        account = planned.snapshot_account
        if account is None or account.pk != account_id:
            raise ValidationError(
                _(
                    'Плановая операция запланирована на другой счёт: '
                    'выберите её снова на счёте плана.',
                ),
            )
        score = score_match(
            amount=amount,
            category_id=category_id,
            day=day,
            plan_amount=planned.amount,
            plan_category_id=plan_category_id(planned),
            plan_day=planned.due_date,
        )
        if score is None:
            raise ValidationError(
                _(
                    'Операция больше не подходит к плановой: '
                    'проверьте сумму, дату и категорию.',
                ),
            )

    @staticmethod
    def _ensure_linkable(
        planned: PlannedOperation,
        movement: Transaction,
    ) -> None:
        recurring = planned.recurring
        if movement.type != recurring.type:
            raise ValidationError(
                _(
                    'Операция должна быть того же типа, '
                    'что и регулярная операция.',
                ),
            )
        if movement.account.currency != planned.snapshot_currency:
            raise ValidationError(
                _(
                    'Валюта счёта операции не совпадает с валютой '
                    'плановой операции.',
                ),
            )
        closed_by = (
            PlannedOperation.objects.filter(transaction=movement)
            .exclude(pk=planned.pk)
            .exists()
        )
        if closed_by:
            raise ValidationError(
                _('Эта операция уже связана с другой плановой операцией.'),
            )

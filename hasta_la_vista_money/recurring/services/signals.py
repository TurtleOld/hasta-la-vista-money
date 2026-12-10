"""Keep a planned date honest when its movement is edited or deleted.

A movement closes exactly one planned date, and the pair only makes sense
while the movement still is what the pair claims: the same type as the
recurring operation, on an account in the currency the date was planned
in. A deletion takes the link away with the movement; an edit keeps the
link while the fit holds and releases the date back to waiting when it
stops holding.

The standard edit path is ``TransactionService.update_transaction``, which
saves the movement, so these receivers always run. A queryset update,
``Transaction.objects.filter(...).update(...)``, bypasses them: the only
one in the project clears the bank reference (``source_ref``) and touches
neither type nor account, so it cannot break a link. A future bulk edit of
``type`` or ``account`` must either go through the service or release the
dates itself.
"""

from typing import Any

from django.db.models.signals import post_save, pre_delete
from django.dispatch import receiver

from hasta_la_vista_money.recurring.models import PlannedOperationStatus
from hasta_la_vista_money.recurring.repositories import (
    PlannedOperationRepository,
)
from hasta_la_vista_money.transactions.models import Transaction


@receiver(pre_delete, sender=Transaction)
def release_planned_date_on_delete(
    sender: type[Transaction],
    instance: Transaction,
    **kwargs: Any,
) -> None:
    """Return the date a deleted movement closed back to waiting."""
    del sender, kwargs
    PlannedOperationRepository().release_linked_movement(instance)


@receiver(post_save, sender=Transaction)
def release_planned_date_when_fit_breaks(
    sender: type[Transaction],
    instance: Transaction,
    created: bool = False,
    raw: bool = False,
    **kwargs: Any,
) -> None:
    """Drop the link once the movement stops fitting its planned date."""
    del sender, kwargs
    if created or raw:
        return
    planned = getattr(instance, 'planned_operation', None)
    if planned is None:
        return
    recurring = planned.recurring
    fits = (
        planned.status == PlannedOperationStatus.FULFILLED
        and instance.type == recurring.type
        and instance.account.currency == planned.snapshot_currency
    )
    if fits:
        return
    PlannedOperationRepository().release_linked_movement(instance)

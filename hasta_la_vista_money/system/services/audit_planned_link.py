"""Write-side summary of a manual link between a planned date and a movement.

Linking changes no audited model: the movement keeps its own money and the
planned date is materialised on read, so no signal writes an entry for the
pair itself. This module records the one entry that carries the facts of
the operation — which recurring operation, which date, which movement —
so a manual link or unlink is never invisible in the history.
"""

from datetime import date, datetime
from decimal import Decimal

from django.utils import timezone

from hasta_la_vista_money.recurring.models import PlannedOperation
from hasta_la_vista_money.system.audit_registry import PLANNED_LINK_LABEL
from hasta_la_vista_money.system.models import AuditLog
from hasta_la_vista_money.system.services.audit_context import (
    current_operation_id,
    current_operation_kind,
)
from hasta_la_vista_money.transactions.models import Transaction


def record_planned_link_summary(
    *,
    planned: PlannedOperation,
    movement: Transaction | None,
    linked: bool,
) -> None:
    """Record the one entry describing a manual link or unlink."""
    AuditLog.objects.create(
        user=planned.recurring.user,
        model_name=PLANNED_LINK_LABEL,
        object_pk=str(planned.pk),
        object_name=planned.recurring.name,
        action=AuditLog.Action.UPDATE,
        diff={
            'linked': linked,
            'due_date': _as_date(planned.due_date),
            'amount': _as_money(planned.amount),
            'currency': planned.snapshot_currency,
            'movement_id': movement.pk if movement is not None else None,
            'movement_amount': (
                _as_money(movement.amount) if movement is not None else None
            ),
            'movement_date': (
                _as_date(movement.date) if movement is not None else None
            ),
        },
        operation_id=current_operation_id(),
        kind=current_operation_kind(),
    )


def _as_money(amount: Decimal) -> str:
    return str(amount)


def _as_date(value: date | datetime) -> str:
    if isinstance(value, datetime):
        return timezone.localdate(value).isoformat()
    return value.isoformat()

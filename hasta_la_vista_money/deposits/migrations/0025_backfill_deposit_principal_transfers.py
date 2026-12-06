"""Record already confirmed principal movements as account transfers.

Deposit principal used to reach the finances history only for withdrawals;
funding, top-ups and the principal returned on closure moved balances
silently. This backfill gives every such event the `TransferMoneyLog` row
the deposit service now creates, reusing a matching unlinked transfer when
one was recorded by hand instead of duplicating it.
"""

from datetime import UTC, datetime

from django.db import migrations

PRINCIPAL_EVENT_TYPES = (
    'funding',
    'top_up',
    'withdrawal',
    'planned_closure',
    'early_closure',
)
DEPOSIT_INFLOW_TYPES = ('funding', 'top_up')
EVENT_NOTES = {
    'funding': 'Финансирование вклада.',
    'top_up': 'Пополнение тела вклада.',
    'withdrawal': 'Частичное снятие тела вклада.',
    'planned_closure': 'Возврат тела вклада при закрытии.',
    'early_closure': 'Возврат тела вклада при закрытии.',
}
REVERSAL_NOTE = 'Аннулирование события тела вклада.'


def _transfer_sides(event) -> tuple[int, int] | None:
    """Return the account pair of the transfer an event stands for."""
    deposit_account_id = event.deposit.account_id
    is_inflow = event.type in DEPOSIT_INFLOW_TYPES
    second_account_id = (
        event.source_account_id if is_inflow else event.destination_account_id
    )
    if second_account_id is None:
        return None
    deposit_to_second = is_inflow == (event.reversal_of_id is not None)
    if deposit_to_second:
        return deposit_account_id, second_account_id
    return second_account_id, deposit_account_id


def _matching_transfer(transfer_model, event, from_id: int, to_id: int):
    """Return an unlinked transfer already recording this movement."""
    return (
        transfer_model.objects.filter(
            deposit_principal_event__isnull=True,
            from_account_id=from_id,
            to_account_id=to_id,
            amount=event.amount,
            exchange_date__date=event.effective_on,
        )
        .order_by('pk')
        .first()
    )


def backfill_principal_transfers(apps, _schema_editor):
    """Link every confirmed principal movement to its transfer row."""
    transfer_model = apps.get_model('finance_account', 'TransferMoneyLog')
    event_model = apps.get_model('deposits', 'DepositPrincipalEvent')
    events = (
        event_model.objects.filter(type__in=PRINCIPAL_EVENT_TYPES)
        .select_related('deposit__account')
        .order_by('effective_on', 'pk')
    )
    for event in events.iterator():
        if transfer_model.objects.filter(
            deposit_principal_event_id=event.pk,
        ).exists():
            continue
        sides = _transfer_sides(event)
        if sides is None:
            continue
        from_id, to_id = sides
        existing = _matching_transfer(
            transfer_model,
            event,
            from_id,
            to_id,
        )
        if existing is not None:
            transfer_model.objects.filter(pk=existing.pk).update(
                deposit_principal_event_id=event.pk,
            )
            continue
        transfer_model.objects.create(
            user_id=event.deposit.account.user_id,
            from_account_id=from_id,
            to_account_id=to_id,
            amount=event.amount,
            exchange_date=datetime.combine(
                event.effective_on,
                datetime.min.time(),
                tzinfo=UTC,
            ),
            notes=(
                REVERSAL_NOTE
                if event.reversal_of_id is not None
                else EVENT_NOTES[event.type]
            ),
            deposit_principal_event_id=event.pk,
        )


def unlink_principal_transfers(apps, _schema_editor):
    """Detach the links only; balances never depended on them."""
    transfer_model = apps.get_model('finance_account', 'TransferMoneyLog')
    transfer_model.objects.filter(
        deposit_principal_event__isnull=False,
    ).update(deposit_principal_event=None)


class Migration(migrations.Migration):

    dependencies = [
        ('deposits', '0024_depositinterestforecast_paid_day_bounds'),
        (
            'finance_account',
            '0030_transfer_log_deposit_principal_event',
        ),
    ]

    operations = [
        migrations.RunPython(
            backfill_principal_transfers,
            reverse_code=unlink_principal_transfers,
        ),
    ]

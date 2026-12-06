from django.db import migrations
from django.utils import timezone


def archive_accounts_of_closed_deposits(apps, _schema_editor):
    """Archive the accounts of already closed deposits.

    Closure archives the deposit account; deposits closed before that rule
    kept their zero-balance account in the active list.
    """
    term_model = apps.get_model('deposits', 'DepositTerm')
    account_model = apps.get_model('finance_account', 'Account')
    closed_account_ids = term_model.objects.filter(
        is_current=True,
        closed_on__isnull=False,
    ).values_list('deposit__account_id', flat=True)
    account_model.objects.filter(
        pk__in=closed_account_ids,
        archived_at__isnull=True,
    ).update(archived_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [
        ('finance_account', '0030_transfer_log_deposit_principal_event'),
        ('deposits', '0024_depositinterestforecast_paid_day_bounds'),
    ]

    operations = [
        migrations.RunPython(
            archive_accounts_of_closed_deposits,
            reverse_code=migrations.RunPython.noop,
        ),
    ]

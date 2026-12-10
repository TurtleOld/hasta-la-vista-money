import django.db.models.deletion
from django.db import migrations, models


def fill_snapshots(apps, schema_editor):
    """Copy the schedule's account, category and currency onto its dates."""
    planned = apps.get_model('recurring', 'PlannedOperation')
    for row in planned.objects.select_related('recurring__account').iterator():
        if row.recurring_id is None:
            continue
        row.account_id = row.recurring.account_id
        row.category_id = row.recurring.category_id
        row.currency = row.recurring.account.currency
        row.save(update_fields=['account', 'category', 'currency'])


class Migration(migrations.Migration):

    dependencies = [
        ('finance_account', '0031_archive_accounts_of_closed_deposits'),
        ('recurring', '0001_initial'),
        ('transactions', '0007_statement_identity_fingerprints'),
    ]

    operations = [
        migrations.AddField(
            model_name='recurringoperation',
            name='effective_from',
            field=models.DateField(
                blank=True,
                help_text='Дата, с которой действуют текущие условия расписания.',
                null=True,
                verbose_name='Действует с',
            ),
        ),
        migrations.AddField(
            model_name='plannedoperation',
            name='account',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='planned_operations',
                to='finance_account.account',
                verbose_name='Счёт',
            ),
        ),
        migrations.AddField(
            model_name='plannedoperation',
            name='category',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='planned_operations',
                to='transactions.category',
                verbose_name='Категория',
            ),
        ),
        migrations.AddField(
            model_name='plannedoperation',
            name='currency',
            field=models.CharField(
                default='RUB',
                max_length=3,
                verbose_name='Валюта',
            ),
            preserve_default=False,
        ),
        migrations.RunPython(
            fill_snapshots,
            migrations.RunPython.noop,
        ),
    ]

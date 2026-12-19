from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.state import StateApps
from django.db.models import F


def backfill_failed_at(
    apps: StateApps,
    _schema_editor: BaseDatabaseSchemaEditor,
) -> None:
    log = apps.get_model('receipts', 'ReceiptProcessingLog')
    log.objects.filter(status='failed', failed_at__isnull=True).update(
        failed_at=F('created_at'),
    )


class Migration(migrations.Migration):
    dependencies = [
        ('receipts', '0024_receiptprocessinglog_receipt_cascade'),
    ]

    operations = [
        migrations.AddField(
            model_name='receiptprocessinglog',
            name='failed_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(backfill_failed_at, migrations.RunPython.noop),
    ]

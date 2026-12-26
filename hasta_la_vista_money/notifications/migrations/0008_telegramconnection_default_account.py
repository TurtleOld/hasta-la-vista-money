import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('finance_account', '0001_initial'),
        ('notifications', '0007_notification_occurrence_version'),
    ]

    operations = [
        migrations.AddField(
            model_name='telegramconnection',
            name='default_account',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='telegram_default_connections',
                to='finance_account.account',
                verbose_name='Счёт по умолчанию для Telegram',
            ),
        ),
    ]

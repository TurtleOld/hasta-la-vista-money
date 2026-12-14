import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def mark_initialized(apps, _schema_editor):
    DashboardWidget = apps.get_model('users', 'DashboardWidget')
    DashboardWidgetState = apps.get_model('users', 'DashboardWidgetState')
    user_ids = DashboardWidget.objects.values_list(
        'user_id',
        flat=True,
    ).distinct()
    DashboardWidgetState.objects.bulk_create(
        [
            DashboardWidgetState(user_id=user_id, initialized=True)
            for user_id in user_ids
        ],
        ignore_conflicts=True,
    )


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0039_normalize_merchant_category_keys'),
    ]

    operations = [
        migrations.CreateModel(
            name='DashboardWidgetState',
            fields=[
                (
                    'id',
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name='ID',
                    ),
                ),
                ('initialized', models.BooleanField(default=False)),
                (
                    'user',
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name='dashboard_widget_state',
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
        ),
        migrations.RunPython(mark_initialized, migrations.RunPython.noop),
    ]

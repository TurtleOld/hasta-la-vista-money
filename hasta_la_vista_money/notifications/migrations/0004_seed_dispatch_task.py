from django.db import migrations

PERIODIC_TASK_NAME = 'notifications.dispatch_pending_notifications'
TASK_PATH = 'notifications.dispatch_pending_notifications'
TASK_DESCRIPTION = 'Seeded by notifications.0004_seed_dispatch_task'


def seed_dispatch_task(apps, _schema_editor):
    interval_model = apps.get_model('django_celery_beat', 'IntervalSchedule')
    periodic_model = apps.get_model('django_celery_beat', 'PeriodicTask')
    schedule = (
        interval_model.objects.filter(every=15, period='minutes')
        .order_by('pk')
        .first()
    )
    if schedule is None:
        schedule = interval_model.objects.create(
            every=15,
            period='minutes',
        )
    periodic_model.objects.get_or_create(
        name=PERIODIC_TASK_NAME,
        defaults={
            'task': TASK_PATH,
            'interval': schedule,
            'enabled': True,
            'description': TASK_DESCRIPTION,
        },
    )


def remove_dispatch_task(apps, _schema_editor):
    periodic_model = apps.get_model('django_celery_beat', 'PeriodicTask')
    periodic_model.objects.filter(
        name=PERIODIC_TASK_NAME,
        task=TASK_PATH,
        description=TASK_DESCRIPTION,
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('notifications', '0003_notificationdeliverylog'),
        ('django_celery_beat', '0019_alter_periodictasks_options'),
    ]

    operations = [
        migrations.RunPython(
            seed_dispatch_task,
            remove_dispatch_task,
        ),
    ]

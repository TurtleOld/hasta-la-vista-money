from django.db import migrations

PERIODIC_TASK_NAME = 'notifications.evaluate_obligation_rules'
TASK_PATH = 'notifications.evaluate_obligation_rules'


def seed_obligation_evaluation_task(apps, _schema_editor):
    interval_model = apps.get_model('django_celery_beat', 'IntervalSchedule')
    periodic_model = apps.get_model('django_celery_beat', 'PeriodicTask')
    schedule = (
        interval_model.objects.filter(every=1, period='hours')
        .order_by('pk')
        .first()
    )
    if schedule is None:
        schedule = interval_model.objects.create(
            every=1,
            period='hours',
        )
    periodic_model.objects.get_or_create(
        name=PERIODIC_TASK_NAME,
        defaults={
            'task': TASK_PATH,
            'interval': schedule,
            'enabled': True,
        },
    )


def remove_obligation_evaluation_task(apps, _schema_editor):
    periodic_model = apps.get_model('django_celery_beat', 'PeriodicTask')
    periodic_model.objects.filter(
        name=PERIODIC_TASK_NAME,
        task=TASK_PATH,
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('notifications', '0001_initial'),
        ('django_celery_beat', '0019_alter_periodictasks_options'),
    ]

    operations = [
        migrations.RunPython(
            seed_obligation_evaluation_task,
            remove_obligation_evaluation_task,
        ),
    ]

from django.db import migrations

PERIODIC_TASK_NAME = 'users.cleanup_expired_user_sessions'
TASK_PATH = 'users.cleanup_expired_user_sessions'


def seed_cleanup_task(apps, _schema_editor):
    """Register the daily expired user session cleanup task."""
    crontab_model = apps.get_model('django_celery_beat', 'CrontabSchedule')
    periodic_model = apps.get_model('django_celery_beat', 'PeriodicTask')
    schedule, _created = crontab_model.objects.get_or_create(
        minute='30',
        hour='3',
        day_of_week='*',
        day_of_month='*',
        month_of_year='*',
    )
    periodic_model.objects.get_or_create(
        name=PERIODIC_TASK_NAME,
        defaults={
            'task': TASK_PATH,
            'crontab': schedule,
            'enabled': True,
        },
    )


def remove_cleanup_task(apps, _schema_editor):
    """Remove the expired user session cleanup task on rollback."""
    periodic_model = apps.get_model('django_celery_beat', 'PeriodicTask')
    periodic_model.objects.filter(
        name=PERIODIC_TASK_NAME,
        task=TASK_PATH,
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('users', '0041_user_session'),
        ('django_celery_beat', '0019_alter_periodictasks_options'),
    ]

    operations = [
        migrations.RunPython(seed_cleanup_task, remove_cleanup_task),
    ]

from importlib import import_module

from django.apps import AppConfig


class NotificationsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'hasta_la_vista_money.notifications'
    verbose_name = 'Уведомления'

    def ready(self) -> None:
        import_module('hasta_la_vista_money.notifications.signals')

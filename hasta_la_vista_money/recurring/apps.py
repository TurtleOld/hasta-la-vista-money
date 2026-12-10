from importlib import import_module

from django.apps import AppConfig


class RecurringConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'hasta_la_vista_money.recurring'
    verbose_name = 'Регулярные операции'

    def ready(self) -> None:
        import_module('hasta_la_vista_money.recurring.services.signals')

"""Shared infrastructure models."""

from typing import ClassVar

from django.db import models
from django.utils.translation import gettext_lazy as _


class ProductionCalendarYear(models.Model):
    """Yearly Russian production calendar cached from calendar.kuzyak.in."""

    year = models.PositiveSmallIntegerField(_('Год'), unique=True)
    non_working_days = models.JSONField(_('Нерабочие дни'), default=list)
    working_weekends = models.JSONField(_('Рабочие выходные'), default=list)
    fetched_at = models.DateTimeField(_('Загружен'), auto_now=True)

    class Meta:
        verbose_name = _('Производственный календарь за год')
        verbose_name_plural = _('Производственные календари по годам')
        ordering: ClassVar[list[str]] = ['year']

    def __str__(self) -> str:
        return str(self.year)

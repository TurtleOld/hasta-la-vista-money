import calendar
from datetime import timedelta

from django.db import migrations, models


def _first_period_boundary(
    accrual_starts_on,
    payout_schedule_kind,
    accrual_start_included,
):
    if (
        payout_schedule_kind == 'monthly_first_day'
        and not accrual_start_included
        and accrual_starts_on.day
        == calendar.monthrange(
            accrual_starts_on.year,
            accrual_starts_on.month,
        )[1]
    ):
        return accrual_starts_on + timedelta(days=1), True
    return accrual_starts_on, accrual_start_included


def backfill_paid_day_bounds(apps, _schema_editor):
    """Record the days each existing confirmed payout actually covered."""
    forecast_model = apps.get_model('deposits', 'DepositInterestForecast')
    one_day = timedelta(days=1)
    confirmed = forecast_model.objects.filter(confirmed=True).select_related(
        'term',
    )
    for forecast in confirmed.iterator():
        term = forecast.term
        first_start, first_included = _first_period_boundary(
            accrual_starts_on=(
                term.interest_accrual_starts_on or term.opened_on
            ),
            payout_schedule_kind=term.payout_schedule_kind,
            accrual_start_included=term.accrual_start_included,
        )
        starts_on = forecast.period_starts_on
        if starts_on == first_start and not first_included:
            starts_on += one_day
        ends_on = forecast.period_ends_on
        if ends_on == term.matures_on and not term.accrual_end_included:
            ends_on -= one_day
        forecast_model.objects.filter(pk=forecast.pk).update(
            paid_starts_on=starts_on,
            paid_ends_on=ends_on,
        )


class Migration(migrations.Migration):
    dependencies = [
        ('deposits', '0023_depositinterestforecast_skipped'),
    ]

    operations = [
        migrations.AddField(
            model_name='depositinterestforecast',
            name='paid_starts_on',
            field=models.DateField(
                blank=True,
                null=True,
                verbose_name='Оплачен со дня',
            ),
        ),
        migrations.AddField(
            model_name='depositinterestforecast',
            name='paid_ends_on',
            field=models.DateField(
                blank=True,
                null=True,
                verbose_name='Оплачен по день',
            ),
        ),
        migrations.RunPython(
            backfill_paid_day_bounds,
            reverse_code=None,
        ),
    ]

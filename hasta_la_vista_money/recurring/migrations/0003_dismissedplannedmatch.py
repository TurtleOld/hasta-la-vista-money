import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("recurring", "0002_plannedoperation_account_and_currency"),
        ("transactions", "0007_statement_identity_fingerprints"),
    ]

    operations = [
        migrations.CreateModel(
            name="DismissedPlannedMatch",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "planned_operation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="dismissed_matches",
                        to="recurring.plannedoperation",
                        verbose_name="Плановая операция",
                    ),
                ),
                (
                    "transaction",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="dismissed_planned_matches",
                        to="transactions.transaction",
                        verbose_name="Операция",
                    ),
                ),
            ],
            options={
                "verbose_name": "Отклонённое совпадение",
                "verbose_name_plural": "Отклонённые совпадения",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("planned_operation", "transaction"),
                        name="unique_dismissed_planned_match",
                    )
                ],
            },
        ),
    ]

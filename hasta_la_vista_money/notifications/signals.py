from django.db.models import Model
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.notifications.services.hooks import (
    schedule_budget_rule_evaluation,
    schedule_group_budget_rule_evaluation,
)
from hasta_la_vista_money.transactions.models import Transaction


@receiver(post_save, sender=Transaction)
@receiver(post_delete, sender=Transaction)
def schedule_budget_limit_on_transaction(
    sender: type[Model],
    instance: Transaction,
    **kwargs: object,
) -> None:
    del sender, kwargs
    schedule_budget_rule_evaluation(instance.user_id)


@receiver(post_save, sender=Budget)
@receiver(post_delete, sender=Budget)
def schedule_budget_limit_on_budget(
    sender: type[Model],
    instance: Budget,
    **kwargs: object,
) -> None:
    del sender, kwargs
    if instance.user_id is not None:
        schedule_budget_rule_evaluation(instance.user_id)
    elif instance.group_id is not None:
        schedule_group_budget_rule_evaluation(instance.group_id)

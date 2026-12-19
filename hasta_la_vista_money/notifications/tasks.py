from typing import Any

import structlog
from celery import shared_task
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants

logger = structlog.get_logger(__name__)


def _evaluate_obligation_rules() -> dict[str, int]:
    service: Any = (
        ApplicationContainer().notifications.notification_evaluation_service()
    )
    result: dict[str, int] = service.evaluate_all(now=timezone.now())
    logger.info(
        'notification_obligation_rules_evaluated',
        **result,
    )
    return result


evaluate_obligation_rules = shared_task(
    name=constants.NOTIFICATION_EVALUATION_TASK_NAME,
)(_evaluate_obligation_rules)

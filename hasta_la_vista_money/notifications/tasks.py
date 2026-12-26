from typing import Any

import structlog
from celery import shared_task

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.users.models import User

logger = structlog.get_logger(__name__)


def _evaluate_obligation_rules() -> dict[str, int]:
    service: Any = (
        ApplicationContainer().notifications.notification_evaluation_service()
    )
    result: dict[str, int] = service.evaluate_all()
    logger.info(
        'notification_obligation_rules_evaluated',
        **result,
    )
    return result


evaluate_obligation_rules = shared_task(
    name=constants.NOTIFICATION_EVALUATION_TASK_NAME,
)(_evaluate_obligation_rules)


def _evaluate_rule_for_user(user_id: int, kind: str) -> int:
    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is None:
        return 0
    service: Any = (
        ApplicationContainer().notifications.notification_evaluation_service()
    )
    result: int = service.evaluate_user(user, kinds={kind})
    logger.info(
        'notification_rule_evaluated',
        user_id=user_id,
        kind=kind,
        notifications=result,
    )
    return result


evaluate_rule_for_user = shared_task(
    name=constants.NOTIFICATION_RULE_EVALUATION_TASK_NAME,
)(_evaluate_rule_for_user)


def _dispatch_pending_notifications() -> dict[str, int]:
    service: Any = (
        ApplicationContainer().notifications.notification_dispatch_service()
    )
    result: dict[str, int] = service.dispatch_pending()
    logger.info(
        'notifications_dispatched',
        **result,
    )
    return result


dispatch_pending_notifications = shared_task(
    name=constants.NOTIFICATION_DISPATCH_TASK_NAME,
)(_dispatch_pending_notifications)


def _process_telegram_receipt_photo(
    chat_id: int,
    file_id: str,
    caption: str = '',
    declared_size: int | None = None,
) -> None:
    service: Any = (
        ApplicationContainer().notifications.telegram_receipt_service()
    )
    service.process_incoming_photo(
        chat_id=chat_id,
        file_id=file_id,
        caption=caption,
        declared_size=declared_size,
    )


process_telegram_receipt_photo = shared_task(
    name=constants.TELEGRAM_PROCESS_RECEIPT_PHOTO_TASK_NAME,
)(_process_telegram_receipt_photo)


def _notify_telegram_receipt_result(processing_log_id: int) -> None:
    service: Any = (
        ApplicationContainer().notifications.telegram_receipt_service()
    )
    service.notify_processing_result(processing_log_id)


notify_telegram_receipt_result = shared_task(
    name=constants.TELEGRAM_NOTIFY_RECEIPT_RESULT_TASK_NAME,
)(_notify_telegram_receipt_result)

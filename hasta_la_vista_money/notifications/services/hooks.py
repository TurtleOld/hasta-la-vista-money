# ruff: noqa: PLC0415

import structlog
from django.conf import settings
from django.db import transaction

from hasta_la_vista_money import constants
from hasta_la_vista_money.notifications.models import Notification

logger = structlog.get_logger(__name__)


def _dispatch_rule(user_id: int, kind: str) -> None:
    # shortcut: unit tests run without a broker and override IS_TESTING when
    # they assert the scheduled task call.
    if getattr(settings, 'IS_TESTING', False):
        return
    try:
        # The task imports the application container, which imports this hook.
        from hasta_la_vista_money.notifications.tasks import (
            evaluate_rule_for_user,
        )

        evaluate_rule_for_user.delay(user_id, kind)
    except Exception:
        logger.exception(
            'notification_rule_dispatch_failed',
            user_id=user_id,
            kind=kind,
        )


def _budget_recipient_ids(user_id: int) -> list[int]:
    from hasta_la_vista_money.users.models import User
    from hasta_la_vista_money.users.services.groups import (
        readable_users,
    )

    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is None:
        return []
    members = readable_users(user, constants.FAMILY_SCOPE)
    return sorted({member.pk for member in members if member.is_active})


def schedule_rule_evaluation(user_id: int, kind: str) -> None:
    if kind == Notification.Kind.BUDGET_LIMIT:

        def dispatch_budget() -> None:
            for recipient_id in _budget_recipient_ids(user_id):
                _dispatch_rule(recipient_id, kind)

        transaction.on_commit(dispatch_budget)
        return

    transaction.on_commit(lambda: _dispatch_rule(user_id, kind))


def schedule_budget_rule_evaluation(user_id: int) -> None:
    schedule_rule_evaluation(user_id, Notification.Kind.BUDGET_LIMIT)


def schedule_group_budget_rule_evaluation(group_id: int) -> None:
    def dispatch_budget() -> None:
        from hasta_la_vista_money.users.models import FamilyGroupMembership

        member_ids = FamilyGroupMembership.objects.filter(
            group_id=group_id,
            user__is_active=True,
        ).values_list('user_id', flat=True)
        for member_id in sorted(set(member_ids)):
            _dispatch_rule(member_id, Notification.Kind.BUDGET_LIMIT)

    transaction.on_commit(dispatch_budget)


def schedule_receipt_error_evaluation(user_id: int) -> None:
    schedule_rule_evaluation(user_id, Notification.Kind.RECEIPT_ERROR)


def schedule_statement_issue_evaluation(user_id: int) -> None:
    schedule_rule_evaluation(user_id, Notification.Kind.STATEMENT_ISSUE)

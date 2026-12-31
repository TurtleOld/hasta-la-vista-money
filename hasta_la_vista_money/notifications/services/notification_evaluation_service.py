from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime
from typing import TYPE_CHECKING

import structlog
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.timezones import local_date
from hasta_la_vista_money.notifications.models import (
    FamilyTelegramChat,
    Notification,
    NotificationPreference,
)
from hasta_la_vista_money.notifications.types import RuleNotification
from hasta_la_vista_money.users.models import User
from hasta_la_vista_money.users.services.groups import readable_users

if TYPE_CHECKING:
    from hasta_la_vista_money.notifications.protocols import (
        NotificationServiceProtocol,
        ObligationRuleProtocol,
    )

logger = structlog.get_logger(__name__)


class NotificationEvaluationService:
    def __init__(
        self,
        notification_service: 'NotificationServiceProtocol',
        rules: Sequence['ObligationRuleProtocol'],
    ) -> None:
        self.notification_service = notification_service
        self.rules = tuple(rules)

    @staticmethod
    def _has_active_family_alert_chat(user: User) -> bool:
        return FamilyTelegramChat.objects.filter(
            group__family_memberships__user=user,
            is_active=True,
            send_family_alerts=True,
        ).exists()

    def _should_include_family(
        self,
        user: User,
        rule: 'ObligationRuleProtocol',
        preference: NotificationPreference,
    ) -> bool:
        if not rule.family_enabled:
            return False
        if preference.include_family_critical:
            return True
        return (
            rule.kind in constants.TELEGRAM_FAMILY_ALERT_KINDS
            and self._has_active_family_alert_chat(user)
        )

    def evaluate_user(
        self,
        user: User,
        *,
        now: datetime | None = None,
        kinds: Collection[str] | None = None,
    ) -> int:
        selected_rules = [
            rule for rule in self.rules if kinds is None or rule.kind in kinds
        ]
        produced = 0
        for rule in selected_rules:
            current = now if now is not None else timezone.now()
            today = local_date(user, current)
            preference = self.notification_service.get_preferences(user)
            include_family = self._should_include_family(
                user,
                rule,
                preference,
            )
            if getattr(preference, rule.preference_flag):
                family_users = (
                    readable_users(user, constants.FAMILY_SCOPE)
                    if include_family
                    else [user]
                )
                other_family_users = [
                    member for member in family_users if member.pk != user.pk
                ]
                self._prepare_rule(
                    user=user,
                    rule=rule,
                    preference=preference,
                    today=today,
                    current=current,
                    family_users=family_users,
                    other_family_users=other_family_users,
                    include_family=include_family,
                )
            with self._kind_lock(user.pk, rule.kind):
                current = now if now is not None else timezone.now()
                today = local_date(user, current)
                self.notification_service.reactivate_expired_snoozes(
                    user,
                    now=current,
                )
                preference = self.notification_service.get_preferences(user)
                include_family = self._should_include_family(
                    user,
                    rule,
                    preference,
                )
                family_users = (
                    readable_users(user, constants.FAMILY_SCOPE)
                    if include_family
                    else [user]
                )
                other_family_users = [
                    member for member in family_users if member.pk != user.pk
                ]
                produced += self._evaluate_rule(
                    user=user,
                    rule=rule,
                    preference=preference,
                    today=today,
                    current=current,
                    family_users=family_users,
                    other_family_users=other_family_users,
                    include_family=include_family,
                )
        return produced

    @staticmethod
    def _prepare_rule(
        *,
        user: User,
        rule: 'ObligationRuleProtocol',
        preference: NotificationPreference,
        today: date,
        current: datetime,
        family_users: list[User],
        other_family_users: list[User],
        include_family: bool,
    ) -> None:
        prepare = getattr(rule, 'prepare', None)
        if prepare is None:
            return
        prepare(
            [user],
            preference,
            today,
            now=current,
            is_family=False,
        )
        if not include_family:
            return
        if rule.aggregates_owners:
            if len(family_users) > 1:
                prepare(
                    sorted(family_users, key=lambda member: member.pk),
                    preference,
                    today,
                    now=current,
                    is_family=True,
                )
        elif other_family_users:
            prepare(
                sorted(other_family_users, key=lambda member: member.pk),
                preference,
                today,
                now=current,
                is_family=True,
            )

    @contextmanager
    def _kind_lock(self, user_id: int, kind: str) -> Iterator[None]:
        with transaction.atomic():
            if connection.vendor == 'postgresql':
                with connection.cursor() as cursor:
                    cursor.execute(
                        'SELECT pg_advisory_xact_lock(hashtext(%s), %s)',
                        [kind, user_id],
                    )
            else:
                NotificationPreference.objects.select_for_update().filter(
                    user_id=user_id,
                ).first()
            yield

    def _evaluate_rule(
        self,
        *,
        user: User,
        rule: 'ObligationRuleProtocol',
        preference: NotificationPreference,
        today: date,
        current: datetime,
        family_users: list[User],
        other_family_users: list[User],
        include_family: bool,
    ) -> int:
        if not getattr(preference, rule.preference_flag):
            self.notification_service.resolve_missing(
                user,
                rule.kind,
                set(),
                now=current,
            )
            return 0
        produced = 0
        active_keys: set[str] = set()
        for candidate in rule.evaluate(
            [user],
            preference,
            today,
            now=current,
            is_family=False,
        ):
            self._upsert(
                user,
                candidate,
                key=candidate.dedup_key,
                message=candidate.message,
                masked_message=candidate.masked_message,
                payload=dict(candidate.payload),
                now=current,
            )
            active_keys.add(candidate.dedup_key)
            produced += 1
        if include_family:
            produced += self._evaluate_family(
                user=user,
                rule=rule,
                preference=preference,
                today=today,
                family_users=family_users,
                other_family_users=other_family_users,
                active_keys=active_keys,
                now=current,
            )
        self.notification_service.resolve_missing(
            user,
            rule.kind,
            active_keys,
            now=current,
        )
        return produced

    @staticmethod
    def _is_family_critical(candidate: RuleNotification) -> bool:
        return candidate.is_critical

    @staticmethod
    def _candidate_member_ids(
        candidate: RuleNotification,
        default_member_ids: list[int],
    ) -> list[int]:
        raw_member_ids = candidate.payload.get('family_member_ids')
        if not isinstance(raw_member_ids, (list, tuple)):
            return default_member_ids
        member_ids = sorted(
            {
                member_id
                for member_id in raw_member_ids
                if isinstance(member_id, int)
                and not isinstance(member_id, bool)
            },
        )
        return member_ids or default_member_ids

    @staticmethod
    def _family_action(
        candidate: RuleNotification,
    ) -> tuple[str, str]:
        if candidate.kind == Notification.Kind.CREDIT_CARD_GRACE:
            return (
                reverse('finance_account:list'),
                str(_('Открыть счёт')),
            )
        return candidate.action_url, candidate.action_label

    def _evaluate_family(
        self,
        *,
        user: User,
        rule: 'ObligationRuleProtocol',
        preference: 'NotificationPreference',
        today: date,
        family_users: list[User],
        other_family_users: list[User],
        active_keys: set[str],
        now: datetime,
    ) -> int:
        produced = 0
        if rule.aggregates_owners:
            if len(family_users) <= 1:
                return produced
            member_usernames = {
                member.pk: member.username for member in family_users
            }
            default_member_ids = sorted(member_usernames)
            for candidate in rule.evaluate(
                family_users,
                preference,
                today,
                now=now,
                is_family=True,
            ):
                if not self._is_family_critical(candidate):
                    continue
                key = f'family:{candidate.dedup_key}'
                action_url, action_label = self._family_action(candidate)
                family_member_ids = self._candidate_member_ids(
                    candidate,
                    default_member_ids,
                )
                prefix_name = ', '.join(
                    sorted(
                        member_usernames.get(member_id, str(member_id))
                        for member_id in family_member_ids
                    ),
                )
                payload: dict[str, object] = {
                    **candidate.payload,
                    'is_family': True,
                    'family_member_ids': family_member_ids,
                }
                if candidate.owner is not None:
                    payload['owner_id'] = candidate.owner.pk
                self._upsert(
                    user,
                    candidate,
                    key=key,
                    message=f'{prefix_name}: {candidate.message}',
                    masked_message=(
                        f'{prefix_name}: {candidate.masked_message}'
                    ),
                    payload=payload,
                    action_url=action_url,
                    action_label=action_label,
                    now=now,
                )
                active_keys.add(key)
                produced += 1
            return produced
        if not other_family_users:
            return produced
        for candidate in rule.evaluate(
            other_family_users,
            preference,
            today,
            now=now,
            is_family=True,
        ):
            owner = candidate.owner
            if owner is None or owner.pk == user.pk:
                continue
            if not self._is_family_critical(candidate):
                continue
            key = f'family:{owner.pk}:{candidate.dedup_key}'
            owner_label = owner.username
            action_url, action_label = self._family_action(candidate)
            self._upsert(
                user,
                candidate,
                key=key,
                message=f'{owner_label}: {candidate.message}',
                masked_message=f'{owner_label}: {candidate.masked_message}',
                payload={
                    **candidate.payload,
                    'is_family': True,
                    'owner_id': owner.pk,
                    'family_member_ids': [owner.pk],
                },
                action_url=action_url,
                action_label=action_label,
                now=now,
            )
            active_keys.add(key)
            produced += 1
        return produced

    def _upsert(
        self,
        user: User,
        candidate: RuleNotification,
        *,
        key: str,
        message: str,
        masked_message: str,
        payload: dict[str, object],
        now: datetime,
        action_url: str | None = None,
        action_label: str | None = None,
    ) -> None:
        self.notification_service.upsert_notification(
            user,
            kind=candidate.kind,
            severity=candidate.severity,
            dedup_key=key,
            title=candidate.title,
            message=message,
            masked_message=masked_message,
            action_url=(
                candidate.action_url if action_url is None else action_url
            ),
            action_label=(
                candidate.action_label if action_label is None else action_label
            ),
            currency=candidate.currency,
            payload=payload,
            now=now,
        )

    def evaluate_all(
        self,
        *,
        batch_size: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, int]:
        size = batch_size or constants.NOTIFICATION_EVALUATION_BATCH_SIZE
        processed = 0
        failed = 0
        produced = 0
        last_pk = 0
        while True:
            batch_ids = list(
                User.objects.filter(
                    pk__gt=last_pk,
                    is_active=True,
                )
                .order_by('pk')
                .values_list('pk', flat=True)[:size],
            )
            if not batch_ids:
                break
            last_pk = batch_ids[-1]
            for user in User.objects.filter(pk__in=batch_ids).order_by('pk'):
                try:
                    produced += self.evaluate_user(user, now=now)
                    processed += 1
                except Exception:
                    failed += 1
                    logger.exception(
                        'notification_evaluation_user_failed',
                        user_id=user.pk,
                    )
        return {
            'users': processed,
            'failed': failed,
            'notifications': produced,
        }

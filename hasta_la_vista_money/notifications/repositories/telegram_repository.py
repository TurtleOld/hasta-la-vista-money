from datetime import date, datetime

from django.db import IntegrityError, transaction
from django.db.models import QuerySet

from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.notifications.models import (
    TelegramCallbackEvent,
    TelegramConnection,
    TelegramLinkToken,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User


class TelegramConnectionRepository:
    def get_by_user(self, user: 'User') -> TelegramConnection | None:
        return (
            TelegramConnection.objects.select_related(
                'default_account',
                'last_receipt_account',
            )
            .filter(user=user)
            .first()
        )

    def get_active_by_user(self, user: 'User') -> TelegramConnection | None:
        return (
            TelegramConnection.objects.select_related(
                'default_account',
                'last_receipt_account',
            )
            .filter(
                user=user,
                is_active=True,
                chat_id__isnull=False,
            )
            .first()
        )

    def get_active_personal_by_user(
        self,
        user: 'User',
    ) -> TelegramConnection | None:
        return (
            TelegramConnection.objects.select_related(
                'default_account',
                'last_receipt_account',
            )
            .filter(
                user=user,
                is_active=True,
                chat_id__gt=0,
            )
            .first()
        )

    def get_by_chat_id(self, chat_id: int) -> TelegramConnection | None:
        return (
            TelegramConnection.objects.select_related(
                'user',
                'default_account',
                'last_receipt_account',
            )
            .filter(chat_id=chat_id)
            .first()
        )

    def get_user_id_by_chat_id(self, chat_id: int) -> int | None:
        return (
            TelegramConnection.objects.filter(chat_id=chat_id)
            .values_list('user_id', flat=True)
            .first()
        )

    def bind_chat(
        self,
        user: 'User',
        *,
        chat_id: int,
        telegram_username: str,
        now: datetime,
    ) -> TelegramConnection | None:
        clean_username = telegram_username.strip().lstrip('@')[
            : constants.TELEGRAM_USERNAME_MAX_LENGTH
        ]
        existing_for_chat = (
            TelegramConnection.objects.select_for_update(of=('self',))
            .order_by('pk')
            .filter(chat_id=chat_id)
            .first()
        )
        if existing_for_chat is not None and (
            existing_for_chat.user_id != user.pk
        ):
            return None
        try:
            connection, _ = TelegramConnection.objects.update_or_create(
                user=user,
                defaults={
                    'chat_id': chat_id,
                    'telegram_username': clean_username,
                    'is_active': True,
                    'connected_at': now,
                },
            )
        except IntegrityError:
            return None
        return connection

    def disconnect_user(self, user: 'User') -> bool:
        deleted, _ = TelegramConnection.objects.filter(user=user).delete()
        return deleted > 0

    def deactivate_by_chat_id(self, chat_id: int) -> bool:
        updated = TelegramConnection.objects.filter(
            chat_id=chat_id,
            is_active=True,
        ).update(is_active=False)
        return updated > 0

    def set_last_receipt_account(self, user: 'User', account_id: int) -> None:
        TelegramConnection.objects.filter(
            user=user,
            is_active=True,
            chat_id__gt=0,
        ).update(last_receipt_account_id=account_id)

    def stop_by_chat_id(self, chat_id: int) -> 'User | None':
        connection = (
            TelegramConnection.objects.select_for_update(of=('self',))
            .select_related('user')
            .order_by('pk')
            .filter(chat_id=chat_id)
            .first()
        )
        if connection is None:
            return None
        if connection.is_active:
            connection.is_active = False
            connection.save(update_fields=['is_active', 'updated_at'])
        return connection.user


class TelegramLinkTokenRepository:
    def create(
        self,
        user: 'User',
        *,
        token_hash: str,
        expires_at: datetime,
    ) -> TelegramLinkToken:
        return TelegramLinkToken.objects.create(
            user=user,
            token_hash=token_hash,
            expires_at=expires_at,
        )

    def invalidate_unused_for_user(
        self,
        user: 'User',
        now: datetime,
    ) -> int:
        return TelegramLinkToken.objects.filter(
            user=user,
            used_at__isnull=True,
        ).update(used_at=now)

    def get_user_id_by_token_hash(self, token_hash: str) -> int | None:
        return (
            TelegramLinkToken.objects.filter(token_hash=token_hash)
            .values_list('user_id', flat=True)
            .first()
        )

    def consume(
        self,
        token_hash: str,
        now: datetime,
    ) -> TelegramLinkToken | None:
        token = (
            TelegramLinkToken.objects.select_for_update(of=('self',))
            .select_related('user')
            .order_by('pk')
            .filter(
                token_hash=token_hash,
                used_at__isnull=True,
                expires_at__gt=now,
            )
            .first()
        )
        if token is None:
            return None
        token.used_at = now
        token.save(update_fields=['used_at'])
        return token


class TelegramCallbackEventRepository:
    def claim(
        self,
        *,
        callback_query_id: str,
        chat_id: int,
        action: str,
        notification_id: int | None,
    ) -> bool:
        try:
            with transaction.atomic():
                _, created = TelegramCallbackEvent.objects.get_or_create(
                    callback_query_id=callback_query_id,
                    defaults={
                        'chat_id': chat_id,
                        'action': action,
                        'notification_id': notification_id,
                    },
                )
                return created
        except IntegrityError:
            return False


class TelegramCommandRepository:
    def has_family_group(self, user: 'User') -> bool:
        return FamilyGroupMembership.objects.filter(user=user).exists()

    def get_active_accounts(self, users: list[User]) -> QuerySet[Account]:
        return (
            Account.objects.filter(user__in=users, archived_at__isnull=True)
            .select_related('user')
            .order_by('type_account', 'currency', 'name_account', 'pk')
        )

    def get_expense_categories(self, users: list[User]) -> list[Category]:
        return list(
            Category.objects.filter(
                user__in=users,
                type=TransactionType.EXPENSE,
                parent_category__isnull=True,
            )
            .select_related('user')
            .order_by('name', 'pk'),
        )

    def get_budget_currencies(
        self,
        users: list[User],
        *,
        period: date,
    ) -> list[str]:
        return list(
            Budget.objects.filter(user__in=users, period=period)
            .values_list('currency', flat=True)
            .distinct()
            .order_by('currency'),
        )

    def get_active_currencies(self, users: list[User]) -> list[str]:
        return list(
            Account.objects.filter(user__in=users, archived_at__isnull=True)
            .values_list('currency', flat=True)
            .distinct()
            .order_by('currency'),
        )

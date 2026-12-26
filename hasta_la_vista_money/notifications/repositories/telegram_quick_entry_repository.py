from django.contrib.postgres.search import TrigramSimilarity
from django.db.models import Count, Q

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import Category, Transaction
from hasta_la_vista_money.users.models import MerchantCategory, User


class TelegramQuickEntryRepository:
    def get_regular_accounts(self, user: User) -> list[Account]:
        return list(
            Account.objects.by_user(user)
            .available_for_regular_operations()
            .order_by('name_account', 'pk'),
        )

    def get_account_for_user(
        self,
        user: User,
        account_id: int,
    ) -> Account | None:
        return (
            Account.objects.by_user(user)
            .available_for_regular_operations()
            .filter(pk=account_id)
            .first()
        )

    def get_last_used_account_id(
        self,
        user: User,
        *,
        exclude_credit: bool = False,
    ) -> int | None:
        qs = Transaction.objects.filter(
            user=user,
            account__archived_at__isnull=True,
        ).exclude(account__type_account=constants.ACCOUNT_TYPE_DEPOSIT)
        if exclude_credit:
            qs = qs.exclude(
                account__type_account__in=constants.CREDIT_ACCOUNT_TYPES,
            )
        return (
            qs.order_by('-date', '-pk')
            .values_list('account_id', flat=True)
            .first()
        )

    def get_category_by_exact_name(
        self,
        user: User,
        *,
        type_value: str,
        name: str,
    ) -> Category | None:
        return Category.objects.filter(
            user=user,
            type=type_value,
            system_kind='',
            name__iexact=name.strip(),
        ).first()

    def get_merchant_rule_category(
        self,
        user: User,
        *,
        type_value: str,
        key: str,
    ) -> Category | None:
        rule = (
            MerchantCategory.objects.select_related('category')
            .filter(
                user=user,
                transaction_type=type_value,
                merchant_key=key,
                mode=MerchantCategory.Mode.REMEMBER,
                category__user=user,
                category__type=type_value,
                category__system_kind='',
            )
            .first()
        )
        return rule.category if rule is not None else None

    def get_similar_categories(
        self,
        user: User,
        *,
        type_value: str,
        query: str,
        limit: int = 2,
    ) -> list[tuple[Category, float]]:
        rows = (
            Category.objects.filter(
                user=user,
                type=type_value,
                system_kind='',
            )
            .annotate(similarity=TrigramSimilarity('name', query))
            .filter(similarity__gt=0)
            .order_by('-similarity', 'name', 'pk')[:limit]
        )
        return [(cat, float(cat.similarity)) for cat in rows]

    def get_frequent_categories(
        self,
        user: User,
        *,
        type_value: str,
        limit: int,
    ) -> list[Category]:
        return list(
            Category.objects.filter(
                user=user,
                type=type_value,
                system_kind='',
            )
            .annotate(
                tx_count=Count(
                    'transactions',
                    filter=Q(transactions__user=user),
                ),
            )
            .order_by('-tx_count', 'name', 'pk')[:limit],
        )

    def get_category_for_user(
        self,
        user: User,
        *,
        category_id: int,
        type_value: str,
    ) -> Category | None:
        return Category.objects.filter(
            user=user,
            pk=category_id,
            type=type_value,
            system_kind='',
        ).first()

    def get_transaction_for_user(
        self,
        user: User,
        *,
        transaction_id: int,
    ) -> Transaction | None:
        return (
            Transaction.objects.select_related('account', 'category')
            .filter(user=user, pk=transaction_id)
            .first()
        )

"""ORM access for the merchant category rules of one user."""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from django.contrib.postgres.search import TrigramSimilarity
from django.db.models import Q
from django.db.models.functions import Lower
from django.utils import timezone

from hasta_la_vista_money.transactions.models import Category
from hasta_la_vista_money.users.models import MerchantCategory

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from django.db.models import QuerySet


class SimilarRule(NamedTuple):
    """A rule of the user and its similarity to a searched merchant key."""

    merchant_key: str
    category_id: int
    category_name: str
    similarity: float


class MerchantCategoryRepository:
    """Read, search and persist the merchant rules of one user."""

    def rules_by_key(
        self,
        *,
        user_id: int,
        keys: Collection[str],
        transaction_types: Collection[str],
        for_update: bool = False,
    ) -> dict[tuple[str, str], MerchantCategory]:
        """Return the exact rules of the requested keys, one query total.

        Args:
            user_id: Owner of the rules.
            keys: Merchant keys to read.
            transaction_types: Directions of the operations.
            for_update: Lock the rules for the rest of the transaction, so
                a decision taken on them cannot race their own change.

        Returns:
            Rules keyed by merchant key and transaction type.
        """
        if not keys or not transaction_types:
            return {}
        rules = MerchantCategory.objects.filter(
            user_id=user_id,
            merchant_key__in=keys,
            transaction_type__in=transaction_types,
        ).select_related('category')
        if for_update:
            rules = rules.select_for_update(of=('self',)).order_by('pk')
        return {
            (rule.merchant_key, rule.transaction_type): rule for rule in rules
        }

    def find_similar(
        self,
        *,
        user_id: int,
        targets: Sequence[tuple[str, str]],
    ) -> dict[tuple[str, str], list[SimilarRule]]:
        """Return the rules close to every target key in one query.

        PostgreSQL ``pg_trgm`` scores all requested keys at once, so the
        number of queries stays the same for a page of any length. The
        similarity operator on ``lower(merchant_key)`` keeps the trigram
        index usable; under the default ``pg_trgm.similarity_threshold`` it
        selects a superset of ``MERCHANT_SIMILARITY_MINIMUM``, so the caller
        still receives the whole middle zone of similarity.
        """
        keys = list(dict.fromkeys(key for key, _ in targets if key))
        transaction_types = {
            transaction_type for _, transaction_type in targets
        }
        if not keys or not transaction_types:
            return {}
        aliases = {
            f'similarity_{index}': TrigramSimilarity(
                Lower('merchant_key'),
                key.lower(),
            )
            for index, key in enumerate(keys)
        }
        trigram_matches = Q()
        for key in keys:
            trigram_matches |= Q(lowered_key__trigram_similar=key.lower())
        rows = list(
            MerchantCategory.objects.filter(
                user_id=user_id,
                transaction_type__in=transaction_types,
                mode=MerchantCategory.Mode.REMEMBER,
                category__system_kind='',
            )
            .annotate(lowered_key=Lower('merchant_key'), **aliases)
            .filter(trigram_matches)
            .values(
                'merchant_key',
                'transaction_type',
                'category_id',
                'category__name',
                *aliases,
            ),
        )
        matched: dict[tuple[str, str], list[SimilarRule]] = {}
        for key, transaction_type in dict.fromkeys(targets):
            if not key:
                continue
            alias = f'similarity_{keys.index(key)}'
            matched[key, transaction_type] = sorted(
                (
                    SimilarRule(
                        merchant_key=str(row['merchant_key']),
                        category_id=int(row['category_id']),
                        category_name=str(row['category__name']),
                        similarity=float(row[alias]),
                    )
                    for row in rows
                    if row['transaction_type'] == transaction_type
                    and row[alias]
                ),
                key=lambda rule: (-rule.similarity, rule.merchant_key),
            )
        return matched

    def categories_by_name(
        self,
        *,
        user_id: int,
        names: Collection[str],
        transaction_types: Collection[str],
    ) -> dict[tuple[str, str], tuple[int, str]]:
        """Return own regular categories by lowercased name and type.

        Bank wording carries its own casing, so names are compared
        case-insensitively in one query.
        """
        lowered = {name.strip().lower() for name in names if name.strip()}
        if not lowered or not transaction_types:
            return {}
        rows = (
            Category.objects.filter(
                user_id=user_id,
                system_kind='',
                type__in=transaction_types,
            )
            .annotate(lowered_name=Lower('name'))
            .filter(lowered_name__in=lowered)
            .values_list('id', 'name', 'type', 'lowered_name')
        )
        return {
            (str(lowered_name), str(transaction_type)): (
                int(category_id),
                str(name),
            )
            for category_id, name, transaction_type, lowered_name in rows
        }

    def list_for_user(
        self,
        *,
        user_id: int,
        search: str = '',
        transaction_type: str = '',
    ) -> QuerySet[MerchantCategory]:
        """Return the rules of the user ordered by merchant key.

        Args:
            user_id: Owner of the rules.
            search: Part of a merchant key to keep; empty keeps every key.
            transaction_type: Direction to keep; empty keeps both.

        Returns:
            Rules matching every given filter.
        """
        rules = MerchantCategory.objects.filter(user_id=user_id)
        if search:
            rules = rules.filter(merchant_key__icontains=search)
        if transaction_type:
            rules = rules.filter(transaction_type=transaction_type)
        return rules.select_related('category').order_by('merchant_key')

    def categories_by_type(
        self,
        *,
        user_id: int,
        transaction_types: Collection[str],
    ) -> dict[str, list[tuple[int, str]]]:
        """Return own regular categories grouped by transaction type.

        Args:
            user_id: Owner of the categories.
            transaction_types: Directions to offer categories for.

        Returns:
            ``(id, name)`` pairs of every requested type, one query total.
        """
        options: dict[str, list[tuple[int, str]]] = {
            transaction_type: [] for transaction_type in transaction_types
        }
        if not options:
            return options
        rows = (
            Category.objects.filter(
                user_id=user_id,
                type__in=options,
                system_kind='',
            )
            .order_by('name')
            .values_list('type', 'id', 'name')
        )
        for transaction_type, category_id, name in rows:
            options[str(transaction_type)].append((int(category_id), str(name)))
        return options

    def get_rule(self, *, user_id: int, rule_id: int) -> MerchantCategory:
        """Return one rule of the user.

        Raises:
            MerchantCategory.DoesNotExist: The user owns no such rule.
        """
        rule = (
            MerchantCategory.objects.filter(pk=rule_id, user_id=user_id)
            .select_related('category')
            .first()
        )
        if rule is None:
            raise MerchantCategory.DoesNotExist
        return rule

    def save_rule(
        self,
        *,
        user_id: int,
        merchant_key: str,
        transaction_type: str,
        mode: str,
        category_id: int | None,
    ) -> MerchantCategory:
        """Store the memory policy of one merchant, replacing the old one."""
        rule, _ = MerchantCategory.objects.update_or_create(
            user_id=user_id,
            merchant_key=merchant_key,
            transaction_type=transaction_type,
            defaults={'mode': mode, 'category_id': category_id},
        )
        return rule

    def update_rule(
        self,
        *,
        user_id: int,
        rule_id: int,
        mode: str,
        category_id: int | None,
    ) -> MerchantCategory:
        """Rewrite the policy of an existing rule.

        Raises:
            MerchantCategory.DoesNotExist: The rule disappeared meanwhile,
                so the update neither recreates it nor leaves a stale row.
        """
        updated = MerchantCategory.objects.filter(
            pk=rule_id,
            user_id=user_id,
        ).update(
            mode=mode,
            category_id=category_id,
            updated_at=timezone.now(),
        )
        if not updated:
            raise MerchantCategory.DoesNotExist
        return self.get_rule(user_id=user_id, rule_id=rule_id)

    def delete_rule(self, rule: MerchantCategory) -> None:
        """Delete one rule."""
        rule.delete()

    def delete_rule_by_key(
        self,
        *,
        user_id: int,
        merchant_key: str,
        transaction_type: str,
    ) -> bool:
        """Delete the rule of one merchant, reporting whether it existed."""
        deleted, _ = MerchantCategory.objects.filter(
            user_id=user_id,
            merchant_key=merchant_key,
            transaction_type=transaction_type,
        ).delete()
        return bool(deleted)

"""Suggest categories for statement rows from the merchant rules of a user.

The service answers one page of statement rows at once. Every lookup is a
fixed number of queries per page, never one query per row, and the strict
priority of the answer stops the search as soon as the user has already
decided about the merchant.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.transactions.models import Category
from hasta_la_vista_money.users.models import (
    BankStatementRow,
    MerchantCategory,
)
from hasta_la_vista_money.users.services.merchant_key import (
    is_universal_marketplace,
    merchant_key,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from django.db.models import QuerySet

    from hasta_la_vista_money.users.repositories.merchant_category_repository import (  # noqa: E501
        MerchantCategoryRepository,
        SimilarRule,
    )


class MerchantSuggestionSource:
    """Where the suggested category of one statement row comes from."""

    EXACT_RULE: Final = 'exact_rule'
    SIMILAR_MERCHANT: Final = 'similar_merchant'
    BANK_HINT: Final = 'bank_hint'
    ALWAYS_ASK: Final = 'always_ask'
    UNIVERSAL_MERCHANT: Final = 'universal_merchant'
    NONE: Final = 'none'


class MerchantMemoryPolicy:
    """What posting one row does with the memory of its merchant."""

    REMEMBER: Final = 'remember'
    ONCE: Final = 'once'
    ALWAYS_ASK: Final = 'always_ask'
    VALUES: Final = frozenset({REMEMBER, ONCE, ALWAYS_ASK})


@dataclass(frozen=True)
class MerchantRowQuery:
    """One statement row asking for a category suggestion."""

    row_id: int
    merchant_key: str
    transaction_type: str
    bank_hint: str = ''


@dataclass(frozen=True)
class MerchantCandidate:
    """A merchant rule close enough to the row to be offered as a choice."""

    merchant_key: str
    category_id: int
    category_name: str
    similarity: float


@dataclass(frozen=True)
class MerchantSuggestion:
    """What the service can say about the category of one statement row."""

    row_id: int
    source: str
    category_id: int | None = None
    category_name: str = ''
    can_bulk_post: bool = False
    is_ambiguous: bool = False
    candidates: tuple[MerchantCandidate, ...] = ()
    matched_key: str = ''
    is_universal: bool = False


class MerchantCategorizationService:
    """Suggest and manage the merchant category memory of one user."""

    def __init__(
        self,
        category_repository: MerchantCategoryRepository,
    ) -> None:
        """Initialise the service with its merchant rule repository.

        Args:
            category_repository: Repository of merchant category rules.
        """
        self._category_repository = category_repository

    def suggest(
        self,
        *,
        user_id: int,
        rows: Sequence[MerchantRowQuery],
    ) -> dict[int, MerchantSuggestion]:
        """Suggest a category for every row, in a fixed number of queries.

        Args:
            user_id: Owner of the rules the suggestion comes from.
            rows: Statement rows of one page.

        Returns:
            Suggestions keyed by row id: an exact remembered rule, a
            similar merchant to confirm, a bank hint naming an existing
            category, or no suggestion at all.
        """
        if not rows:
            return {}
        resolved = self.exact_suggestions(user_id=user_id, rows=rows)
        pending = [
            row
            for row in rows
            if resolved[row.row_id].source == MerchantSuggestionSource.NONE
        ]
        if not pending:
            return resolved
        similar = self._category_repository.find_similar(
            user_id=user_id,
            targets=[
                (row.merchant_key, row.transaction_type) for row in pending
            ],
        )
        hints = self._category_repository.categories_by_name(
            user_id=user_id,
            names={row.bank_hint for row in pending if row.bank_hint},
            transaction_types={row.transaction_type for row in pending},
        )
        for row in pending:
            suggestion = self._similar_suggestion(
                row,
                similar.get((row.merchant_key, row.transaction_type), []),
            )
            resolved[row.row_id] = suggestion or self._hint_suggestion(
                row,
                hints,
            )
        return resolved

    def exact_suggestions(
        self,
        *,
        user_id: int,
        rows: Sequence[MerchantRowQuery],
        for_update: bool = False,
    ) -> dict[int, MerchantSuggestion]:
        """Suggest from the proven rules only, in one query.

        A universal marketplace keeps its stored category, but never as
        something the whole page may be posted with: its category changes
        from purchase to purchase.

        Args:
            user_id: Owner of the rules the suggestion comes from.
            rows: Statement rows of one page.
            for_update: Lock the rules for the rest of the transaction, so
                a caller acting on them cannot race their own change.

        Returns:
            Suggestions keyed by row id: an exact remembered rule, a
            merchant that asks for a choice, a universal marketplace or no
            suggestion at all.
        """
        if not rows:
            return {}
        rules = self._category_repository.rules_by_key(
            user_id=user_id,
            keys={row.merchant_key for row in rows if row.merchant_key},
            transaction_types={row.transaction_type for row in rows},
            for_update=for_update,
        )
        resolved: dict[int, MerchantSuggestion] = {}
        for row in rows:
            universal = bool(row.merchant_key) and is_universal_marketplace(
                row.merchant_key,
            )
            rule = rules.get((row.merchant_key, row.transaction_type))
            if rule is None:
                resolved[row.row_id] = MerchantSuggestion(
                    row_id=row.row_id,
                    source=(
                        MerchantSuggestionSource.UNIVERSAL_MERCHANT
                        if universal
                        else MerchantSuggestionSource.NONE
                    ),
                    is_universal=universal,
                )
                continue
            if rule.mode == MerchantCategory.Mode.ALWAYS_ASK:
                resolved[row.row_id] = MerchantSuggestion(
                    row_id=row.row_id,
                    source=MerchantSuggestionSource.ALWAYS_ASK,
                    matched_key=rule.merchant_key,
                    is_universal=universal,
                )
                continue
            resolved[row.row_id] = MerchantSuggestion(
                row_id=row.row_id,
                source=MerchantSuggestionSource.EXACT_RULE,
                category_id=rule.category_id,
                category_name=str(rule.category) if rule.category_id else '',
                can_bulk_post=not universal,
                matched_key=rule.merchant_key,
                is_universal=universal,
            )
        return resolved

    def apply_policy(
        self,
        *,
        user_id: int,
        merchant_key: str,
        transaction_type: str,
        category_id: int | None,
        policy: str,
    ) -> MerchantCategory | None:
        """Store what posting one row does with the memory of its merchant.

        Args:
            user_id: Owner of the rule.
            merchant_key: Merchant key as read from the statement.
            transaction_type: Direction of the operation.
            category_id: Category of the posted operation, if it has one.
            policy: ``remember``, ``once`` or ``always_ask``. Any other
                value keeps the stored rule as it is, so an unreadable
                choice never rewrites the memory of a merchant.

        Returns:
            The stored rule, or ``None`` when the policy stores nothing.

        Raises:
            ValidationError: The key identifies no merchant, the
                transaction type is unknown, or the remembered category is
                missing, foreign or of another transaction type.
        """
        if policy == MerchantMemoryPolicy.ALWAYS_ASK:
            return self.ask_always(
                user_id=user_id,
                merchant_key=merchant_key,
                transaction_type=transaction_type,
            )
        if policy != MerchantMemoryPolicy.REMEMBER or category_id is None:
            return None
        return self.remember_category(
            user_id=user_id,
            merchant_key=merchant_key,
            transaction_type=transaction_type,
            category_id=category_id,
        )

    def remember_category(
        self,
        *,
        user_id: int,
        merchant_key: str,
        transaction_type: str,
        category_id: int,
    ) -> MerchantCategory:
        """Remember one category for a merchant of the user.

        Args:
            user_id: Owner of the rule.
            merchant_key: Merchant key as read from the statement.
            transaction_type: Direction of the remembered operations.
            category_id: Category of the user to remember.

        Returns:
            The stored rule.

        Raises:
            ValidationError: The key identifies no merchant, or the category
                belongs to another user or to another transaction type.
        """
        key = _rule_key(merchant_key)
        _transaction_type(transaction_type)
        category = _owned_category(user_id, category_id, transaction_type)
        return self._category_repository.save_rule(
            user_id=user_id,
            merchant_key=key,
            transaction_type=transaction_type,
            mode=MerchantCategory.Mode.REMEMBER,
            category_id=category.pk,
        )

    def ask_always(
        self,
        *,
        user_id: int,
        merchant_key: str,
        transaction_type: str,
    ) -> MerchantCategory:
        """Ask for the category of a merchant every time it appears.

        Args:
            user_id: Owner of the rule.
            merchant_key: Merchant key as read from the statement.
            transaction_type: Direction of the operations.

        Returns:
            The stored rule without a category.

        Raises:
            ValidationError: The key identifies no merchant.
        """
        key = _rule_key(merchant_key)
        _transaction_type(transaction_type)
        return self._category_repository.save_rule(
            user_id=user_id,
            merchant_key=key,
            transaction_type=transaction_type,
            mode=MerchantCategory.Mode.ALWAYS_ASK,
            category_id=None,
        )

    def skip(
        self,
        *,
        user_id: int,
        merchant_key: str,
        transaction_type: str,
    ) -> MerchantCategory | None:
        """Post one row without changing the remembered policy.

        Args:
            user_id: Owner of the rule.
            merchant_key: Merchant key as read from the statement.
            transaction_type: Direction of the operations.

        Returns:
            The rule as it stays after the operation, or ``None`` when the
            merchant had no rule to begin with.

        Raises:
            ValidationError: The key identifies no merchant, or the
                transaction type is unknown.
        """
        key = _rule_key(merchant_key)
        _transaction_type(transaction_type)
        return self._category_repository.rules_by_key(
            user_id=user_id,
            keys={key},
            transaction_types={transaction_type},
        ).get((key, transaction_type))

    def forget_rule(
        self,
        *,
        user_id: int,
        merchant_key: str,
        transaction_type: str,
    ) -> bool:
        """Stop remembering a merchant, reporting whether a rule existed.

        Args:
            user_id: Owner of the rule.
            merchant_key: Merchant key as read from the statement.
            transaction_type: Direction of the operations.

        Returns:
            ``True`` when the rule of that merchant was removed.

        Raises:
            ValidationError: The key identifies no merchant.
        """
        return self._category_repository.delete_rule_by_key(
            user_id=user_id,
            merchant_key=_rule_key(merchant_key),
            transaction_type=transaction_type,
        )

    def list_rules(
        self,
        *,
        user_id: int,
        search: str = '',
        transaction_type: str = '',
    ) -> QuerySet[MerchantCategory]:
        """Return the merchant rules of the user, ordered by key.

        Args:
            user_id: Owner of the rules.
            search: Part of a merchant key to keep.
            transaction_type: Direction to keep; empty keeps both.

        Returns:
            Rules matching every given filter.
        """
        return self._category_repository.list_for_user(
            user_id=user_id,
            search=search.strip(),
            transaction_type=transaction_type,
        )

    def category_options(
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
            ``(id, name)`` pairs of every requested type.
        """
        return self._category_repository.categories_by_type(
            user_id=user_id,
            transaction_types=transaction_types,
        )

    def update_rule(
        self,
        *,
        user_id: int,
        rule_id: int,
        category_id: int | None = None,
        mode: str | None = None,
    ) -> MerchantCategory:
        """Change the policy of one rule of the user.

        Args:
            user_id: Owner of the rule.
            rule_id: Rule to change.
            category_id: New category; the current one is kept when omitted.
            mode: New mode; the current one is kept when omitted.

        Returns:
            The stored rule.

        Raises:
            MerchantCategory.DoesNotExist: The user owns no such rule.
            ValidationError: The category is missing, foreign, or belongs to
                another transaction type, or the mode is unknown.
        """
        rule = self._category_repository.get_rule(
            user_id=user_id,
            rule_id=rule_id,
        )
        target_mode = mode or rule.mode
        if target_mode not in MerchantCategory.Mode.values:
            raise ValidationError(_('Неизвестный режим правила продавца.'))
        if target_mode == MerchantCategory.Mode.ALWAYS_ASK:
            return self._category_repository.update_rule(
                user_id=user_id,
                rule_id=rule.pk,
                mode=target_mode,
                category_id=None,
            )
        target_category_id = (
            category_id if category_id is not None else rule.category_id
        )
        if target_category_id is None:
            raise ValidationError(
                _('Укажите категорию для запоминания продавца.'),
            )
        category = _owned_category(
            user_id,
            target_category_id,
            rule.transaction_type,
        )
        return self._category_repository.update_rule(
            user_id=user_id,
            rule_id=rule.pk,
            mode=target_mode,
            category_id=category.pk,
        )

    def delete_rule(self, *, user_id: int, rule_id: int) -> None:
        """Delete one rule of the user.

        Args:
            user_id: Owner of the rule.
            rule_id: Rule to delete.

        Raises:
            MerchantCategory.DoesNotExist: The user owns no such rule.
        """
        self._category_repository.delete_rule(
            self._category_repository.get_rule(
                user_id=user_id,
                rule_id=rule_id,
            ),
        )

    def _similar_suggestion(
        self,
        row: MerchantRowQuery,
        rules: Sequence[SimilarRule],
    ) -> MerchantSuggestion | None:
        candidates = [
            rule
            for rule in rules
            if rule.similarity >= constants.MERCHANT_SIMILARITY_MINIMUM
        ]
        if not candidates:
            return None
        leader = candidates[0]
        rival = next(
            (
                rule
                for rule in candidates[1:]
                if rule.category_id != leader.category_id
            ),
            None,
        )
        confident = (
            leader.similarity >= constants.MERCHANT_SIMILARITY_CONFIDENT
            and (
                rival is None
                or leader.similarity - rival.similarity
                >= constants.MERCHANT_SIMILARITY_LEAD
            )
        )
        if confident:
            return MerchantSuggestion(
                row_id=row.row_id,
                source=MerchantSuggestionSource.SIMILAR_MERCHANT,
                category_id=leader.category_id,
                category_name=leader.category_name,
                matched_key=leader.merchant_key,
            )
        best_per_category: dict[int, SimilarRule] = {}
        for rule in candidates:
            best_per_category.setdefault(rule.category_id, rule)
        return MerchantSuggestion(
            row_id=row.row_id,
            source=MerchantSuggestionSource.SIMILAR_MERCHANT,
            is_ambiguous=True,
            candidates=tuple(
                MerchantCandidate(
                    merchant_key=rule.merchant_key,
                    category_id=rule.category_id,
                    category_name=rule.category_name,
                    similarity=rule.similarity,
                )
                for rule in list(best_per_category.values())[
                    : constants.MERCHANT_SIMILARITY_CANDIDATES
                ]
            ),
        )

    def _hint_suggestion(
        self,
        row: MerchantRowQuery,
        hints: Mapping[tuple[str, str], tuple[int, str]],
    ) -> MerchantSuggestion:
        found = (
            hints.get((row.bank_hint.strip().lower(), row.transaction_type))
            if row.bank_hint
            else None
        )
        if found is None:
            return MerchantSuggestion(
                row_id=row.row_id,
                source=MerchantSuggestionSource.NONE,
            )
        category_id, category_name = found
        return MerchantSuggestion(
            row_id=row.row_id,
            source=MerchantSuggestionSource.BANK_HINT,
            category_id=category_id,
            category_name=category_name,
        )


def _transaction_type(value: str) -> str:
    if value not in BankStatementRow.TransactionType.values:
        raise ValidationError(_('Неизвестный тип операции.'))
    return value


def _rule_key(merchant_key_text: str) -> str:
    key = merchant_key(merchant_key_text)
    if not key:
        raise ValidationError(
            _('Не удалось определить продавца по этой записи.'),
        )
    return key


def _owned_category(
    user_id: int,
    category_id: int,
    transaction_type: str,
) -> Category:
    category = Category.objects.filter(
        pk=category_id,
        user_id=user_id,
    ).first()
    if category is None:
        raise ValidationError(_('Категория не найдена'))
    if category.system_kind:
        raise ValidationError(
            _('Системную категорию нельзя назначить правилу продавца.'),
        )
    if category.type != transaction_type:
        raise ValidationError(
            _('Категория не соответствует типу операции.'),
        )
    return category

"""Tests for merchant category memory rules and statement suggestions."""

from typing import TYPE_CHECKING, ClassVar

from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext

from config.containers import ApplicationContainer
from hasta_la_vista_money.receipts.models import ProductCategory
from hasta_la_vista_money.transactions.models import (
    Category,
    SystemCategoryKind,
)
from hasta_la_vista_money.users.models import (
    FamilyGroupMembership,
    MerchantCategory,
    User,
)
from hasta_la_vista_money.users.services.merchant_categorization import (
    MerchantRowQuery,
    MerchantSuggestion,
    MerchantSuggestionSource,
)

ALWAYS_ASK = 'always_ask'

if TYPE_CHECKING:
    from hasta_la_vista_money.users.protocols.services import (
        MerchantCategorizationServiceProtocol,
    )


class MerchantCategorizationFixture(TestCase):
    user: ClassVar[User]
    other_user: ClassVar[User]
    groceries: ClassVar[Category]
    pharmacy: ClassVar[Category]
    cashback: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='merchant-categorization',
            password='pass',  # nosec B106: test-only password
        )
        cls.other_user = User.objects.create_user(
            username='merchant-categorization-other',
            password='pass',  # nosec B106: test-only password
        )
        cls.groceries = Category.objects.create(
            user=cls.user,
            name='Продукты',
            type='expense',
        )
        cls.pharmacy = Category.objects.create(
            user=cls.user,
            name='Аптека',
            type='expense',
        )
        cls.cashback = Category.objects.create(
            user=cls.user,
            name='Кэшбэк',
            type='income',
        )

    def setUp(self) -> None:
        self.service: MerchantCategorizationServiceProtocol = (
            ApplicationContainer().users.merchant_categorization_service()
        )

    def _rule(
        self,
        merchant_key: str = 'PYATEROCHKA',
        transaction_type: str = 'expense',
        category: Category | None = None,
        user: User | None = None,
    ) -> MerchantCategory:
        return MerchantCategory.objects.create(
            user=user or self.user,
            merchant_key=merchant_key,
            transaction_type=transaction_type,
            category=category or self.groceries,
        )

    def _ask_always_rule(
        self,
        merchant_key: str = 'PYATEROCHKA',
        transaction_type: str = 'expense',
        user: User | None = None,
    ) -> MerchantCategory:
        return MerchantCategory.objects.create(
            user=user or self.user,
            merchant_key=merchant_key,
            transaction_type=transaction_type,
            category=None,
            mode=MerchantCategory.Mode.ALWAYS_ASK,
        )

    def _row(
        self,
        row_id: int = 1,
        merchant_key: str = 'PYATEROCHKA',
        transaction_type: str = 'expense',
        bank_hint: str = '',
    ) -> MerchantRowQuery:
        return MerchantRowQuery(
            row_id=row_id,
            merchant_key=merchant_key,
            transaction_type=transaction_type,
            bank_hint=bank_hint,
        )

    def _suggest(
        self,
        *rows: MerchantRowQuery,
        user: User | None = None,
    ) -> dict[int, MerchantSuggestion]:
        return self.service.suggest(
            user_id=(user or self.user).pk,
            rows=list(rows),
        )

    def _suggestion(
        self,
        row: MerchantRowQuery,
        *,
        user: User | None = None,
    ) -> MerchantSuggestion:
        return self._suggest(row, user=user)[row.row_id]


class MerchantCategoryPolicyTest(MerchantCategorizationFixture):
    def test_rule_remembers_category_by_default(self) -> None:
        rule = self._rule()

        self.assertEqual(rule.mode, MerchantCategory.Mode.REMEMBER)

    def test_remember_rule_requires_category(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            MerchantCategory.objects.create(
                user=self.user,
                merchant_key='PYATEROCHKA',
                transaction_type='expense',
            )

    def test_always_ask_rule_forbids_category(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            MerchantCategory.objects.create(
                user=self.user,
                merchant_key='PYATEROCHKA',
                transaction_type='expense',
                category=self.groceries,
                mode=MerchantCategory.Mode.ALWAYS_ASK,
            )

    def test_always_ask_rule_keeps_no_category(self) -> None:
        rule = self._ask_always_rule()

        self.assertEqual(rule.mode, MerchantCategory.Mode.ALWAYS_ASK)
        self.assertIsNone(rule.category_id)

    def test_trigram_index_covers_lowercased_merchant_key(self) -> None:
        with connection.cursor() as cursor:
            cursor.execute(
                'SELECT indexdef FROM pg_indexes WHERE indexname = %s',
                ['merchant_category_key_trgm'],
            )
            row = cursor.fetchone()

        if row is None:
            self.fail('trigram index is missing')
        indexdef = row[0].lower()
        self.assertIn('using gin', indexdef)
        self.assertIn('gin_trgm_ops', indexdef)
        self.assertIn('lower', indexdef)


class MerchantSuggestionExactRuleTest(MerchantCategorizationFixture):
    def test_remember_rule_prefills_category_for_bulk_post(self) -> None:
        self._rule()

        suggestion = self._suggestion(self._row())

        self.assertEqual(suggestion.source, MerchantSuggestionSource.EXACT_RULE)
        self.assertEqual(suggestion.category_id, self.groceries.pk)
        self.assertTrue(suggestion.can_bulk_post)
        self.assertFalse(suggestion.is_ambiguous)

    def test_rules_stay_inside_one_transaction_type(self) -> None:
        self._rule(transaction_type='expense', category=self.groceries)

        suggestion = self._suggestion(self._row(transaction_type='income'))

        self.assertEqual(suggestion.source, MerchantSuggestionSource.NONE)
        self.assertIsNone(suggestion.category_id)
        self.assertFalse(suggestion.can_bulk_post)

    def test_income_rule_prefills_income_category(self) -> None:
        self._rule(
            merchant_key='CASHBACK',
            transaction_type='income',
            category=self.cashback,
        )

        suggestion = self._suggestion(
            self._row(merchant_key='CASHBACK', transaction_type='income'),
        )

        self.assertEqual(suggestion.source, MerchantSuggestionSource.EXACT_RULE)
        self.assertEqual(suggestion.category_id, self.cashback.pk)

    def test_always_ask_rule_blocks_similar_and_bank_hints(self) -> None:
        self._ask_always_rule()
        self._rule(merchant_key='PYATEROCHKA M')

        suggestion = self._suggestion(self._row(bank_hint='Продукты'))

        self.assertEqual(suggestion.source, MerchantSuggestionSource.ALWAYS_ASK)
        self.assertIsNone(suggestion.category_id)
        self.assertFalse(suggestion.can_bulk_post)
        self.assertEqual(suggestion.candidates, ())

    def test_universal_marketplace_asks_for_choice(self) -> None:
        self._rule(merchant_key='MAGNIT')

        suggestion = self._suggestion(
            self._row(merchant_key='OZON', bank_hint='Продукты'),
        )

        self.assertEqual(
            suggestion.source,
            MerchantSuggestionSource.UNIVERSAL_MERCHANT,
        )
        self.assertIsNone(suggestion.category_id)
        self.assertFalse(suggestion.can_bulk_post)

    def test_universal_marketplace_rule_is_never_bulk_posted(self) -> None:
        self._rule(merchant_key='OZON')

        suggestion = self._suggestion(self._row(merchant_key='OZON'))

        self.assertEqual(suggestion.source, MerchantSuggestionSource.EXACT_RULE)
        self.assertEqual(suggestion.category_id, self.groceries.pk)
        self.assertFalse(suggestion.can_bulk_post)
        self.assertTrue(suggestion.is_universal)

    def test_exact_suggestions_need_no_similarity_search(self) -> None:
        self._rule()
        recorder = CaptureQueriesContext(connection)

        with recorder:
            found = self.service.exact_suggestions(
                user_id=self.user.pk,
                rows=[
                    self._row(),
                    self._row(row_id=2, merchant_key=''),
                    self._row(row_id=3, merchant_key='OZON'),
                ],
            )

        self.assertEqual(found[1].source, MerchantSuggestionSource.EXACT_RULE)
        self.assertEqual(found[2].source, MerchantSuggestionSource.NONE)
        self.assertEqual(
            found[3].source,
            MerchantSuggestionSource.UNIVERSAL_MERCHANT,
        )
        similarity_searches = [
            query['sql']
            for query in recorder.captured_queries
            if " % '" in query['sql']
        ]
        self.assertEqual(similarity_searches, [])

    def test_exact_suggestions_lock_the_rules_only_on_request(self) -> None:
        self._rule()
        row = self._row()

        with transaction.atomic():
            plain = CaptureQueriesContext(connection)
            with plain:
                self.service.exact_suggestions(
                    user_id=self.user.pk,
                    rows=[row],
                )
            locked = CaptureQueriesContext(connection)
            with locked:
                self.service.exact_suggestions(
                    user_id=self.user.pk,
                    rows=[row],
                    for_update=True,
                )

        self.assertEqual(
            [
                query['sql']
                for query in plain.captured_queries
                if 'FOR UPDATE' in query['sql']
            ],
            [],
        )
        locking_queries = [
            query['sql']
            for query in locked.captured_queries
            if 'users_merchantcategory' in query['sql']
            and 'FOR UPDATE' in query['sql']
        ]
        self.assertEqual(len(locking_queries), 1)
        self.assertIn('ORDER BY', locking_queries[0])

    def test_empty_key_never_matches_a_rule(self) -> None:
        self._rule(merchant_key='')

        suggestion = self._suggestion(self._row(merchant_key=''))

        self.assertEqual(suggestion.source, MerchantSuggestionSource.NONE)


class MerchantSuggestionSimilarityTest(MerchantCategorizationFixture):
    def test_close_key_offers_its_category_for_confirmation(self) -> None:
        self._rule(merchant_key='PYATEROCHKA M', category=self.groceries)

        suggestion = self._suggestion(self._row(merchant_key='PYATEROCHKA'))

        self.assertEqual(
            suggestion.source,
            MerchantSuggestionSource.SIMILAR_MERCHANT,
        )
        self.assertEqual(suggestion.category_id, self.groceries.pk)
        self.assertFalse(suggestion.can_bulk_post)
        self.assertFalse(suggestion.is_ambiguous)

    def test_close_keys_of_one_category_stay_confident(self) -> None:
        self._rule(merchant_key='APTEKA GORZDRAV 1', category=self.pharmacy)
        self._rule(merchant_key='APTEKA GORZDRAV 2', category=self.pharmacy)

        suggestion = self._suggestion(self._row(merchant_key='APTEKA GORZDRAV'))

        self.assertEqual(
            suggestion.source,
            MerchantSuggestionSource.SIMILAR_MERCHANT,
        )
        self.assertEqual(suggestion.category_id, self.pharmacy.pk)
        self.assertFalse(suggestion.is_ambiguous)

    def test_competing_categories_ask_for_an_explicit_choice(self) -> None:
        self._rule(merchant_key='APTEKA GORZDRAV 1', category=self.pharmacy)
        self._rule(merchant_key='APTEKA GORZDRAV 2', category=self.groceries)

        suggestion = self._suggestion(self._row(merchant_key='APTEKA GORZDRAV'))

        self.assertTrue(suggestion.is_ambiguous)
        self.assertIsNone(suggestion.category_id)
        self.assertFalse(suggestion.can_bulk_post)
        self.assertEqual(
            {candidate.category_id for candidate in suggestion.candidates},
            {self.pharmacy.pk, self.groceries.pk},
        )

    def test_rival_category_beyond_the_candidate_limit_is_ambiguous(
        self,
    ) -> None:
        for index in range(1, 4):
            self._rule(
                merchant_key=f'APTEKA GORZDRAV {index}',
                category=self.pharmacy,
            )
        self._rule(merchant_key='APTEKA GORZDRAV 4', category=self.groceries)

        suggestion = self._suggestion(
            self._row(merchant_key='APTEKA GORZDRAV'),
        )

        self.assertTrue(suggestion.is_ambiguous)
        self.assertIsNone(suggestion.category_id)
        self.assertFalse(suggestion.can_bulk_post)
        self.assertEqual(
            {candidate.category_id for candidate in suggestion.candidates},
            {self.pharmacy.pk, self.groceries.pk},
        )

    def test_middle_similarity_zone_is_ambiguous(self) -> None:
        self._rule(merchant_key='LENTA SUPER', category=self.groceries)

        suggestion = self._suggestion(self._row(merchant_key='LENTA'))

        self.assertTrue(suggestion.is_ambiguous)
        self.assertIsNone(suggestion.category_id)
        self.assertEqual(len(suggestion.candidates), 1)

    def test_distant_key_falls_through_to_bank_hint(self) -> None:
        self._rule(merchant_key='LENTA SUPER', category=self.pharmacy)

        suggestion = self._suggestion(
            self._row(merchant_key='KOFEYNYA SHTOL', bank_hint='Продукты'),
        )

        self.assertEqual(suggestion.source, MerchantSuggestionSource.BANK_HINT)
        self.assertEqual(suggestion.category_id, self.groceries.pk)

    def test_similarity_search_filters_with_the_trigram_operator(self) -> None:
        self._rule(merchant_key='PYATEROCHKA M')
        recorder = CaptureQueriesContext(connection)

        with recorder:
            self._suggestion(self._row(merchant_key='PYATEROCHKA'))

        similarity_sql = [
            query['sql']
            for query in recorder.captured_queries
            if 'users_merchantcategory' in query['sql']
        ]
        if not similarity_sql:
            self.fail('no merchant category query was made')
        sql = similarity_sql[-1]
        self.assertIn('LOWER(', sql.upper())
        self.assertIn(" % '", sql)

    def test_always_ask_rules_never_compete_as_similar(self) -> None:
        self._ask_always_rule('APTEKA GORZDRAV')

        suggestion = self._suggestion(
            self._row(merchant_key='APTEKA GORZDRAV 1'),
        )

        self.assertEqual(suggestion.source, MerchantSuggestionSource.NONE)


class MerchantSuggestionBankHintTest(MerchantCategorizationFixture):
    def test_existing_category_becomes_a_bank_hint(self) -> None:
        animals = Category.objects.create(
            user=self.user,
            name='Животные',
            type='expense',
        )

        suggestion = self._suggestion(
            self._row(merchant_key='ZOOMAG', bank_hint='животные'),
        )

        self.assertEqual(suggestion.source, MerchantSuggestionSource.BANK_HINT)
        self.assertEqual(suggestion.category_id, animals.pk)
        self.assertFalse(suggestion.can_bulk_post)

    def test_bank_hint_never_creates_a_category(self) -> None:
        before = Category.objects.filter(user=self.user).count()

        suggestion = self._suggestion(
            self._row(merchant_key='ZOOMAG', bank_hint='Зоотовары'),
        )

        self.assertEqual(suggestion.source, MerchantSuggestionSource.NONE)
        self.assertEqual(
            Category.objects.filter(user=self.user).count(),
            before,
        )

    def test_bank_hint_respects_the_transaction_type(self) -> None:
        suggestion = self._suggestion(
            self._row(
                merchant_key='ZOOMAG',
                transaction_type='income',
                bank_hint='Продукты',
            ),
        )

        self.assertEqual(suggestion.source, MerchantSuggestionSource.NONE)

    def test_system_category_is_not_a_bank_hint(self) -> None:
        system, _ = Category.objects.get_or_create(
            user=self.user,
            system_kind='balance_adjustment',
            type='expense',
            defaults={'name': 'Корректировка остатка'},
        )

        suggestion = self._suggestion(
            self._row(merchant_key='ZOOMAG', bank_hint=str(system.name)),
        )

        self.assertEqual(suggestion.source, MerchantSuggestionSource.NONE)

    def test_product_category_directory_is_not_a_bank_hint(self) -> None:
        ProductCategory.objects.create(
            user=self.user,
            name='Зоотовары',
            normalized_name='зоотовары',
        )

        suggestion = self._suggestion(
            self._row(merchant_key='ZOOMAG', bank_hint='Зоотовары'),
        )

        self.assertEqual(suggestion.source, MerchantSuggestionSource.NONE)


class MerchantSuggestionIsolationTest(MerchantCategorizationFixture):
    def test_foreign_rule_is_invisible(self) -> None:
        self._rule(user=self.other_user)

        suggestion = self._suggestion(self._row())

        self.assertEqual(suggestion.source, MerchantSuggestionSource.NONE)
        self.assertIsNone(suggestion.category_id)

    def test_family_group_members_share_no_rules(self) -> None:
        group = Group.objects.create(name='Семья')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.other_user,
            role=FamilyGroupMembership.Role.VIEWER,
        )
        self._rule(user=self.other_user)

        suggestion = self._suggestion(self._row())

        self.assertEqual(suggestion.source, MerchantSuggestionSource.NONE)


class MerchantSuggestionBatchTest(MerchantCategorizationFixture):
    def _rows(self, count: int) -> list[MerchantRowQuery]:
        return [
            self._row(
                row_id=index,
                merchant_key=f'NEZNAKOMY MERCHANT {index}',
                bank_hint='Продукты',
            )
            for index in range(1, count + 1)
        ]

    def test_suggestion_of_many_rows_keeps_a_constant_query_count(self) -> None:
        rows = self._rows(10)

        with self.assertNumQueries(3):
            suggestions = self._suggest(*rows)

        self.assertEqual(set(suggestions), {row.row_id for row in rows})

    def test_query_count_does_not_grow_with_rows(self) -> None:
        with self.assertNumQueries(3):
            self._suggest(*self._rows(1))

        with self.assertNumQueries(3):
            self._suggest(*self._rows(25))

    def test_known_rows_need_no_similarity_search(self) -> None:
        self._rule()

        with self.assertNumQueries(1):
            self._suggest(self._row())


class MerchantRuleManagementTest(MerchantCategorizationFixture):
    def test_remember_category_stores_a_normalized_rule(self) -> None:
        rule = self.service.remember_category(
            user_id=self.user.pk,
            merchant_key='Пятёрочка 1234',
            transaction_type='expense',
            category_id=self.groceries.pk,
        )

        self.assertEqual(rule.merchant_key, 'ПЯТЁРОЧКА')
        self.assertEqual(rule.mode, MerchantCategory.Mode.REMEMBER)
        self.assertEqual(rule.category_id, self.groceries.pk)

    def test_remember_category_replaces_an_always_ask_rule(self) -> None:
        self._ask_always_rule('PYATEROCHKA')

        rule = self.service.remember_category(
            user_id=self.user.pk,
            merchant_key='PYATEROCHKA',
            transaction_type='expense',
            category_id=self.groceries.pk,
        )

        self.assertEqual(rule.mode, MerchantCategory.Mode.REMEMBER)
        self.assertEqual(MerchantCategory.objects.count(), 1)

    def test_remember_category_checks_ownership(self) -> None:
        with self.assertRaises(ValidationError):
            self.service.remember_category(
                user_id=self.user.pk,
                merchant_key='PYATEROCHKA',
                transaction_type='expense',
                category_id=Category.objects.create(
                    user=self.other_user,
                    name='Чужая',
                    type='expense',
                ).pk,
            )

        self.assertFalse(MerchantCategory.objects.exists())

    def test_remember_category_checks_the_transaction_type(self) -> None:
        with self.assertRaises(ValidationError):
            self.service.remember_category(
                user_id=self.user.pk,
                merchant_key='PYATEROCHKA',
                transaction_type='expense',
                category_id=self.cashback.pk,
            )

    def test_remember_category_rejects_a_keyless_merchant(self) -> None:
        with self.assertRaises(ValidationError):
            self.service.remember_category(
                user_id=self.user.pk,
                merchant_key='1234 5678',
                transaction_type='expense',
                category_id=self.groceries.pk,
            )

    def test_ask_always_drops_the_category(self) -> None:
        self._rule('PYATEROCHKA')

        rule = self.service.ask_always(
            user_id=self.user.pk,
            merchant_key='PYATEROCHKA',
            transaction_type='expense',
        )

        self.assertEqual(rule.mode, MerchantCategory.Mode.ALWAYS_ASK)
        self.assertIsNone(rule.category_id)

    def test_skip_keeps_the_existing_rule_unchanged(self) -> None:
        rule = self._rule('PYATEROCHKA')

        kept = self.service.skip(
            user_id=self.user.pk,
            merchant_key='PYATEROCHKA 4242',
            transaction_type='expense',
        )

        if kept is None:
            self.fail('skip lost the stored rule')
        self.assertEqual(kept.pk, rule.pk)
        self.assertEqual(kept.category_id, self.groceries.pk)
        self.assertEqual(MerchantCategory.objects.count(), 1)

    def test_skip_without_a_rule_keeps_nothing(self) -> None:
        kept = self.service.skip(
            user_id=self.user.pk,
            merchant_key='PYATEROCHKA',
            transaction_type='expense',
        )

        self.assertIsNone(kept)
        self.assertFalse(MerchantCategory.objects.exists())

    def test_policy_writes_reject_an_unknown_transaction_type(self) -> None:
        with self.assertRaises(ValidationError):
            self.service.remember_category(
                user_id=self.user.pk,
                merchant_key='PYATEROCHKA',
                transaction_type='refund',
                category_id=self.groceries.pk,
            )
        with self.assertRaises(ValidationError):
            self.service.ask_always(
                user_id=self.user.pk,
                merchant_key='PYATEROCHKA',
                transaction_type='refund',
            )
        with self.assertRaises(ValidationError):
            self.service.skip(
                user_id=self.user.pk,
                merchant_key='PYATEROCHKA',
                transaction_type='refund',
            )

        self.assertFalse(MerchantCategory.objects.exists())

    def test_forget_rule_removes_the_policy(self) -> None:
        self._rule('PYATEROCHKA')

        forgotten = self.service.forget_rule(
            user_id=self.user.pk,
            merchant_key='PYATEROCHKA',
            transaction_type='expense',
        )

        self.assertTrue(forgotten)
        self.assertFalse(MerchantCategory.objects.exists())

    def test_forget_rule_of_unknown_merchant_reports_nothing(self) -> None:
        forgotten = self.service.forget_rule(
            user_id=self.user.pk,
            merchant_key='PYATEROCHKA',
            transaction_type='expense',
        )

        self.assertFalse(forgotten)

    def test_list_rules_returns_only_own_rules(self) -> None:
        self._rule('PYATEROCHKA')
        self._ask_always_rule('OZON')
        self._rule('MAGNIT', user=self.other_user)

        rules = self.service.list_rules(user_id=self.user.pk)

        self.assertEqual(
            [rule.merchant_key for rule in rules],
            ['OZON', 'PYATEROCHKA'],
        )

    def test_list_rules_filters_by_key_and_transaction_type(self) -> None:
        self._rule('PYATEROCHKA')
        self._ask_always_rule('OZON')
        self._rule(
            'SBERBANK',
            transaction_type='income',
            category=self.cashback,
        )

        searched = self.service.list_rules(
            user_id=self.user.pk,
            search='pya',
        )
        of_one_type = self.service.list_rules(
            user_id=self.user.pk,
            transaction_type='income',
        )

        self.assertEqual(
            [rule.merchant_key for rule in searched],
            ['PYATEROCHKA'],
        )
        self.assertEqual(
            [rule.merchant_key for rule in of_one_type],
            ['SBERBANK'],
        )

    def test_category_options_offer_own_regular_categories_of_a_type(
        self,
    ) -> None:
        Category.objects.get_or_create(
            user=self.user,
            type='expense',
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
            defaults={'name': 'Корректировка'},
        )
        Category.objects.create(
            user=self.other_user,
            name='Чужие продукты',
            type='expense',
        )

        options = self.service.category_options(
            user_id=self.user.pk,
            transaction_types={'expense', 'income'},
        )

        self.assertEqual(
            sorted(name for _, name in options['expense']),
            ['Аптека', 'Продукты'],
        )
        self.assertEqual(
            [name for _, name in options['income']],
            ['Кэшбэк'],
        )

    def test_update_rule_switches_to_always_ask(self) -> None:
        rule = self._rule('PYATEROCHKA')

        updated = self.service.update_rule(
            user_id=self.user.pk,
            rule_id=rule.pk,
            mode=MerchantCategory.Mode.ALWAYS_ASK,
        )

        self.assertEqual(updated.mode, MerchantCategory.Mode.ALWAYS_ASK)
        self.assertIsNone(updated.category_id)

    def test_update_rule_switches_back_to_a_category(self) -> None:
        rule = self._ask_always_rule('PYATEROCHKA')

        updated = self.service.update_rule(
            user_id=self.user.pk,
            rule_id=rule.pk,
            mode=MerchantCategory.Mode.REMEMBER,
            category_id=self.pharmacy.pk,
        )

        self.assertEqual(updated.mode, MerchantCategory.Mode.REMEMBER)
        self.assertEqual(updated.category_id, self.pharmacy.pk)

    def test_update_rule_checks_the_transaction_type(self) -> None:
        rule = self._rule('PYATEROCHKA')

        with self.assertRaises(ValidationError):
            self.service.update_rule(
                user_id=self.user.pk,
                rule_id=rule.pk,
                category_id=self.cashback.pk,
            )

    def test_update_rule_of_another_user_is_not_found(self) -> None:
        rule = self._rule('PYATEROCHKA', user=self.other_user)

        with self.assertRaises(MerchantCategory.DoesNotExist):
            self.service.update_rule(
                user_id=self.user.pk,
                rule_id=rule.pk,
                category_id=self.pharmacy.pk,
            )

    def test_delete_rule_removes_own_rule_only(self) -> None:
        rule = self._rule('PYATEROCHKA')

        self.service.delete_rule(user_id=self.user.pk, rule_id=rule.pk)

        self.assertFalse(MerchantCategory.objects.exists())

    def test_delete_rule_of_another_user_is_not_found(self) -> None:
        rule = self._rule('PYATEROCHKA', user=self.other_user)

        with self.assertRaises(MerchantCategory.DoesNotExist):
            self.service.delete_rule(user_id=self.user.pk, rule_id=rule.pk)

        self.assertTrue(MerchantCategory.objects.exists())

    def _system_category(self) -> Category:
        system, _ = Category.objects.get_or_create(
            user=self.user,
            type='expense',
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
            defaults={'name': 'Корректировка'},
        )
        return system

    def test_remember_category_refuses_a_system_category(self) -> None:
        system = self._system_category()

        with self.assertRaises(ValidationError):
            self.service.remember_category(
                user_id=self.user.pk,
                merchant_key='PYATEROCHKA',
                transaction_type='expense',
                category_id=system.pk,
            )

        self.assertFalse(MerchantCategory.objects.exists())

    def test_update_rule_refuses_a_system_category(self) -> None:
        rule = self._rule('PYATEROCHKA')
        system = self._system_category()

        with self.assertRaises(ValidationError):
            self.service.update_rule(
                user_id=self.user.pk,
                rule_id=rule.pk,
                category_id=system.pk,
            )

        stored = MerchantCategory.objects.get(pk=rule.pk)
        self.assertEqual(stored.category_id, self.groceries.pk)

    def test_update_rule_of_a_vanished_rule_is_not_found(self) -> None:
        rule = self._rule('PYATEROCHKA')
        repository = ApplicationContainer().users.merchant_category_repository()
        MerchantCategory.objects.filter(pk=rule.pk).delete()

        with self.assertRaises(MerchantCategory.DoesNotExist):
            repository.update_rule(
                user_id=self.user.pk,
                rule_id=rule.pk,
                mode=MerchantCategory.Mode.ALWAYS_ASK,
                category_id=None,
            )

        self.assertFalse(MerchantCategory.objects.exists())


class MerchantCategoryKeyMigrationTest(TransactionTestCase):
    migrate_from = [
        ('users', '0037_statement_closing_balance_parse'),
        ('transactions', '0007_statement_identity_fingerprints'),
    ]
    migrate_to = [('users', '0039_normalize_merchant_category_keys')]

    def setUp(self) -> None:
        self.addCleanup(self._restore_schema)
        self.executor = MigrationExecutor(transaction.get_connection())
        self.executor.migrate(self.migrate_from)
        old_apps = self.executor.loader.project_state(self.migrate_from).apps
        old_user_model = old_apps.get_model('users', 'User')
        old_category_model = old_apps.get_model('transactions', 'Category')
        self.user = old_user_model.objects.create(
            username='merchant-key-migration',
            password='pass',  # nosec B106: test-only password
        )
        self.older_category = old_category_model.objects.create(
            user_id=self.user.pk,
            name='Продукты',
            type='expense',
        )
        self.newer_category = old_category_model.objects.create(
            user_id=self.user.pk,
            name='Супермаркеты',
            type='expense',
        )
        old_rules = old_apps.get_model('users', 'MerchantCategory')
        old_rules.objects.create(
            user_id=self.user.pk,
            merchant_key='ПЯТЁРОЧКА 1234',
            transaction_type='expense',
            category_id=self.older_category.pk,
        )
        old_rules.objects.create(
            user_id=self.user.pk,
            merchant_key='ПЯТЁРОЧКА 5678',
            transaction_type='expense',
            category_id=self.newer_category.pk,
        )
        old_rules.objects.create(
            user_id=self.user.pk,
            merchant_key='МАГНИТ 1234',
            transaction_type='expense',
            category_id=self.newer_category.pk,
        )
        old_rules.objects.create(
            user_id=self.user.pk,
            merchant_key='МАГНИТ 5678',
            transaction_type='expense',
            category_id=self.newer_category.pk,
        )
        self.normalized_rule = old_rules.objects.create(
            user_id=self.user.pk,
            merchant_key='MAGNIT',
            transaction_type='expense',
            category_id=self.older_category.pk,
        )
        old_rules.objects.create(
            user_id=self.user.pk,
            merchant_key='1234 5678',
            transaction_type='expense',
            category_id=self.older_category.pk,
        )

    def _restore_schema(self) -> None:
        executor = MigrationExecutor(transaction.get_connection())
        executor.migrate(executor.loader.graph.leaf_nodes())

    def _migrated_rules(self) -> dict[str, MerchantCategory]:
        self.executor = MigrationExecutor(transaction.get_connection())
        self.executor.migrate(self.migrate_to)
        apps = self.executor.loader.project_state(self.migrate_to).apps
        rules = apps.get_model('users', 'MerchantCategory').objects.all()
        return {rule.merchant_key: rule for rule in rules}

    def test_migration_keeps_one_rule_per_normalized_key(self) -> None:
        by_key = self._migrated_rules()

        self.assertEqual(sorted(by_key), ['MAGNIT', 'МАГНИТ', 'ПЯТЁРОЧКА'])

    def test_rules_of_one_category_merge_into_a_remembered_rule(self) -> None:
        merged = self._migrated_rules()['МАГНИТ']

        self.assertEqual(merged.mode, MerchantCategory.Mode.REMEMBER)
        self.assertEqual(merged.category_id, self.newer_category.pk)

    def test_rules_of_different_categories_ask_for_a_choice(self) -> None:
        merged = self._migrated_rules()['ПЯТЁРОЧКА']

        self.assertEqual(merged.mode, MerchantCategory.Mode.ALWAYS_ASK)
        self.assertIsNone(merged.category_id)

    def test_rule_with_its_normalized_key_keeps_its_rule(self) -> None:
        kept = self._migrated_rules()['MAGNIT']

        self.assertEqual(kept.pk, self.normalized_rule.pk)
        self.assertEqual(kept.mode, MerchantCategory.Mode.REMEMBER)
        self.assertEqual(kept.category_id, self.older_category.pk)

    def test_keys_of_one_chain_move_without_a_unique_conflict(self) -> None:
        """A key may become the stored key of a rule that moves further."""
        executor = MigrationExecutor(transaction.get_connection())
        executor.migrate(self.migrate_from)
        old_apps = executor.loader.project_state(self.migrate_from).apps
        old_rules = old_apps.get_model('users', 'MerchantCategory')
        old_rules.objects.create(
            user_id=self.user.pk,
            merchant_key='MOSCOW1 PYATEROCHKA',
            transaction_type='expense',
            category_id=self.older_category.pk,
        )
        old_rules.objects.create(
            user_id=self.user.pk,
            merchant_key='MOSCOW PYATEROCHKA',
            transaction_type='expense',
            category_id=self.newer_category.pk,
        )

        migrated = self._migrated_rules()

        self.assertIn('PYATEROCHKA', migrated)
        self.assertEqual(migrated['PYATEROCHKA'].merchant_key, 'PYATEROCHKA')

    def test_an_existing_always_ask_rule_keeps_the_choice(self) -> None:
        """A merged group asks for a choice when one rule already asks."""
        executor = MigrationExecutor(transaction.get_connection())
        to_mode = [('users', '0038_merchant_category_mode_and_trgm')]
        executor.migrate(to_mode)
        apps = executor.loader.project_state(to_mode).apps
        apps.get_model('users', 'MerchantCategory').objects.filter(
            merchant_key='МАГНИТ 1234',
        ).update(mode=ALWAYS_ASK, category_id=None)

        merged = self._migrated_rules()['МАГНИТ']

        self.assertEqual(merged.mode, MerchantCategory.Mode.ALWAYS_ASK)
        self.assertIsNone(merged.category_id)

"""Tests for category reparenting locks and under-lock validation."""

from __future__ import annotations

import threading
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext

from hasta_la_vista_money.transactions.forms import CategoryForm
from hasta_la_vista_money.transactions.models import Category, TransactionType
from hasta_la_vista_money.transactions.repositories import CategoryRepository
from hasta_la_vista_money.transactions.services.category_ops import (
    CategoryService,
)
from hasta_la_vista_money.users.models import User


def _build_form(
    category: Category,
    parent: Category | None,
) -> CategoryForm:
    return CategoryForm(
        data={
            'name': category.name,
            'type': TransactionType.EXPENSE,
            'parent_category': parent.pk if parent is not None else '',
        },
        instance=category,
        category_queryset=Category.objects.filter(
            user=category.user,
            type=TransactionType.EXPENSE,
        ),
    )


def _build_create_form(
    user: User,
    name: str,
    parent: Category | None,
) -> CategoryForm:
    return CategoryForm(
        data={
            'name': name,
            'type': TransactionType.EXPENSE,
            'parent_category': parent.pk if parent is not None else '',
        },
        category_queryset=Category.objects.filter(
            user=user,
            type=TransactionType.EXPENSE,
        ),
    )


class CategoryReparentingLockValidationTest(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            username='category-lock-user',
            password='pass',  # nosec B106: test-only password
        )
        self.service = CategoryService(
            category_repository=CategoryRepository(),
        )

    def test_update_locks_user_row_before_reading_categories(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Категория',
            type=TransactionType.EXPENSE,
        )
        parent = Category.objects.create(
            user=self.user,
            name='Родитель',
            type=TransactionType.EXPENSE,
        )
        form = _build_form(category, parent)
        self.assertTrue(form.is_valid(), msg=form.errors)
        with CaptureQueriesContext(connection) as queries:
            self.service.update_category(self.user, category, form)
        sqls = [query['sql'] for query in queries]
        lock_indices = [
            index
            for index, sql in enumerate(sqls)
            if 'FOR UPDATE' in sql.upper()
        ]
        self.assertEqual(len(lock_indices), 1)
        lock_sql = sqls[lock_indices[0]]
        self.assertIn('"users_user"', lock_sql)
        self.assertNotIn('transactions_category', lock_sql)
        category_indices = [
            index
            for index, sql in enumerate(sqls)
            if 'FROM "transactions_category"' in sql and 'SELECT' in sql.upper()
        ]
        self.assertTrue(category_indices)
        self.assertLess(lock_indices[0], min(category_indices))

    def test_update_defers_cache_invalidation_until_commit(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Категория кеша',
            type=TransactionType.EXPENSE,
        )
        parent = Category.objects.create(
            user=self.user,
            name='Родитель кеша',
            type=TransactionType.EXPENSE,
        )
        form = _build_form(category, parent)
        self.assertTrue(form.is_valid(), msg=form.errors)
        with patch(
            'hasta_la_vista_money.transactions.services.category_ops.cache.delete',
        ) as cache_delete:
            with self.captureOnCommitCallbacks(execute=True):
                self.service.update_category(self.user, category, form)
                self.assertEqual(cache_delete.call_count, 0)
            self.assertEqual(cache_delete.call_count, 5)

    def test_update_revalidates_depth_under_lock(self) -> None:
        root = Category.objects.create(
            user=self.user,
            name='Корень повторной проверки',
            type=TransactionType.EXPENSE,
        )
        second_level = Category.objects.create(
            user=self.user,
            name='Второй уровень повторной проверки',
            type=TransactionType.EXPENSE,
            parent_category=root,
        )
        branch = Category.objects.create(
            user=self.user,
            name='Ветка повторной проверки',
            type=TransactionType.EXPENSE,
        )
        form = _build_form(branch, second_level)
        self.assertTrue(form.is_valid(), msg=form.errors)
        Category.objects.create(
            user=self.user,
            name='Новый ребёнок ветки',
            type=TransactionType.EXPENSE,
            parent_category=branch,
        )
        with self.assertRaises(ValidationError) as caught:
            self.service.update_category(self.user, branch, form)
        self.assertIn(
            'Превышена максимальная глубина вложенности категорий',
            str(caught.exception),
        )
        branch.refresh_from_db()
        self.assertIsNone(branch.parent_category_id)

    def test_toggle_mandatory_locks_single_category_row(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Категория переключателя',
            type=TransactionType.EXPENSE,
        )
        with CaptureQueriesContext(connection) as queries:
            self.service.toggle_mandatory(self.user, category)
        lock_sqls = [
            query['sql']
            for query in queries
            if 'FOR UPDATE' in query['sql'].upper()
        ]
        self.assertEqual(len(lock_sqls), 1)
        self.assertIn('"transactions_category"', lock_sqls[0])
        self.assertNotIn('"users_user"', lock_sqls[0])

    def test_update_revalidates_cycle_under_lock(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Категория цикла',
            type=TransactionType.EXPENSE,
        )
        parent = Category.objects.create(
            user=self.user,
            name='Родитель цикла',
            type=TransactionType.EXPENSE,
        )
        form = _build_form(category, parent)
        self.assertTrue(form.is_valid(), msg=form.errors)
        parent.parent_category = category
        parent.save(update_fields=['parent_category'])
        with self.assertRaises(ValidationError) as caught:
            self.service.update_category(self.user, category, form)
        self.assertIn('не может быть родителем', str(caught.exception))
        category.refresh_from_db()
        self.assertIsNone(category.parent_category_id)


class ConcurrentCategoryReparentingTest(TransactionTestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            username='concurrent-category-user',
            password='pass',  # nosec B106: test-only password
        )
        self.first = Category.objects.create(
            user=self.user,
            name='Первая',
            type=TransactionType.EXPENSE,
        )
        self.second = Category.objects.create(
            user=self.user,
            name='Вторая',
            type=TransactionType.EXPENSE,
        )

    def test_opposite_reparenting_cannot_create_cycle(self) -> None:
        if connection.vendor != 'postgresql':
            self.skipTest('PostgreSQL row locks are required')
        barrier = threading.Barrier(2, timeout=10)
        errors: list[BaseException | None] = [None, None]

        def move(index: int, category: Category, parent: Category) -> None:
            try:
                category = Category.objects.get(pk=category.pk)
                parent = Category.objects.get(pk=parent.pk)
                form = _build_form(category, parent)
                if not form.is_valid():
                    self.fail(f'form invalid: {form.errors}')
                barrier.wait(timeout=10)
                CategoryService(
                    category_repository=CategoryRepository(),
                ).update_category(self.user, category, form)
            except BaseException as error:
                errors[index] = error
            finally:
                connections.close_all()

        threads = [
            threading.Thread(
                target=move,
                args=(0, self.first, self.second),
            ),
            threading.Thread(
                target=move,
                args=(1, self.second, self.first),
            ),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.first.refresh_from_db()
        self.second.refresh_from_db()
        failures = [error for error in errors if error is not None]
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], ValidationError)
        links = {
            (self.first.parent_category_id == self.second.pk),
            (self.second.parent_category_id == self.first.pk),
        }
        self.assertEqual(links, {True, False})

    def test_parallel_create_and_reparent_cannot_exceed_depth(self) -> None:
        if connection.vendor != 'postgresql':
            self.skipTest('PostgreSQL row locks are required')
        root = Category.objects.create(
            user=self.user,
            name='Корень гонки',
            type=TransactionType.EXPENSE,
        )
        second_level = Category.objects.create(
            user=self.user,
            name='Второй уровень гонки',
            type=TransactionType.EXPENSE,
            parent_category=root,
        )
        branch = Category.objects.create(
            user=self.user,
            name='Ветка гонки',
            type=TransactionType.EXPENSE,
        )
        update_form = _build_form(branch, second_level)
        create_form = _build_create_form(
            self.user,
            'Новая подкатегория гонки',
            branch,
        )
        self.assertTrue(update_form.is_valid(), msg=update_form.errors)
        self.assertTrue(create_form.is_valid(), msg=create_form.errors)
        barrier = threading.Barrier(2, timeout=10)
        errors: list[BaseException | None] = [None, None]

        def create_child(index: int) -> None:
            try:
                barrier.wait(timeout=10)
                CategoryService(
                    category_repository=CategoryRepository(),
                ).create_category(self.user, create_form)
            except BaseException as error:
                errors[index] = error
            finally:
                connections.close_all()

        def move_branch(index: int) -> None:
            try:
                barrier.wait(timeout=10)
                CategoryService(
                    category_repository=CategoryRepository(),
                ).update_category(self.user, branch, update_form)
            except BaseException as error:
                errors[index] = error
            finally:
                connections.close_all()

        threads = [
            threading.Thread(target=create_child, args=(0,)),
            threading.Thread(target=move_branch, args=(1,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        failures = [error for error in errors if error is not None]
        self.assertEqual(len(failures), 1)
        self.assertIsInstance(failures[0], ValidationError)
        branch.refresh_from_db()
        moved = branch.parent_category_id == second_level.pk
        child_created = Category.objects.filter(
            parent_category=branch,
            name='Новая подкатегория гонки',
        ).exists()
        self.assertTrue(moved or child_created)
        self.assertFalse(moved and child_created)


class ConcurrentCategoryMandatoryToggleTest(TransactionTestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            username='concurrent-mandatory-user',
            password='pass',  # nosec B106: test-only password
        )
        self.category = Category.objects.create(
            user=self.user,
            name='Обязательная категория',
            type=TransactionType.EXPENSE,
        )

    def test_concurrent_toggle_flips_flag_twice(self) -> None:
        if connection.vendor != 'postgresql':
            self.skipTest('PostgreSQL row locks are required')
        barrier = threading.Barrier(2, timeout=10)
        results: list[bool | None] = [None, None]
        errors: list[BaseException | None] = [None, None]

        def toggle(index: int) -> None:
            try:
                category = Category.objects.get(pk=self.category.pk)
                barrier.wait(timeout=10)
                updated = CategoryService(
                    category_repository=CategoryRepository(),
                ).toggle_mandatory(self.user, category)
                results[index] = updated.is_mandatory
            except BaseException as error:
                errors[index] = error
            finally:
                connections.close_all()

        threads = [
            threading.Thread(target=toggle, args=(index,)) for index in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        self.assertEqual(errors, [None, None])
        self.assertEqual(
            sorted(bool(value) for value in results),
            [False, True],
        )
        self.category.refresh_from_db()
        self.assertFalse(self.category.is_mandatory)

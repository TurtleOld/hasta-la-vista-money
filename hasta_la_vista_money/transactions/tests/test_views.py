"""Tests for category CRUD HTML views."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import User

TEST_PASSWORD = 'pwd123456!'  # nosec B105


class CategoryCRUDViewsTest(TestCase):
    fixtures = ['users.yaml']

    def setUp(self) -> None:
        self.user = User.objects.get(pk=1)
        self.user.set_password(TEST_PASSWORD)
        self.user.save()
        self.client.login(username=self.user.username, password=TEST_PASSWORD)

    def test_list_view_redirects_to_finances_categories(self) -> None:
        response = self.client.get(reverse('transactions:category_list'))
        self.assertRedirects(
            response,
            reverse('finances_categories'),
            fetch_redirect_response=False,
        )

    def test_create_get_renders_form_with_expense_default(self) -> None:
        response = self.client.get(reverse('transactions:create_category'))
        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        self.assertEqual(form.initial['type'], TransactionType.EXPENSE)

    def test_create_get_with_income_query_param(self) -> None:
        response = self.client.get(
            reverse('transactions:create_category') + '?type=income',
        )
        form = response.context['form']
        self.assertEqual(form.initial['type'], TransactionType.INCOME)

    def test_create_post_persists_category(self) -> None:
        response = self.client.post(
            reverse('transactions:create_category') + '?type=expense',
            data={'name': 'Транспорт', 'type': 'expense'},
        )
        self.assertRedirects(
            response,
            reverse('finances_categories'),
            fetch_redirect_response=False,
        )
        self.assertTrue(
            Category.objects.filter(
                user=self.user,
                name='Транспорт',
                type='expense',
            ).exists(),
        )

    def test_update_post_changes_name(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Старое',
            type=TransactionType.EXPENSE,
        )
        response = self.client.post(
            reverse('transactions:update_category', args=[category.pk]),
            data={'name': 'Новое', 'type': 'expense'},
        )
        self.assertRedirects(
            response,
            reverse('finances_categories'),
            fetch_redirect_response=False,
        )
        category.refresh_from_db()
        self.assertEqual(category.name, 'Новое')

    def test_update_form_excludes_descendants_from_parent_choices(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Корень',
            type=TransactionType.EXPENSE,
        )
        child = Category.objects.create(
            user=self.user,
            name='Ребёнок',
            type=TransactionType.EXPENSE,
            parent_category=category,
        )
        unrelated = Category.objects.create(
            user=self.user,
            name='Другая ветка',
            type=TransactionType.EXPENSE,
        )
        response = self.client.get(
            reverse('transactions:update_category', args=[category.pk]),
        )
        self.assertEqual(response.status_code, 200)
        queryset = response.context['form'].fields['parent_category'].queryset
        self.assertNotIn(category, queryset)
        self.assertNotIn(child, queryset)
        self.assertIn(unrelated, queryset)

    def test_update_post_rejects_descendant_parent(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Корень',
            type=TransactionType.EXPENSE,
        )
        child = Category.objects.create(
            user=self.user,
            name='Ребёнок',
            type=TransactionType.EXPENSE,
            parent_category=category,
        )
        response = self.client.post(
            reverse('transactions:update_category', args=[category.pk]),
            data={
                'name': category.name,
                'type': 'expense',
                'parent_category': child.pk,
            },
        )
        self.assertEqual(response.status_code, 200)
        category.refresh_from_db()
        self.assertIsNone(category.parent_category)
        self.assertIn('parent_category', response.context['form'].errors)

    def test_update_get_htmx_renders_inline_form(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Редактируемая',
            type=TransactionType.EXPENSE,
        )
        response = self.client.get(
            reverse('transactions:update_category', args=[category.pk])
            + '?inline=1',
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            'transactions/partials/_category_tree_item_form.html',
        )
        self.assertContains(response, 'hx-post')

    def test_update_post_htmx_returns_inline_item(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Старое',
            type=TransactionType.EXPENSE,
        )
        response = self.client.post(
            reverse('transactions:update_category', args=[category.pk])
            + '?inline=1',
            data={
                'name': 'Новое',
                'type': 'expense',
                'parent_category': '',
                'inline': '1',
            },
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(response.status_code, 200)
        category.refresh_from_db()
        self.assertEqual(category.name, 'Новое')
        self.assertContains(response, 'finance-category-row')

    def test_update_rejects_foreign_category(self) -> None:
        other = User.objects.create_user(
            username='other',
            password=TEST_PASSWORD,
            email='o@example.com',
        )
        category = Category.objects.create(
            user=other,
            name='Чужая',
            type=TransactionType.EXPENSE,
        )
        response = self.client.post(
            reverse('transactions:update_category', args=[category.pk]),
            data={'name': 'X', 'type': 'expense'},
        )
        self.assertEqual(response.status_code, 404)

    def test_delete_removes_category(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Удалить',
            type=TransactionType.EXPENSE,
        )
        response = self.client.post(
            reverse('transactions:delete_category', args=[category.pk]),
        )
        self.assertRedirects(
            response,
            reverse('finances_categories'),
            fetch_redirect_response=False,
        )
        self.assertFalse(Category.objects.filter(pk=category.pk).exists())

    def test_delete_protected_category_shows_error(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Защита',
            type=TransactionType.EXPENSE,
        )
        account = Account.objects.create(
            user=self.user,
            name_account='Тест',
            balance=Decimal('100.00'),
            currency='RUB',
            type_account='D',
        )
        Transaction.objects.create(
            user=self.user,
            account=account,
            category=category,
            amount=Decimal('1.00'),
            date=datetime(2026, 5, 1, tzinfo=UTC),
            type=TransactionType.EXPENSE,
        )
        response = self.client.post(
            reverse('transactions:delete_category', args=[category.pk]),
        )
        self.assertRedirects(
            response,
            reverse('finances_categories'),
            fetch_redirect_response=False,
        )
        self.assertTrue(Category.objects.filter(pk=category.pk).exists())

    def test_anonymous_user_redirected_to_login(self) -> None:
        self.client.logout()
        response = self.client.get(reverse('transactions:create_category'))
        self.assertEqual(response.status_code, 302)


class CategoryInlineUpdateViewTest(TestCase):
    fixtures = ['users.yaml']

    def setUp(self) -> None:
        cache.clear()
        self.user = User.objects.get(pk=1)
        self.user.set_password(TEST_PASSWORD)
        self.user.save()
        self.client.login(username=self.user.username, password=TEST_PASSWORD)

    def _inline_url(self, category: Category, query: str = '') -> str:
        url = reverse('transactions:update_category', args=[category.pk])
        return f'{url}?inline=1{query}'

    def _post_inline(
        self,
        category: Category,
        data: dict[str, object],
    ) -> Any:
        payload: dict[str, object] = {
            'name': category.name,
            'type': category.type,
            'parent_category': '',
            'inline': '1',
            **data,
        }
        return self.client.post(
            self._inline_url(category),
            data=payload,
            HTTP_HX_REQUEST='true',
        )

    def test_inline_get_renders_parent_select_without_forbidden_options(
        self,
    ) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Родитель',
            type=TransactionType.EXPENSE,
        )
        child = Category.objects.create(
            user=self.user,
            name='Ребёнок',
            type=TransactionType.EXPENSE,
            parent_category=category,
        )
        other_root = Category.objects.create(
            user=self.user,
            name='Другой корень',
            type=TransactionType.EXPENSE,
        )
        income = Category.objects.create(
            user=self.user,
            name='Доход',
            type=TransactionType.INCOME,
        )
        system = Category.objects.create(
            user=self.user,
            name='Системная',
            type=TransactionType.EXPENSE,
            system_kind='balance_adjustment',
        )
        other_user = User.objects.create_user(
            username='inline-other',
            password=TEST_PASSWORD,
        )
        foreign = Category.objects.create(
            user=other_user,
            name='Чужая',
            type=TransactionType.EXPENSE,
        )

        response = self.client.get(
            self._inline_url(category),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            'transactions/partials/_category_tree_item_form.html',
        )
        self.assertContains(response, '<select')
        self.assertContains(response, 'name="parent_category"')
        self.assertContains(response, 'Нет родительской категории')
        form = response.context['form']
        allowed_ids = set(
            form.fields['parent_category'].queryset.values_list(
                'pk',
                flat=True,
            ),
        )
        self.assertIn(other_root.pk, allowed_ids)
        self.assertNotIn(category.pk, allowed_ids)
        self.assertNotIn(child.pk, allowed_ids)
        self.assertNotIn(income.pk, allowed_ids)
        self.assertNotIn(system.pk, allowed_ids)
        self.assertNotIn(foreign.pk, allowed_ids)

    def test_inline_post_moves_root_under_parent_and_updates_tree(
        self,
    ) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Корень',
            type=TransactionType.EXPENSE,
        )
        parent = Category.objects.create(
            user=self.user,
            name='Родитель',
            type=TransactionType.EXPENSE,
        )

        response = self._post_inline(
            category,
            {'parent_category': parent.pk},
        )

        self.assertEqual(response.status_code, 200)
        category.refresh_from_db()
        self.assertEqual(category.parent_category_id, parent.pk)
        self.assertTemplateUsed(
            response,
            'finance_account/partials/_category_tree.html',
        )
        self.assertContains(response, 'id="finance-category-tree-expense"')
        self.assertContains(response, '1 подкат.')
        categories = response.context['categories']
        parent_node = next(
            node for node in categories if node['id'] == parent.pk
        )
        self.assertIn(
            category.pk,
            [node['id'] for node in parent_node['children']],
        )
        self.assertEqual(parent_node['total_children_count'], 1)

    def test_inline_post_reparents_subcategory_and_releases_to_root(
        self,
    ) -> None:
        old_parent = Category.objects.create(
            user=self.user,
            name='Старый родитель',
            type=TransactionType.EXPENSE,
        )
        new_parent = Category.objects.create(
            user=self.user,
            name='Новый родитель',
            type=TransactionType.EXPENSE,
        )
        category = Category.objects.create(
            user=self.user,
            name='Подкатегория',
            type=TransactionType.EXPENSE,
            parent_category=old_parent,
        )

        response = self._post_inline(
            category,
            {'parent_category': new_parent.pk},
        )
        self.assertEqual(response.status_code, 200)
        category.refresh_from_db()
        self.assertEqual(category.parent_category_id, new_parent.pk)
        self.assertContains(response, '1 подкат.')

        response = self._post_inline(category, {'parent_category': ''})
        self.assertEqual(response.status_code, 200)
        category.refresh_from_db()
        self.assertIsNone(category.parent_category_id)
        categories = response.context['categories']
        self.assertIn(category.pk, [node['id'] for node in categories])
        self.assertNotContains(response, '1 подкат.')

    def test_inline_post_rejects_descendant_as_parent(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Родитель',
            type=TransactionType.EXPENSE,
        )
        child = Category.objects.create(
            user=self.user,
            name='Ребёнок',
            type=TransactionType.EXPENSE,
            parent_category=category,
        )

        response = self._post_inline(
            category,
            {'parent_category': child.pk},
        )

        self.assertEqual(response.status_code, 422)
        category.refresh_from_db()
        self.assertIsNone(category.parent_category_id)
        self.assertContains(
            response,
            'не может быть родителем самой себе или своей подкатегории',
            status_code=422,
        )
        self.assertEqual(
            response['HX-Retarget'],
            f'#category-item-{category.pk}',
        )

    def test_inline_cancel_returns_regular_item(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Отмена',
            type=TransactionType.EXPENSE,
        )

        response = self.client.get(
            self._inline_url(category, '&cancel=1'),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response,
            'finance_account/partials/_category_tree_item.html',
        )
        self.assertNotContains(response, 'hx-post')
        self.assertContains(response, category.name)

    def test_inline_validation_error_keeps_entered_values(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Первая',
            type=TransactionType.EXPENSE,
        )
        child = Category.objects.create(
            user=self.user,
            name='Вторая',
            type=TransactionType.EXPENSE,
            parent_category=category,
        )

        response = self._post_inline(
            category,
            {'name': 'Новое имя', 'parent_category': child.pk},
        )

        self.assertEqual(response.status_code, 422)
        category.refresh_from_db()
        self.assertEqual(category.name, 'Первая')
        self.assertContains(response, 'value="Новое имя"', status_code=422)
        form = response.context['form']
        self.assertTrue(form.errors)

    def test_inline_update_refuses_system_category(self) -> None:
        system = Category.objects.create(
            user=self.user,
            name='Корректировка остатка',
            type=TransactionType.EXPENSE,
            system_kind='balance_adjustment',
        )
        response = self.client.post(
            self._inline_url(system),
            data={
                'name': 'Иное',
                'type': 'expense',
                'parent_category': '',
                'inline': '1',
            },
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(response.status_code, 302)
        system.refresh_from_db()
        self.assertEqual(system.name, 'Корректировка остатка')

    def test_inline_get_excludes_parents_over_depth_for_branch(self) -> None:
        root = Category.objects.create(
            user=self.user,
            name='Корень глубины',
            type=TransactionType.EXPENSE,
        )
        second_level = Category.objects.create(
            user=self.user,
            name='Второй уровень глубины',
            type=TransactionType.EXPENSE,
            parent_category=root,
        )
        branch = Category.objects.create(
            user=self.user,
            name='Переносимая ветка',
            type=TransactionType.EXPENSE,
        )
        Category.objects.create(
            user=self.user,
            name='Ребёнок ветки',
            type=TransactionType.EXPENSE,
            parent_category=branch,
        )
        response = self.client.get(
            self._inline_url(branch),
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        allowed_ids = set(
            form.fields['parent_category'].queryset.values_list(
                'pk',
                flat=True,
            ),
        )
        self.assertIn(root.pk, allowed_ids)
        self.assertNotIn(second_level.pk, allowed_ids)

    def test_inline_post_rejects_parent_over_depth_for_branch(self) -> None:
        root = Category.objects.create(
            user=self.user,
            name='Корень переноса',
            type=TransactionType.EXPENSE,
        )
        second_level = Category.objects.create(
            user=self.user,
            name='Глубокий родитель',
            type=TransactionType.EXPENSE,
            parent_category=root,
        )
        branch = Category.objects.create(
            user=self.user,
            name='Ветка переноса',
            type=TransactionType.EXPENSE,
        )
        child = Category.objects.create(
            user=self.user,
            name='Ребёнок переноса',
            type=TransactionType.EXPENSE,
            parent_category=branch,
        )
        response = self._post_inline(
            branch,
            {'parent_category': second_level.pk},
        )
        self.assertEqual(response.status_code, 422)
        branch.refresh_from_db()
        child.refresh_from_db()
        self.assertIsNone(branch.parent_category_id)
        self.assertEqual(child.parent_category_id, branch.pk)
        self.assertContains(
            response,
            'Превышена максимальная глубина вложенности категорий',
            status_code=422,
        )

    def test_inline_post_updates_root_category_counter_oob(self) -> None:
        root = Category.objects.create(
            user=self.user,
            name='Счётчик корень',
            type=TransactionType.EXPENSE,
        )
        parent = Category.objects.create(
            user=self.user,
            name='Счётчик родитель',
            type=TransactionType.EXPENSE,
        )
        response = self._post_inline(root, {'parent_category': parent.pk})
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'id="finance-category-root-count-expense"',
        )
        self.assertContains(response, 'hx-swap-oob="true"')
        categories = response.context['categories']
        self.assertContains(response, f'>{len(categories)}</span>')

    def test_inline_post_renders_fresh_tree_despite_stale_cache(self) -> None:
        parent = Category.objects.create(
            user=self.user,
            name='Свежий родитель',
            type=TransactionType.EXPENSE,
        )
        category = Category.objects.create(
            user=self.user,
            name='Свежая категория',
            type=TransactionType.EXPENSE,
        )
        self.client.get(
            self._inline_url(category),
            HTTP_HX_REQUEST='true',
        )
        response = self._post_inline(category, {'parent_category': parent.pk})
        self.assertEqual(response.status_code, 200)
        categories = response.context['categories']
        parent_node = next(
            node for node in categories if node['id'] == parent.pk
        )
        self.assertIn(
            category.pk,
            [node['id'] for node in parent_node['children']],
        )

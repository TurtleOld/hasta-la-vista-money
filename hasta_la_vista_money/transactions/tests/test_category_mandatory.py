"""Tests for the mandatory flag on categories."""

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from config.containers import ApplicationContainer
from hasta_la_vista_money.transactions.forms import CategoryForm
from hasta_la_vista_money.transactions.models import (
    Category,
    SystemCategoryKind,
    TransactionType,
)

User = get_user_model()

TEST_PASSWORD = 'pwd123456!'  # nosec B105


class CategoryMandatoryFormTest(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            username='mandatory-form-user',
            password=TEST_PASSWORD,
            email='mandatory@example.com',
        )
        self.client.login(
            username=self.user.username,
            password=TEST_PASSWORD,
        )

    def test_is_mandatory_defaults_to_false(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )

        self.assertFalse(category.is_mandatory)

    def test_expense_category_form_exposes_mandatory_flag(self) -> None:
        response = self.client.get(
            reverse('transactions:create_category') + '?type=expense',
        )

        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        self.assertIn('is_mandatory', form.fields)

    def test_income_category_form_hides_mandatory_flag(self) -> None:
        response = self.client.get(
            reverse('transactions:create_category') + '?type=income',
        )

        self.assertEqual(response.status_code, 200)
        form = response.context['form']
        self.assertNotIn('is_mandatory', form.fields)

    def test_create_expense_category_persists_mandatory_flag(self) -> None:
        response = self.client.post(
            reverse('transactions:create_category') + '?type=expense',
            data={
                'name': 'Rent',
                'type': TransactionType.EXPENSE,
                'is_mandatory': 'on',
            },
        )

        self.assertRedirects(
            response,
            reverse('finances_categories'),
            fetch_redirect_response=False,
        )
        category = Category.objects.get(
            user=self.user,
            name='Rent',
            type=TransactionType.EXPENSE,
        )
        self.assertTrue(category.is_mandatory)

    def test_create_income_category_ignores_mandatory_flag(self) -> None:
        response = self.client.post(
            reverse('transactions:create_category') + '?type=income',
            data={
                'name': 'Salary',
                'type': TransactionType.INCOME,
                'is_mandatory': 'on',
            },
        )

        self.assertRedirects(
            response,
            reverse('finances_categories'),
            fetch_redirect_response=False,
        )
        category = Category.objects.get(
            user=self.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        self.assertFalse(category.is_mandatory)

    def test_update_expense_category_toggles_mandatory_flag(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Rent',
            type=TransactionType.EXPENSE,
        )

        enabled_response = self.client.post(
            reverse('transactions:update_category', args=[category.pk]),
            data={
                'name': 'Rent',
                'type': TransactionType.EXPENSE,
                'is_mandatory': 'on',
            },
        )
        self.assertRedirects(
            enabled_response,
            reverse('finances_categories'),
            fetch_redirect_response=False,
        )
        category.refresh_from_db()
        self.assertTrue(category.is_mandatory)

        disabled_response = self.client.post(
            reverse('transactions:update_category', args=[category.pk]),
            data={
                'name': 'Rent',
                'type': TransactionType.EXPENSE,
            },
        )
        self.assertRedirects(
            disabled_response,
            reverse('finances_categories'),
            fetch_redirect_response=False,
        )
        category.refresh_from_db()
        self.assertFalse(category.is_mandatory)

    def test_update_income_category_ignores_posted_expense_fields(self) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Salary',
            type=TransactionType.INCOME,
        )

        response = self.client.post(
            reverse('transactions:update_category', args=[category.pk]),
            data={
                'name': 'Salary updated',
                'type': TransactionType.EXPENSE,
                'parent_category': '',
                'is_mandatory': 'on',
            },
        )

        self.assertRedirects(
            response,
            reverse('finances_categories'),
            fetch_redirect_response=False,
        )
        category.refresh_from_db()
        self.assertEqual(category.type, TransactionType.INCOME)
        self.assertFalse(category.is_mandatory)
        self.assertEqual(category.name, 'Salary updated')

    def test_system_category_form_hides_and_ignores_mandatory_flag(
        self,
    ) -> None:
        system_category = Category.objects.get(
            user=self.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
        )
        form = CategoryForm(
            data={
                'name': system_category.name,
                'type': TransactionType.EXPENSE,
                'parent_category': '',
                'is_mandatory': 'on',
            },
            instance=system_category,
            category_queryset=Category.objects.filter(
                user=self.user,
                type=TransactionType.EXPENSE,
            ),
        )

        self.assertNotIn('is_mandatory', form.fields)
        self.assertTrue(form.is_valid(), msg=form.errors)
        saved = form.save(commit=False)
        self.assertFalse(saved.is_mandatory)

    def test_category_service_persists_mandatory_flag(self) -> None:
        service = ApplicationContainer().transactions.category_service()
        create_form = CategoryForm(
            data={
                'name': 'Transport',
                'type': TransactionType.EXPENSE,
                'parent_category': '',
                'is_mandatory': 'on',
            },
            category_queryset=Category.objects.filter(user=self.user),
        )
        self.assertTrue(create_form.is_valid(), msg=create_form.errors)
        created = service.create_category(self.user, create_form)
        self.assertTrue(created.is_mandatory)

        update_form = CategoryForm(
            data={
                'name': 'Transport',
                'type': TransactionType.EXPENSE,
                'parent_category': '',
            },
            instance=created,
            category_queryset=Category.objects.filter(user=self.user),
        )
        self.assertTrue(update_form.is_valid(), msg=update_form.errors)
        updated = service.update_category(self.user, created, update_form)
        self.assertFalse(updated.is_mandatory)

    def test_update_view_persists_mandatory_through_locked_service(
        self,
    ) -> None:
        category = Category.objects.create(
            user=self.user,
            name='Rent',
            type=TransactionType.EXPENSE,
        )

        with CaptureQueriesContext(connection) as queries:
            response = self.client.post(
                reverse('transactions:update_category', args=[category.pk]),
                data={
                    'name': 'Rent',
                    'type': TransactionType.EXPENSE,
                    'parent_category': '',
                    'is_mandatory': 'on',
                },
            )

        self.assertRedirects(
            response,
            reverse('finances_categories'),
            fetch_redirect_response=False,
        )
        sqls = [query['sql'] for query in queries]
        self.assertTrue(
            any(
                'FOR UPDATE' in sql.upper() and '"users_user"' in sql
                for sql in sqls
            ),
        )
        category.refresh_from_db()
        self.assertTrue(category.is_mandatory)

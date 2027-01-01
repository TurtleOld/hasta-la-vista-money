"""Tests for quick budget autofill of a month."""

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, ClassVar
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.db import IntegrityError
from django.db.models import QuerySet
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.models import Budget
from hasta_la_vista_money.budget.services.budget import BudgetDataError
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    SystemCategoryKind,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.models import FamilyGroupMembership, User


class BudgetAutofillServiceTestCase(TestCase):
    user: ClassVar[User]
    root: ClassVar[Category]
    child: ClassVar[Category]
    income: ClassVar[Category]
    account: ClassVar[Account]
    month: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='autofill-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.root = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        cls.child = Category.objects.create(
            user=cls.user,
            name='Cafe',
            type=TransactionType.EXPENSE,
            parent_category=cls.root,
        )
        cls.income = Category.objects.create(
            user=cls.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='Main',
            currency='RUB',
        )
        cls.month = date(2026, 12, 1)

    def setUp(self) -> None:
        self.container = ApplicationContainer()
        self.service = self.container.budget.budget_service()

    def _moment(self, month: date, day: int = 10) -> datetime:
        return datetime(
            month.year,
            month.month,
            day,
            12,
            0,
            tzinfo=timezone.get_current_timezone(),
        )

    def _expense(self, category: Category, amount: str, month: date) -> None:
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=category,
            type=TransactionType.EXPENSE,
            amount=Decimal(amount),
            date=self._moment(month),
        )

    def _planned(
        self,
        category: Category,
        amount: str,
        *,
        status: str = PlannedOperationStatus.EXPECTED,
        currency: str = 'RUB',
        owner: Any = None,
        account: Account | None = None,
    ) -> PlannedOperation:
        user = owner or self.user
        operation = RecurringOperation.objects.create(
            user=user,
            name=f'Recurring {category.name}',
            type=category.type,
            amount=Decimal(amount),
            account=account or self.account,
            category=category,
            start_date=self.month,
        )
        return PlannedOperation.objects.create(
            recurring=operation,
            anchor_date=self.month.replace(day=15),
            due_date=self.month.replace(day=15),
            amount=Decimal(amount),
            category=category,
            currency=currency,
            status=status,
        )

    def test_preview_previous_month_copies_budgets_and_overall(self) -> None:
        previous = date(2026, 11, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
            alert_threshold=70,
        )
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('0.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.income,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('100000.00'),
        )
        Budget.objects.create(
            user=self.user,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('40000.00'),
            alert_threshold=90,
        )

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='previous_month',
            mode='empty_only',
        )

        self.assertEqual(preview['categories_count'], 2)
        self.assertEqual(preview['expense_total'], Decimal('20000.00'))
        self.assertEqual(preview['income_total'], Decimal('100000.00'))
        self.assertEqual(preview['overall_limit'], Decimal('40000.00'))
        self.assertEqual(preview['overall_alert_threshold'], 90)
        entries = {entry['category_id']: entry for entry in preview['entries']}
        self.assertEqual(
            entries[self.root.pk]['amount_limit'],
            Decimal(20000),
        )
        self.assertEqual(entries[self.root.pk]['alert_threshold'], 70)
        self.assertEqual(
            entries[self.income.pk]['amount_limit'],
            Decimal(100000),
        )
        self.assertFalse(Budget.objects.filter(period=self.month).exists())

    def test_apply_previous_month_empty_only_keeps_manual_and_tree(
        self,
    ) -> None:
        previous = date(2026, 11, 1)
        transport = Category.objects.create(
            user=self.user,
            name='Transport',
            type=TransactionType.EXPENSE,
        )
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
            alert_threshold=70,
        )
        Budget.objects.create(
            user=self.user,
            category=transport,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('500.00'),
            alert_threshold=65,
        )
        Budget.objects.create(
            user=self.user,
            category=self.income,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('100000.00'),
        )
        Budget.objects.create(
            user=self.user,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('5000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('300.00'),
        )
        Budget.objects.create(
            user=self.user,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('9000.00'),
        )

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='previous_month',
            mode='empty_only',
        )
        result = self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='previous_month',
            mode='empty_only',
        )

        self.assertEqual(preview['categories_count'], 2)
        self.assertEqual(preview['expense_total'], Decimal('800.00'))
        self.assertEqual(preview['income_total'], Decimal('100000.00'))
        self.assertEqual(preview['reset_categories_count'], 0)
        self.assertFalse(preview['overall_reset'])
        self.assertIsNone(preview['overall_limit'])
        self.assertEqual(result['categories_count'], 2)
        self.assertFalse(
            Budget.objects.filter(
                user=self.user,
                category=self.root,
                period=self.month,
            ).exists(),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.child,
                period=self.month,
            ).amount_limit,
            Decimal('300.00'),
        )
        transport_budget = Budget.objects.get(
            user=self.user,
            category=transport,
            period=self.month,
        )
        self.assertEqual(transport_budget.amount_limit, Decimal('500.00'))
        self.assertEqual(transport_budget.alert_threshold, 65)
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.income,
                period=self.month,
            ).amount_limit,
            Decimal('100000.00'),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category__isnull=True,
                period=self.month,
            ).amount_limit,
            Decimal('9000.00'),
        )

    def test_apply_previous_month_empty_only_skips_child_when_parent_set(
        self,
    ) -> None:
        previous = date(2026, 11, 1)
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('300.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )

        result = self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='previous_month',
            mode='empty_only',
        )

        self.assertEqual(result['categories_count'], 0)
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.root,
                period=self.month,
            ).amount_limit,
            Decimal('1000.00'),
        )
        self.assertFalse(
            Budget.objects.filter(
                user=self.user,
                category=self.child,
                period=self.month,
            ).exists(),
        )

    def test_apply_previous_month_replace_all_replaces_values(self) -> None:
        previous = date(2026, 11, 1)
        transport = Category.objects.create(
            user=self.user,
            name='Transport',
            type=TransactionType.EXPENSE,
        )
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.income,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('100000.00'),
        )
        Budget.objects.create(
            user=self.user,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('5000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('300.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=transport,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('700.00'),
        )
        Budget.objects.create(
            user=self.user,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('9000.00'),
        )

        result = self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='previous_month',
            mode='replace_all',
        )

        self.assertEqual(result['categories_count'], 2)
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.root,
                period=self.month,
            ).amount_limit,
            Decimal('1000.00'),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.income,
                period=self.month,
            ).amount_limit,
            Decimal('100000.00'),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.child,
                period=self.month,
            ).amount_limit,
            Decimal('0.00'),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=transport,
                period=self.month,
            ).amount_limit,
            Decimal('0.00'),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category__isnull=True,
                period=self.month,
            ).amount_limit,
            Decimal('5000.00'),
        )

    def test_apply_without_source_data_creates_no_records(self) -> None:
        result = self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='previous_month',
            mode='empty_only',
        )

        self.assertTrue(result['source_empty'])
        self.assertEqual(result['categories_count'], 0)
        self.assertFalse(Budget.objects.filter(period=self.month).exists())

    def test_avg_3m_uses_completed_months_tree_and_rounding(self) -> None:
        transport = Category.objects.create(
            user=self.user,
            name='Transport',
            type=TransactionType.EXPENSE,
        )
        small = Category.objects.create(
            user=self.user,
            name='Small',
            type=TransactionType.EXPENSE,
        )
        for month_number, child_amount, transport_amount in (
            (9, '100.00', '50.00'),
            (10, '200.00', '100.00'),
            (11, '300.00', '100.00'),
        ):
            month = date(2026, month_number, 1)
            self._expense(self.child, child_amount, month)
            self._expense(transport, transport_amount, month)
        self._expense(self.child, '5000.00', self.month)
        self._expense(self.child, '9999.00', date(2026, 8, 1))
        self._expense(self.child, '9999.00', date(2027, 1, 1))
        for month_number in (9, 10, 11):
            Transaction.objects.create(
                user=self.user,
                account=self.account,
                category=self.income,
                type=TransactionType.INCOME,
                amount=Decimal('3000.00'),
                date=self._moment(date(2026, month_number, 1)),
            )
        system_category = Category.objects.get(
            user=self.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=system_category,
            type=TransactionType.EXPENSE,
            amount=Decimal('999999.00'),
            date=self._moment(date(2026, 10, 1)),
        )
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=small,
            type=TransactionType.EXPENSE,
            amount=Decimal('30.00'),
            date=self._moment(date(2026, 10, 1)),
        )

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )
        result = self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )

        entries = {entry['category_id']: entry for entry in preview['entries']}
        self.assertEqual(preview['categories_count'], 3)
        self.assertEqual(result['categories_count'], 3)
        self.assertNotIn(self.root.pk, entries)
        self.assertNotIn(small.pk, entries)
        self.assertNotIn(system_category.pk, entries)
        self.assertEqual(entries[self.child.pk]['amount_limit'], Decimal(200))
        self.assertEqual(entries[transport.pk]['amount_limit'], Decimal(100))
        self.assertEqual(
            entries[self.income.pk]['amount_limit'],
            Decimal(3000),
        )
        self.assertEqual(preview['expense_total'], Decimal(300))
        self.assertEqual(preview['income_total'], Decimal(3000))
        self.assertFalse(
            Budget.objects.filter(
                user=self.user,
                category=self.root,
                period=self.month,
            ).exists(),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.child,
                period=self.month,
            ).amount_limit,
            Decimal(200),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.income,
                period=self.month,
            ).amount_limit,
            Decimal(3000),
        )

    def test_avg_3m_skips_rounded_zero_child_without_parent_fallback(
        self,
    ) -> None:
        for month_number in (9, 10, 11):
            month = date(2026, month_number, 1)
            self._expense(self.root, '1000.00', month)
            self._expense(self.child, '20.00', month)

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )
        result = self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )

        self.assertEqual(preview['entries'], [])
        self.assertTrue(preview['source_empty'])
        self.assertEqual(result['categories_count'], 0)
        self.assertFalse(
            Budget.objects.filter(
                user=self.user,
                period=self.month,
            ).exists(),
        )

    def test_avg_3m_uses_max_of_average_and_recurring_operations(
        self,
    ) -> None:
        capped = Category.objects.create(
            user=self.user,
            name='Capped',
            type=TransactionType.EXPENSE,
        )
        covered = Category.objects.create(
            user=self.user,
            name='Covered',
            type=TransactionType.EXPENSE,
        )
        regular_only = Category.objects.create(
            user=self.user,
            name='Regular only',
            type=TransactionType.EXPENSE,
        )
        for month_number in (9, 10, 11):
            month = date(2026, month_number, 1)
            self._expense(capped, '100.00', month)
            self._expense(covered, '500.00', month)
        self._planned(capped, '250.00')
        self._planned(covered, '200.00')
        self._planned(regular_only, '800.00')
        self._planned(
            regular_only,
            '9999.00',
            status=PlannedOperationStatus.SKIPPED,
        )
        self._planned(regular_only, '9999.00', currency='USD')
        system_category = Category.objects.get(
            user=self.user,
            type=TransactionType.EXPENSE,
            system_kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
        )
        self._planned(system_category, '999999.00')

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )
        result = self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )

        entries = {entry['category_id']: entry for entry in preview['entries']}
        self.assertEqual(preview['categories_count'], 3)
        self.assertEqual(result['categories_count'], 3)
        self.assertEqual(entries[capped.pk]['amount_limit'], Decimal('250.00'))
        self.assertEqual(entries[covered.pk]['amount_limit'], Decimal('500.00'))
        self.assertEqual(
            entries[regular_only.pk]['amount_limit'],
            Decimal('800.00'),
        )
        self.assertNotIn(system_category.pk, entries)
        self.assertEqual(preview['expense_total'], Decimal('1550.00'))
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=capped,
                period=self.month,
            ).amount_limit,
            Decimal('250.00'),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=covered,
                period=self.month,
            ).amount_limit,
            Decimal('500.00'),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=regular_only,
                period=self.month,
            ).amount_limit,
            Decimal('800.00'),
        )

    def test_avg_3m_recurring_subcategory_keeps_parent_direct_average(
        self,
    ) -> None:
        for month_number in (9, 10, 11):
            self._expense(
                self.root,
                '1000.00',
                date(2026, month_number, 1),
            )
        self._planned(self.child, '300.00')

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )
        result = self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )

        entries = {entry['category_id']: entry for entry in preview['entries']}
        self.assertEqual(preview['categories_count'], 1)
        self.assertEqual(result['categories_count'], 1)
        self.assertNotIn(self.child.pk, entries)
        self.assertEqual(
            entries[self.root.pk]['amount_limit'],
            Decimal('1300.00'),
        )
        self.assertEqual(preview['expense_total'], Decimal('1300.00'))
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.root,
                period=self.month,
            ).amount_limit,
            Decimal('1300.00'),
        )

    def test_avg_3m_folds_parent_recurring_with_child_average(self) -> None:
        for month_number in (9, 10, 11):
            self._expense(
                self.child,
                '300.00',
                date(2026, month_number, 1),
            )
        self._planned(self.root, '1000.00')

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )
        result = self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )

        entries = {entry['category_id']: entry for entry in preview['entries']}
        self.assertEqual(preview['categories_count'], 1)
        self.assertEqual(result['categories_count'], 1)
        self.assertNotIn(self.child.pk, entries)
        self.assertEqual(
            entries[self.root.pk]['amount_limit'],
            Decimal('1300.00'),
        )
        self.assertEqual(preview['expense_total'], Decimal('1300.00'))
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.root,
                period=self.month,
            ).amount_limit,
            Decimal('1300.00'),
        )
        self.assertFalse(
            Budget.objects.filter(
                user=self.user,
                category=self.child,
                period=self.month,
            ).exists(),
        )

    def test_avg_3m_folds_parent_average_and_recurring_with_child_average(
        self,
    ) -> None:
        for month_number in (9, 10, 11):
            month = date(2026, month_number, 1)
            self._expense(self.root, '2000.00', month)
            self._expense(self.child, '300.00', month)
        self._planned(self.root, '1000.00')

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )

        entries = {entry['category_id']: entry for entry in preview['entries']}
        self.assertEqual(preview['categories_count'], 1)
        self.assertNotIn(self.child.pk, entries)
        self.assertEqual(
            entries[self.root.pk]['amount_limit'],
            Decimal('2300.00'),
        )
        self.assertEqual(preview['expense_total'], Decimal('2300.00'))

    def test_avg_3m_empty_only_keeps_sibling_with_occupied_subcategory(
        self,
    ) -> None:
        occupied_child = self.child
        empty_child = Category.objects.create(
            user=self.user,
            name='Shop',
            type=TransactionType.EXPENSE,
            parent_category=self.root,
        )
        for month_number in (9, 10, 11):
            month = date(2026, month_number, 1)
            self._expense(occupied_child, '500.00', month)
            self._expense(empty_child, '300.00', month)
        self._planned(self.root, '1000.00')
        Budget.objects.create(
            user=self.user,
            category=occupied_child,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('700.00'),
        )

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )
        result = self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
        )

        entries = {entry['category_id']: entry for entry in preview['entries']}
        self.assertEqual(preview['categories_count'], 1)
        self.assertEqual(result['categories_count'], 1)
        self.assertNotIn(self.root.pk, entries)
        self.assertNotIn(occupied_child.pk, entries)
        self.assertEqual(
            entries[empty_child.pk]['amount_limit'],
            Decimal('300.00'),
        )
        self.assertEqual(preview['expense_total'], Decimal('1000.00'))
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=empty_child,
                period=self.month,
            ).amount_limit,
            Decimal('300.00'),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=occupied_child,
                period=self.month,
            ).amount_limit,
            Decimal('700.00'),
        )
        self.assertFalse(
            Budget.objects.filter(
                user=self.user,
                category=self.root,
                period=self.month,
            ).exists(),
        )

    def test_avg_3m_rejects_amount_over_budget_limit(self) -> None:
        self._planned(self.root, '10000000000.00')

        with self.assertRaises(BudgetDataError):
            self.service.preview_autofill(
                self.user,
                self.month,
                'RUB',
                source='avg_3m',
                mode='empty_only',
            )
        with self.assertRaises(BudgetDataError):
            self.service.apply_autofill(
                self.user,
                self.month,
                'RUB',
                source='avg_3m',
                mode='empty_only',
            )
        self.assertFalse(Budget.objects.filter(period=self.month).exists())

    def test_family_avg_3m_includes_member_recurring_operations(
        self,
    ) -> None:
        member = User.objects.create_user(
            username='autofill-recurring-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Autofill recurring family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        member_account = Account.objects.create(
            user=member,
            name_account='Member main',
            currency='RUB',
        )
        member_category = Category.objects.create(
            user=member,
            name='Member rent',
            type=TransactionType.EXPENSE,
        )
        self._planned(self.root, '400.00')
        self._planned(
            member_category,
            '700.00',
            owner=member,
            account=member_account,
        )

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
            users=[self.user, member],
            group=group,
            family_scope=True,
        )
        self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='avg_3m',
            mode='empty_only',
            users=[self.user, member],
            group=group,
            family_scope=True,
        )

        entries = {entry['category_id']: entry for entry in preview['entries']}
        self.assertEqual(entries[self.root.pk]['amount_limit'], Decimal(400))
        self.assertEqual(
            entries[member_category.pk]['amount_limit'],
            Decimal(700),
        )
        self.assertEqual(
            Budget.objects.get(
                user=member,
                category=member_category,
                period=self.month,
            ).amount_limit,
            Decimal(700),
        )

    def test_family_previous_month_copies_owners_and_group_ceiling(
        self,
    ) -> None:
        member = User.objects.create_user(
            username='autofill-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Autofill family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        member_category = Category.objects.create(
            user=member,
            name='Member rent',
            type=TransactionType.EXPENSE,
        )
        previous = date(2026, 11, 1)
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        Budget.objects.create(
            user=member,
            category=member_category,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('2000.00'),
        )
        Budget.objects.create(
            user=self.user,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('999.00'),
        )
        Budget.objects.create(
            group=group,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('5000.00'),
            alert_threshold=75,
        )

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='previous_month',
            mode='empty_only',
            users=[self.user, member],
            group=group,
            family_scope=True,
        )
        self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='previous_month',
            mode='empty_only',
            users=[self.user, member],
            group=group,
            family_scope=True,
        )

        self.assertEqual(preview['categories_count'], 2)
        self.assertEqual(preview['overall_limit'], Decimal('5000.00'))
        self.assertEqual(preview['overall_alert_threshold'], 75)
        self.assertEqual(preview['overall_target'], 'group')
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.root,
                period=self.month,
            ).amount_limit,
            Decimal('1000.00'),
        )
        self.assertEqual(
            Budget.objects.get(
                user=member,
                category=member_category,
                period=self.month,
            ).amount_limit,
            Decimal('2000.00'),
        )
        group_budget = Budget.objects.get(
            group=group,
            user__isnull=True,
            category__isnull=True,
            period=self.month,
        )
        self.assertEqual(group_budget.amount_limit, Decimal('5000.00'))
        self.assertEqual(group_budget.alert_threshold, 75)
        self.assertFalse(
            Budget.objects.filter(
                user=self.user,
                category__isnull=True,
                period=self.month,
            ).exists(),
        )

    def test_preview_empty_only_shows_final_month_plan_totals(self) -> None:
        previous = date(2026, 11, 1)
        transport = Category.objects.create(
            user=self.user,
            name='Transport',
            type=TransactionType.EXPENSE,
        )
        Budget.objects.create(
            user=self.user,
            category=transport,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('2000.00'),
        )
        freelance = Category.objects.create(
            user=self.user,
            name='Freelance',
            type=TransactionType.INCOME,
        )
        Budget.objects.create(
            user=self.user,
            category=freelance,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('10000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('10000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.income,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('50000.00'),
        )

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='previous_month',
            mode='empty_only',
        )

        self.assertEqual(preview['categories_count'], 2)
        self.assertEqual(preview['expense_total'], Decimal('12000.00'))
        self.assertEqual(preview['income_total'], Decimal('60000.00'))

    def test_preview_replace_all_reports_reset_rows_and_overall(self) -> None:
        previous = date(2026, 11, 1)
        transport = Category.objects.create(
            user=self.user,
            name='Transport',
            type=TransactionType.EXPENSE,
        )
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('1000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('300.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=transport,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('700.00'),
        )
        Budget.objects.create(
            user=self.user,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('9000.00'),
        )

        preview = self.service.preview_autofill(
            self.user,
            self.month,
            'RUB',
            source='previous_month',
            mode='replace_all',
        )

        self.assertEqual(preview['categories_count'], 1)
        self.assertEqual(preview['expense_total'], Decimal('1000.00'))
        self.assertEqual(preview['income_total'], Decimal('0.00'))
        self.assertEqual(preview['reset_categories_count'], 2)
        self.assertTrue(preview['overall_reset'])

    def test_overall_if_empty_updates_zero_and_preserves_manual_value(
        self,
    ) -> None:
        repository = self.service.budget_repository
        Budget.objects.create(
            user=self.user,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('0.00'),
        )

        updated = repository.upsert_overall_budget_for_user_if_empty(
            self.user,
            self.month,
            'RUB',
            amount_limit=Decimal('40000.00'),
            alert_threshold=85,
        )

        self.assertIsNotNone(updated)
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category__isnull=True,
                period=self.month,
            ).amount_limit,
            Decimal('40000.00'),
        )
        Budget.objects.filter(
            user=self.user,
            category__isnull=True,
            period=self.month,
        ).update(amount_limit=Decimal('50000.00'), alert_threshold=80)

        preserved = repository.upsert_overall_budget_for_user_if_empty(
            self.user,
            self.month,
            'RUB',
            amount_limit=Decimal('30000.00'),
            alert_threshold=60,
        )

        self.assertIsNone(preserved)
        manual = Budget.objects.get(
            user=self.user,
            category__isnull=True,
            period=self.month,
        )
        self.assertEqual(manual.amount_limit, Decimal('50000.00'))
        self.assertEqual(manual.alert_threshold, 80)

    def test_overall_if_empty_confirms_conflict_by_target_row(self) -> None:
        repository = self.service.budget_repository

        with (
            patch.object(
                QuerySet,
                'exists',
                side_effect=[False, True],
            ),
            patch(
                'hasta_la_vista_money.budget.repositories.'
                'budget_repository.Budget.objects.create',
                side_effect=IntegrityError('duplicate'),
            ),
        ):
            result = repository.upsert_overall_budget_for_user_if_empty(
                self.user,
                self.month,
                'RUB',
                amount_limit=Decimal('40000.00'),
            )

        self.assertIsNone(result)

    def test_overall_if_empty_reraises_unrelated_integrity_error(
        self,
    ) -> None:
        repository = self.service.budget_repository

        with (
            patch(
                'hasta_la_vista_money.budget.repositories.'
                'budget_repository.Budget.objects.create',
                side_effect=IntegrityError('unrelated'),
            ),
            self.assertRaises(IntegrityError),
        ):
            repository.upsert_overall_budget_for_user_if_empty(
                self.user,
                self.month,
                'RUB',
                amount_limit=Decimal('40000.00'),
            )

    def test_apply_empty_only_reports_overall_not_applied_when_skipped(
        self,
    ) -> None:
        previous = date(2026, 11, 1)
        Budget.objects.create(
            user=self.user,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('40000.00'),
        )

        with patch.object(
            self.service.budget_repository,
            'upsert_overall_budget_for_user_if_empty',
            return_value=None,
        ):
            result = self.service.apply_autofill(
                self.user,
                self.month,
                'RUB',
                source='previous_month',
                mode='empty_only',
            )

        self.assertFalse(result['overall_applied'])
        self.assertFalse(
            Budget.objects.filter(
                user=self.user,
                category__isnull=True,
                period=self.month,
            ).exists(),
        )

    def test_apply_empty_only_updates_zero_overall(self) -> None:
        previous = date(2026, 11, 1)
        Budget.objects.create(
            user=self.user,
            period=previous,
            currency='RUB',
            amount_limit=Decimal('40000.00'),
            alert_threshold=90,
        )
        Budget.objects.create(
            user=self.user,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('0.00'),
        )

        self.service.apply_autofill(
            self.user,
            self.month,
            'RUB',
            source='previous_month',
            mode='empty_only',
        )

        overall = Budget.objects.get(
            user=self.user,
            category__isnull=True,
            period=self.month,
        )
        self.assertEqual(overall.amount_limit, Decimal('40000.00'))
        self.assertEqual(overall.alert_threshold, 90)

    def test_family_without_group_is_rejected(self) -> None:
        member = User.objects.create_user(
            username='autofill-member-no-group',
            password='pass',  # nosec B106: test-only password
        )

        with self.assertRaises(BudgetDataError):
            self.service.preview_autofill(
                self.user,
                self.month,
                'RUB',
                source='previous_month',
                mode='empty_only',
                users=[self.user, member],
                group=None,
                family_scope=True,
            )


class BudgetAutofillViewTestCase(TestCase):
    user: ClassVar[User]
    root: ClassVar[Category]
    child: ClassVar[Category]
    income: ClassVar[Category]
    month: ClassVar[date]
    previous: ClassVar[date]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(
            username='autofill-view-user',
            password='pass',  # nosec B106: test-only password
        )
        cls.root = Category.objects.create(
            user=cls.user,
            name='Food',
            type=TransactionType.EXPENSE,
        )
        cls.child = Category.objects.create(
            user=cls.user,
            name='Cafe',
            type=TransactionType.EXPENSE,
            parent_category=cls.root,
        )
        cls.income = Category.objects.create(
            user=cls.user,
            name='Salary',
            type=TransactionType.INCOME,
        )
        cls.month = date(2026, 2, 1)
        cls.previous = date(2026, 1, 1)
        Budget.objects.create(
            user=cls.user,
            category=cls.root,
            period=cls.previous,
            currency='RUB',
            amount_limit=Decimal('20000.00'),
            alert_threshold=70,
        )
        Budget.objects.create(
            user=cls.user,
            category=cls.income,
            period=cls.previous,
            currency='RUB',
            amount_limit=Decimal('100000.00'),
        )
        Budget.objects.create(
            user=cls.user,
            period=cls.previous,
            currency='RUB',
            amount_limit=Decimal('40000.00'),
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def _preview_params(self, **overrides: str) -> dict[str, str]:
        params = {
            'month': '2026-02',
            'source': 'previous_month',
            'mode': 'empty_only',
            'scope': 'my',
            'currency': 'RUB',
        }
        params.update(overrides)
        return params

    def test_preview_htmx_returns_dialog_with_counts_and_totals(self) -> None:
        response = self.client.get(
            reverse('budget:autofill_preview'),
            self._preview_params(),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        self.assertIn('budget-autofill-dialog', content)
        self.assertIn('hx-history="false"', content)
        self.assertIn('Будет заполнено категорий: 2', content)
        self.assertIn('20 000.00 RUB', content)
        self.assertIn('100 000.00 RUB', content)
        self.assertIn('40 000.00 RUB', content)
        self.assertIn(reverse('budget:autofill'), content)
        self.assertIn('role="dialog"', content)
        self.assertIn('id="budget-autofill-apply-form"', content)
        self.assertIn('name="source" value="previous_month"', content)
        self.assertIn('name="mode" value="empty_only"', content)
        self.assertIn('hx-disabled-elt="this"', content)
        self.assertIn(
            'hx-disabled-elt="#budget-autofill-apply-button"',
            content,
        )

    def test_avg_3m_preview_mentions_recurring_operations(self) -> None:
        response = self.client.get(
            reverse('budget:autofill_preview'),
            self._preview_params(source='avg_3m'),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'регулярные операции')

    def test_preview_json_reports_counts_and_totals(self) -> None:
        response = self.client.get(
            reverse('budget:autofill_preview'),
            self._preview_params(),
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        payload = response.json()
        self.assertEqual(payload['categories_count'], 2)
        self.assertEqual(payload['expense_total'], '20000.00')
        self.assertEqual(payload['income_total'], '100000.00')
        self.assertEqual(payload['overall_limit'], '40000.00')
        self.assertEqual(payload['reset_categories_count'], 0)
        self.assertFalse(payload['overall_reset'])
        self.assertTrue(payload['overall_applied'])

    def test_apply_htmx_fills_month_and_returns_workspace(self) -> None:
        response = self.client.post(
            reverse('budget:autofill'),
            self._preview_params(),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        content = response.content.decode()
        self.assertIn('id="budget-month-workspace"', content)
        self.assertIn('Заполнено категорий: 2', content)
        self.assertIn('20 000.00 RUB', content)
        self.assertIn('hx-swap-oob="true"', content)
        self.assertIn('id="budget-autofill-dialog"', content)
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.root,
                period=self.month,
            ).amount_limit,
            Decimal('20000.00'),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.income,
                period=self.month,
            ).amount_limit,
            Decimal('100000.00'),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category__isnull=True,
                period=self.month,
            ).amount_limit,
            Decimal('40000.00'),
        )

    def test_apply_previous_month_early_month_htmx_returns_200(self) -> None:
        for month in ('0001-02', '0001-03'):
            with self.subTest(month=month):
                response = self.client.post(
                    reverse('budget:autofill'),
                    self._preview_params(month=month),
                    HTTP_HX_REQUEST='true',
                )

                self.assertEqual(response.status_code, constants.SUCCESS_CODE)
                self.assertContains(response, 'id="budget-month-workspace"')

    def test_apply_skipped_overall_notice_is_not_ceiling_filled(
        self,
    ) -> None:
        Budget.objects.filter(
            period=self.previous,
            category__isnull=False,
        ).delete()

        with patch(
            'hasta_la_vista_money.budget.repositories.'
            'budget_repository.BudgetRepository.'
            'upsert_overall_budget_for_user_if_empty',
            return_value=None,
        ):
            response = self.client.post(
                reverse('budget:autofill'),
                self._preview_params(),
            )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        payload = response.json()
        self.assertFalse(payload['overall_applied'])
        self.assertEqual(payload['message'], 'Все бюджеты уже заполнены.')
        self.assertNotIn('Общий потолок заполнен.', payload['message'])

    def test_apply_without_source_data_shows_message_and_creates_nothing(
        self,
    ) -> None:
        Budget.objects.all().delete()

        response = self.client.post(
            reverse('budget:autofill'),
            self._preview_params(),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertContains(response, 'В источнике нет данных для заполнения.')
        self.assertFalse(Budget.objects.filter(period=self.month).exists())

    def test_apply_requires_csrf_token_and_works_with_preview_token(
        self,
    ) -> None:
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        missing = csrf_client.post(
            reverse('budget:autofill'),
            self._preview_params(),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(missing.status_code, 403)

        preview_response = csrf_client.get(
            reverse('budget:autofill_preview'),
            self._preview_params(),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(preview_response.status_code, 200)
        content = preview_response.content.decode()
        get_form_match = re.search(
            r'<form\b[^>]*id="budget-autofill-form"[^>]*>.*?</form>',
            content,
            re.DOTALL,
        )
        if get_form_match is None:
            self.fail('Preview form not found')
        self.assertNotIn(
            'csrfmiddlewaretoken',
            get_form_match.group(0),
        )
        apply_form_match = re.search(
            r'<form\b[^>]*id="budget-autofill-apply-form"[^>]*>.*?</form>',
            content,
            re.DOTALL,
        )
        if apply_form_match is None:
            self.fail('Apply form not found')
        token_match = re.search(
            r'name="csrfmiddlewaretoken" value="([^"]+)"',
            apply_form_match.group(0),
        )
        if token_match is None:
            self.fail('CSRF token not found in apply form')
        token = token_match.group(1)

        applied = csrf_client.post(
            reverse('budget:autofill'),
            {**self._preview_params(), 'csrfmiddlewaretoken': token},
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(applied.status_code, 200)

    def test_preview_replace_all_binds_apply_hidden_fields(self) -> None:
        Budget.objects.create(
            user=self.user,
            category=self.child,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('300.00'),
        )
        Budget.objects.create(
            user=self.user,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('9000.00'),
        )
        Budget.objects.filter(
            user=self.user,
            category__isnull=True,
            period=self.previous,
        ).delete()

        response = self.client.get(
            reverse('budget:autofill_preview'),
            self._preview_params(mode='replace_all'),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn('name="mode" value="replace_all"', content)
        self.assertIn('Будет сброшено строк: 1', content)
        self.assertIn('Общий потолок будет сброшен.', content)

    def test_invalid_autofill_params_return_400(self) -> None:
        cases = (
            {'month': 'bad'},
            {'month': '2026-13'},
            {'month': '0001-01'},
            {'month': '0001-03', 'source': 'avg_3m'},
            {'source': 'unknown'},
            {'mode': 'unknown'},
            {'currency': 'ZZZ'},
            {'scope': 'unknown'},
            {'group_id': 'abc'},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                response = self.client.post(
                    reverse('budget:autofill'),
                    self._preview_params(**overrides),
                    HTTP_HX_REQUEST='true',
                )
                self.assertEqual(response.status_code, 400)

    def test_out_of_range_month_and_non_object_json_return_localized_400(
        self,
    ) -> None:
        for source, month in (
            ('previous_month', '0001-01'),
            ('avg_3m', '0001-01'),
            ('avg_3m', '0001-03'),
        ):
            with self.subTest(source=source, month=month):
                response = self.client.get(
                    reverse('budget:autofill_preview'),
                    self._preview_params(month=month, source=source),
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn(
                    'Некорректный месяц для выбранного источника.',
                    str(response.json()),
                )
        for raw_body in ('null', '["month"]'):
            with self.subTest(raw_body=raw_body):
                response = self.client.post(
                    reverse('budget:autofill'),
                    data=raw_body,
                    content_type='application/json',
                    HTTP_HX_REQUEST='true',
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn(
                    'Некорректный формат данных запроса.',
                    str(response.json()),
                )

    def test_family_autofill_uses_group_and_category_owners(self) -> None:
        member = User.objects.create_user(
            username='autofill-view-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='View autofill family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        member_category = Category.objects.create(
            user=member,
            name='Member rent',
            type=TransactionType.EXPENSE,
        )
        Budget.objects.create(
            user=member,
            category=member_category,
            period=self.previous,
            currency='RUB',
            amount_limit=Decimal('3000.00'),
        )
        Budget.objects.create(
            group=group,
            period=self.previous,
            currency='RUB',
            amount_limit=Decimal('60000.00'),
        )

        response = self.client.post(
            reverse('budget:autofill'),
            self._preview_params(
                scope='family',
                group_id=str(group.pk),
            ),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, constants.SUCCESS_CODE)
        self.assertEqual(
            Budget.objects.get(
                category=member_category,
                period=self.month,
            ).user,
            member,
        )
        group_budget = Budget.objects.get(
            group=group,
            user__isnull=True,
            category__isnull=True,
            period=self.month,
        )
        self.assertEqual(group_budget.amount_limit, Decimal('60000.00'))

    def test_family_autofill_owner_filter_limits_candidates_and_reset(
        self,
    ) -> None:
        member = User.objects.create_user(
            username='autofill-owner-member',
            password='pass',  # nosec B106: test-only password
        )
        group = Group.objects.create(name='Owner filter family')
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        FamilyGroupMembership.objects.create(group=group, user=member)
        member_category = Category.objects.create(
            user=member,
            name='Member rent',
            type=TransactionType.EXPENSE,
        )
        Budget.objects.filter(
            user=self.user,
            category=self.root,
            period=self.previous,
            currency='RUB',
        ).update(amount_limit=Decimal('2000.00'))
        Budget.objects.create(
            user=member,
            category=member_category,
            period=self.previous,
            currency='RUB',
            amount_limit=Decimal('3000.00'),
        )
        Budget.objects.create(
            user=self.user,
            category=self.root,
            period=self.month,
            currency='RUB',
            amount_limit=Decimal('500.00'),
        )
        params = self._preview_params(
            scope='family',
            group_id=str(group.pk),
            owner=str(member.pk),
            mode='replace_all',
        )

        preview_response = self.client.get(
            reverse('budget:autofill_preview'),
            params,
        )
        apply_response = self.client.post(
            reverse('budget:autofill'),
            params,
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(
            preview_response.status_code,
            constants.SUCCESS_CODE,
        )
        preview_payload = preview_response.json()
        self.assertEqual(preview_payload['categories_count'], 1)
        self.assertEqual(
            [entry['category_id'] for entry in preview_payload['entries']],
            [member_category.pk],
        )
        self.assertEqual(
            apply_response.status_code,
            constants.SUCCESS_CODE,
        )
        self.assertEqual(
            Budget.objects.get(
                user=member,
                category=member_category,
                period=self.month,
            ).amount_limit,
            Decimal('3000.00'),
        )
        self.assertEqual(
            Budget.objects.get(
                user=self.user,
                category=self.root,
                period=self.month,
            ).amount_limit,
            Decimal('500.00'),
        )

    def test_apply_autofill_rejects_overflowing_amount_without_500(
        self,
    ) -> None:
        account = Account.objects.create(
            user=self.user,
            name_account='Main',
            currency='RUB',
        )
        operation = RecurringOperation.objects.create(
            user=self.user,
            name='Huge rent',
            type=TransactionType.EXPENSE,
            amount=Decimal('10000000000.00'),
            account=account,
            category=self.root,
            start_date=self.month,
        )
        planned_date = self.month.replace(day=15)
        PlannedOperation.objects.create(
            recurring=operation,
            anchor_date=planned_date,
            due_date=planned_date,
            amount=Decimal('10000000000.00'),
            category=self.root,
            currency='RUB',
            status=PlannedOperationStatus.EXPECTED,
        )

        response = self.client.post(
            reverse('budget:autofill'),
            self._preview_params(source='avg_3m'),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(Budget.objects.filter(period=self.month).exists())

    def test_outsider_cannot_autofill_foreign_group(self) -> None:
        group = Group.objects.create(name='Foreign autofill family')
        outsider = User.objects.create_user(
            username='autofill-outsider',
            password='pass',  # nosec B106: test-only password
        )
        FamilyGroupMembership.objects.create(
            group=group,
            user=self.user,
            role=FamilyGroupMembership.Role.OWNER,
        )
        self.client.force_login(outsider)

        response = self.client.post(
            reverse('budget:autofill'),
            self._preview_params(
                scope='family',
                group_id=str(group.pk),
            ),
            HTTP_HX_REQUEST='true',
        )
        preview_response = self.client.get(
            reverse('budget:autofill_preview'),
            self._preview_params(
                scope='family',
                group_id=str(group.pk),
            ),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(preview_response.status_code, 404)
        self.assertFalse(Budget.objects.filter(period=self.month).exists())

    def test_user_without_family_group_gets_403_on_family_scope(self) -> None:
        response = self.client.post(
            reverse('budget:autofill'),
            self._preview_params(scope='family'),
            HTTP_HX_REQUEST='true',
        )

        self.assertEqual(response.status_code, 403)

    def test_month_page_shows_autofill_button_and_empty_hint(self) -> None:
        empty_response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertEqual(empty_response.status_code, constants.SUCCESS_CODE)
        self.assertContains(empty_response, 'Заполнить бюджет')
        self.assertContains(empty_response, 'Заполнить как в прошлом месяце')
        self.assertContains(
            empty_response,
            'Заполнить по среднему за 3 мес.',
        )
        self.assertContains(empty_response, reverse('budget:autofill_preview'))
        self.assertContains(empty_response, 'id="budget-autofill-dialog"')

        self.client.post(
            reverse('budget:autofill'),
            self._preview_params(),
            HTTP_HX_REQUEST='true',
        )
        filled_response = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02'},
        )

        self.assertContains(filled_response, 'Заполнить бюджет')
        self.assertNotContains(
            filled_response,
            'Заполнить как в прошлом месяце',
        )

    def test_family_multi_group_ui_exposes_group_selection_and_group_id(
        self,
    ) -> None:
        first_group = Group.objects.create(name='First autofill family')
        second_group = Group.objects.create(name='Second autofill family')
        for group in (first_group, second_group):
            FamilyGroupMembership.objects.create(
                group=group,
                user=self.user,
                role=FamilyGroupMembership.Role.OWNER,
            )

        page = self.client.get(
            reverse('budget:list'),
            {'month': '2026-02', 'scope': 'family'},
        )

        self.assertEqual(page.status_code, 200)
        self.assertContains(page, first_group.name)
        self.assertContains(page, second_group.name)
        self.assertContains(page, f'group_id={first_group.pk}')
        self.assertContains(page, f'group_id={second_group.pk}')
        self.assertContains(
            page,
            'Выберите семейную группу, чтобы заполнить бюджет.',
        )

        selected = self.client.get(
            reverse('budget:list'),
            {
                'month': '2026-02',
                'scope': 'family',
                'group_id': str(first_group.pk),
            },
        )

        self.assertEqual(selected.status_code, 200)
        self.assertContains(
            selected,
            f'&scope=family&group_id={first_group.pk}',
        )
        preview = self.client.get(
            reverse('budget:autofill_preview'),
            self._preview_params(
                scope='family',
                group_id=str(first_group.pk),
            ),
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(preview.status_code, 200)
        self.assertContains(
            preview,
            f'name="group_id" value="{first_group.pk}"',
        )
        applied = self.client.post(
            reverse('budget:autofill'),
            self._preview_params(
                scope='family',
                group_id=str(first_group.pk),
            ),
            HTTP_HX_REQUEST='true',
        )
        self.assertEqual(applied.status_code, 200)

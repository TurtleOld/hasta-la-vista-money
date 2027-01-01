"""The create form and the schedule preview agree on the same rules."""

from datetime import date
from decimal import Decimal
from typing import Any, ClassVar

from django.test import TestCase
from django.utils import timezone

from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.factories import AccountFactory
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.recurring.forms import (
    RecurringOperationEditForm,
    RecurringOperationForm,
    SchedulePreviewForm,
)
from hasta_la_vista_money.recurring.models import RecurringOperation
from hasta_la_vista_money.transactions.models import Category, TransactionType
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User


def schedule_values(**overrides: Any) -> dict[str, Any]:
    """The schedule part of the create form, valid by default."""
    values: dict[str, Any] = {
        'start_date': '2026-04-09',
        'interval': '1',
        'frequency_unit': 'months',
        'roll_rule': 'none',
        'stop_rule': 'never',
        'stop_date': '',
        'repeat_count': '',
    }
    values.update(overrides)
    return values


class PreviewStopRuleTests(TestCase):
    """A stop the rule cannot honour is an error, never an endless list."""

    def test_date_rule_needs_a_date(self) -> None:
        form = SchedulePreviewForm(
            schedule_values(stop_rule='until_date', stop_date=''),
        )

        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors['stop_date'], ['Укажите дату остановки.'])

    def test_date_rule_refuses_a_date_before_the_start(self) -> None:
        form = SchedulePreviewForm(
            schedule_values(
                stop_rule='until_date',
                stop_date='2026-04-08',
            ),
        )

        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors['stop_date'],
            ['Дата остановки раньше первой плановой даты.'],
        )

    def test_count_rule_needs_a_count(self) -> None:
        form = SchedulePreviewForm(
            schedule_values(stop_rule='after_count', repeat_count=''),
        )

        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors['repeat_count'],
            ['Укажите число повторений.'],
        )

    def test_a_never_ending_rule_forgets_a_zero_count(self) -> None:
        form = SchedulePreviewForm(
            schedule_values(stop_rule='never', repeat_count='0'),
        )

        self.assertTrue(form.is_valid())
        self.assertIsNone(form.cleaned_data['repeat_count'])

    def test_a_never_ending_rule_forgets_a_broken_date(self) -> None:
        form = SchedulePreviewForm(
            schedule_values(stop_rule='never', stop_date='31.31.2026'),
        )

        self.assertTrue(form.is_valid())
        self.assertIsNone(form.cleaned_data['stop_date'])

    def test_a_never_ending_rule_discards_the_other_fields(self) -> None:
        form = SchedulePreviewForm(
            schedule_values(
                stop_rule='never',
                stop_date='2026-12-31',
                repeat_count='4',
            ),
        )

        self.assertTrue(form.is_valid())
        self.assertIsNone(form.cleaned_data['stop_date'])
        self.assertIsNone(form.cleaned_data['repeat_count'])


class CreateFormScheduleTests(TestCase):
    """The create form keeps the very same stop rule checks."""

    user: ClassVar[User]
    account: ClassVar[Account]
    category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()
        cls.account = AccountFactory.create(user=cls.user)
        cls.category = Category.objects.create(
            user=cls.user,
            name='Связь',
            type=TransactionType.EXPENSE,
        )

    def payload(self, **overrides: Any) -> dict[str, Any]:
        values: dict[str, Any] = {
            'name': 'Интернет',
            'type': TransactionType.EXPENSE,
            'amount': '600',
            'account': str(self.account.pk),
            'expense_category': str(self.category.pk),
            'comment': '',
        }
        values.update(schedule_values())
        values.update(overrides)
        return values

    def test_stop_rule_errors_match_the_preview(self) -> None:
        create_form = RecurringOperationForm(
            self.payload(stop_rule='until_date', stop_date=''),
            user=self.user,
        )
        preview_form = SchedulePreviewForm(
            schedule_values(stop_rule='until_date', stop_date=''),
        )

        self.assertFalse(create_form.is_valid())
        self.assertFalse(preview_form.is_valid())
        self.assertEqual(
            create_form.errors['stop_date'],
            preview_form.errors['stop_date'],
        )

    def test_start_date_begins_today_in_the_user_timezone(self) -> None:
        form = RecurringOperationForm(user=self.user)

        self.assertEqual(form['start_date'].value(), timezone.localdate())

    def test_the_hidden_count_field_carries_no_html5_bound(self) -> None:
        form = RecurringOperationForm(user=self.user)

        rendered = str(form['repeat_count'])

        self.assertNotIn('min="1"', rendered)
        self.assertIn('inputmode="numeric"', rendered)
        self.assertIn('recurring-input', rendered)

    def test_the_visible_interval_field_keeps_its_bound(self) -> None:
        form = RecurringOperationForm(user=self.user)

        self.assertIn('min="1"', str(form['interval']))

    def test_amount_is_labelled_as_approximate(self) -> None:
        form = RecurringOperationForm(user=self.user)

        self.assertEqual(str(form['amount'].label), 'Примерная сумма')

    def test_dates_survive_the_mobile_picker(self) -> None:
        form = RecurringOperationForm(user=self.user)

        for name in ('start_date', 'stop_date'):
            rendered = str(form[name])
            self.assertIn('data-flatpickr-disable-mobile', rendered)
            self.assertIn('data-flatpickr', rendered)

    def test_a_zero_count_of_the_count_rule_is_refused(self) -> None:
        form = RecurringOperationForm(
            self.payload(stop_rule='after_count', repeat_count='0'),
            user=self.user,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('repeat_count', form.errors)

    def test_switching_back_to_a_never_ending_rule_drops_the_values(
        self,
    ) -> None:
        form = RecurringOperationForm(
            self.payload(
                stop_rule='never',
                repeat_count='0',
                stop_date='31.31.2026',
            ),
            user=self.user,
        )

        self.assertTrue(form.is_valid())
        self.assertIsNone(form.cleaned_data['repeat_count'])
        self.assertIsNone(form.cleaned_data['stop_date'])

    def test_a_broken_date_of_the_date_rule_is_refused(self) -> None:
        form = RecurringOperationForm(
            self.payload(stop_rule='until_date', stop_date='31.31.2026'),
            user=self.user,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('stop_date', form.errors)

    def test_a_schedule_from_the_past_is_accepted(self) -> None:
        form = RecurringOperationForm(
            self.payload(start_date='2025-01-31'),
            user=self.user,
        )

        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data['start_date'], date(2025, 1, 31))


class CreditAccountIncomeTests(TestCase):
    """A repeating income never fills up a credit account."""

    user: ClassVar[User]
    card: ClassVar[Account]
    account: ClassVar[Account]
    income_category: ClassVar[Category]
    expense_category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()
        cls.card = AccountFactory.create(
            user=cls.user,
            type_account=constants.ACCOUNT_TYPE_CREDIT_CARD,
        )
        cls.account = AccountFactory.create(user=cls.user)
        cls.income_category = Category.objects.create(
            user=cls.user,
            name='Зарплата',
            type=TransactionType.INCOME,
        )
        cls.expense_category = Category.objects.create(
            user=cls.user,
            name='Связь',
            type=TransactionType.EXPENSE,
        )

    def payload(self, **overrides: Any) -> dict[str, Any]:
        values: dict[str, Any] = {
            'name': 'Зарплата',
            'type': TransactionType.INCOME,
            'amount': '600',
            'account': str(self.card.pk),
            'income_category': str(self.income_category.pk),
            'comment': '',
        }
        values.update(schedule_values())
        values.update(overrides)
        return values

    def test_the_create_form_refuses_income_on_a_credit_account(self) -> None:
        form = RecurringOperationForm(self.payload(), user=self.user)

        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors['account'],
            [str(constants.CREDIT_CARD_INCOME_BAN)],
        )

    def test_the_create_form_accepts_income_on_a_debit_account(self) -> None:
        form = RecurringOperationForm(
            self.payload(account=str(self.account.pk)),
            user=self.user,
        )

        self.assertTrue(form.is_valid())

    def test_the_create_form_accepts_an_expense_from_a_credit_account(
        self,
    ) -> None:
        form = RecurringOperationForm(
            self.payload(
                type=TransactionType.EXPENSE,
                expense_category=str(self.expense_category.pk),
                income_category='',
            ),
            user=self.user,
        )

        self.assertTrue(form.is_valid())

    def test_the_edit_form_refuses_moving_the_income_to_a_credit_account(
        self,
    ) -> None:
        operation = RecurringOperation.objects.create(
            user=self.user,
            name='Зарплата',
            type=TransactionType.INCOME,
            amount=Decimal('600.00'),
            account=self.account,
            category=self.income_category,
            start_date=date(2026, 1, 1),
        )

        form = RecurringOperationEditForm(
            self.payload(),
            user=self.user,
            instance=operation,
        )

        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors['account'],
            [str(constants.CREDIT_CARD_INCOME_BAN)],
        )

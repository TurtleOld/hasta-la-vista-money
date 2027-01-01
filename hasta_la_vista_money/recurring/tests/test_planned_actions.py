"""Actions a user performs on a planned date of a recurring operation.

Fulfilling delegates to the transaction service, skipping creates no money,
and a manual link pairs one planned date with one movement in the same
currency — never the other way round.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, cast

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.factories import AccountFactory
from hasta_la_vista_money.recurring.forms import (
    PlannedOperationConfirmForm,
    PlannedOperationLinkForm,
    TransactionCandidateField,
    candidate_label,
)
from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    PlannedOperationStatus,
)
from hasta_la_vista_money.recurring.repositories import (
    PlannedOperationRepository,
    RecurringOperationRepository,
)
from hasta_la_vista_money.recurring.services import RecurringOperationService
from hasta_la_vista_money.recurring.services.planned_operation_actions import (
    PlannedOperationActionService,
)
from hasta_la_vista_money.system.models import AuditLog, AuditOperationKind
from hasta_la_vista_money.transactions.commands import (
    CreateTransactionCommand,
    UpdateTransactionCommand,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User

from .test_views import RecurringViewTestCase, cache_weekend_calendar

if TYPE_CHECKING:
    from hasta_la_vista_money.finance_account.models import Account

TODAY = timezone.localdate()


def _errors(form: Any, field: str) -> str:
    """The messages of one field, as one string to look into."""
    return ' '.join(str(message) for message in form.errors[field])


class PlannedActionTestCase(TestCase):
    """One owner, one expense schedule and one income schedule."""

    user: ClassVar[User]
    expense_category: ClassVar[Category]
    income_category: ClassVar[Category]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = UserFactory.create()
        cls.expense_category = Category.objects.create(
            user=cls.user,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        cls.income_category = Category.objects.create(
            user=cls.user,
            name='Зарплата',
            type=TransactionType.INCOME,
        )

    def setUp(self) -> None:
        cache_weekend_calendar(TODAY.year, TODAY.year + 1, TODAY.year + 2)
        self.account = AccountFactory.create(
            user=self.user,
            balance=Decimal('1000.00'),
        )
        self.schedule_service = RecurringOperationService(
            recurring_repository=RecurringOperationRepository(),
            planned_repository=PlannedOperationRepository(),
            calendar=ApplicationContainer().core.production_calendar(),
        )
        self.service = PlannedOperationActionService(
            planned_repository=PlannedOperationRepository(),
            transaction_service=(
                ApplicationContainer().transactions.transaction_service()
            ),
        )
        self.operation = self.schedule_service.create(
            self.user,
            {
                'name': 'Интернет',
                'type': TransactionType.EXPENSE,
                'amount': Decimal('600.00'),
                'account': self.account,
                'category': self.expense_category,
                'comment': '',
                'start_date': TODAY,
                'interval': 1,
                'frequency_unit': 'months',
                'roll_rule': 'none',
                'stop_rule': 'never',
                'stop_date': None,
                'repeat_count': None,
            },
        )
        self.schedule_service.ensure_planned(self.operation, TODAY)
        first = PlannedOperation.objects.filter(
            recurring=self.operation,
        ).first()
        if first is None:
            self.fail('плановые операции не сгенерированы')
        self.planned = first

    def make_transaction(
        self,
        *,
        owner: 'User | None' = None,
        amount: str = '600.00',
        operation_type: str = TransactionType.EXPENSE,
        account: 'Account | None' = None,
    ) -> Transaction:
        account = account or self.account
        category = self.expense_category
        if operation_type == TransactionType.INCOME:
            category = self.income_category
        return Transaction.objects.create(
            user=owner or self.user,
            account=account,
            category=category,
            amount=Decimal(amount),
            date=timezone.now(),
            type=operation_type,
        )


class ConfirmTests(PlannedActionTestCase):
    """«Подтвердить» creates exactly one movement and closes the date."""

    def test_confirm_creates_the_movement_and_the_balance_moves(self) -> None:
        self.service.confirm(
            self.user,
            self.planned.pk,
            {
                'amount': Decimal('612.50'),
                'date': TODAY,
                'account': self.account,
                'category': self.expense_category,
                'description': 'Интернет',
            },
        )

        self.planned.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.FULFILLED)
        self.assertIsNotNone(self.planned.transaction)
        transaction = self.planned.transaction
        if transaction is None:
            self.fail('операция не связана')
        self.assertEqual(transaction.amount, Decimal('612.50'))
        self.assertEqual(transaction.description, 'Интернет')
        self.assertEqual(transaction.type, TransactionType.EXPENSE)
        self.assertEqual(
            self.account.balance,
            Decimal('1000.00') - Decimal('612.50'),
        )

    def test_second_confirm_creates_no_second_transaction(self) -> None:
        values = {
            'amount': Decimal('600.00'),
            'date': TODAY,
            'account': self.account,
            'category': self.expense_category,
            'description': 'Интернет',
        }
        self.service.confirm(self.user, self.planned.pk, values)

        with self.assertRaises(ValidationError):
            self.service.confirm(self.user, self.planned.pk, values)

        self.assertEqual(Transaction.objects.count(), 1)

    def test_confirm_refuses_an_archived_account(self) -> None:
        self.account.archived_at = timezone.now()
        self.account.save()

        with self.assertRaises(ValidationError):
            self.service.confirm(
                self.user,
                self.planned.pk,
                {
                    'amount': Decimal('600.00'),
                    'date': TODAY,
                    'account': self.account,
                    'category': self.expense_category,
                    'description': 'Интернет',
                },
            )

        self.assertFalse(Transaction.objects.exists())
        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)

    def test_confirm_refuses_a_foreign_planned_date(self) -> None:
        stranger = UserFactory.create()

        with self.assertRaises(PermissionDenied):
            self.service.confirm(
                stranger,
                self.planned.pk,
                {
                    'amount': Decimal('600.00'),
                    'date': TODAY,
                    'account': self.account,
                    'category': self.expense_category,
                    'description': 'Интернет',
                },
            )

    def test_confirm_falls_back_to_another_account_of_the_owner(self) -> None:
        self.account.archived_at = timezone.now()
        self.account.save()
        replacement = AccountFactory.create(user=self.user)

        self.service.confirm(
            self.user,
            self.planned.pk,
            {
                'amount': Decimal('600.00'),
                'date': TODAY,
                'account': replacement,
                'category': self.expense_category,
                'description': 'Интернет',
            },
        )

        replacement.refresh_from_db()
        self.assertEqual(
            replacement.balance,
            Decimal('1000.00') - Decimal('600.00'),
        )

    def test_confirm_refuses_an_account_in_another_currency(self) -> None:
        usd_account = AccountFactory.create(user=self.user, currency='USD')

        with self.assertRaises(ValidationError):
            self.service.confirm(
                self.user,
                self.planned.pk,
                {
                    'amount': Decimal('600.00'),
                    'date': TODAY,
                    'account': usd_account,
                    'category': self.expense_category,
                    'description': 'Интернет',
                },
            )

        self.assertFalse(Transaction.objects.exists())
        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)

    def test_the_confirm_form_names_an_archived_account(self) -> None:
        self.account.archived_at = timezone.now()
        self.account.save()

        form = self._form(account=self.account)

        self.assertFalse(form.is_valid())
        self.assertIn('архиве', _errors(form, 'account'))

    def test_the_confirm_form_names_another_currency(self) -> None:
        usd_account = AccountFactory.create(user=self.user, currency='USD')

        form = self._form(account=usd_account)

        self.assertFalse(form.is_valid())
        self.assertIn('Валюта счёта не совпадает', _errors(form, 'account'))

    def test_the_confirm_form_accepts_an_active_account(self) -> None:
        form = self._form(account=self.account)

        self.assertTrue(form.is_valid(), form.errors)

    def _form(self, *, account: 'Account') -> PlannedOperationConfirmForm:
        return PlannedOperationConfirmForm(
            {
                'amount': '600.00',
                'date': TODAY.isoformat(),
                'account': str(account.pk),
                'category': str(self.expense_category.pk),
                'description': 'Интернет',
            },
            user=self.user,
            planned=self.planned,
        )

    def test_confirm_writes_the_standard_operation_audit(self) -> None:
        self.service.confirm(
            self.user,
            self.planned.pk,
            {
                'amount': Decimal('600.00'),
                'date': TODAY,
                'account': self.account,
                'category': self.expense_category,
                'description': 'Интернет',
            },
        )

        entries = AuditLog.objects.filter(kind=AuditOperationKind.EXPENSE)
        self.assertTrue(
            entries.filter(model_name='transactions.Transaction').exists(),
        )
        self.assertFalse(
            entries.filter(model_name='recurring.PlannedOperation').exists(),
        )


class SkipTests(PlannedActionTestCase):
    """«Пропустить» creates no money at all."""

    def test_skip_changes_the_status_only(self) -> None:
        self.service.skip(self.user, self.planned.pk)

        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.SKIPPED)
        self.assertIsNone(self.planned.transaction)
        self.assertFalse(Transaction.objects.exists())
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.00'))

    def test_skip_refuses_a_fulfilled_date(self) -> None:
        transaction = self.make_transaction()
        PlannedOperation.objects.filter(pk=self.planned.pk).update(
            status=PlannedOperationStatus.FULFILLED,
            transaction=transaction,
        )

        with self.assertRaises(ValidationError):
            self.service.skip(self.user, self.planned.pk)

    def test_restore_returns_a_skipped_date_to_expected(self) -> None:
        self.service.skip(self.user, self.planned.pk)

        self.service.restore(self.user, self.planned.pk)

        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)


class LinkTests(PlannedActionTestCase):
    """Manual linking is one-to-one, same type and same currency."""

    def test_link_closes_the_date_without_creating_money(self) -> None:
        transaction = self.make_transaction()

        self.service.link(self.user, self.planned.pk, transaction.pk)

        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.FULFILLED)
        self.assertEqual(self.planned.transaction, transaction)
        self.assertEqual(Transaction.objects.count(), 1)
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.00'))

    def test_link_accepts_a_movement_from_another_account(self) -> None:
        other_account = AccountFactory.create(user=self.user, currency='RUB')
        transaction = self.make_transaction(account=other_account)

        self.service.link(self.user, self.planned.pk, transaction.pk)

        self.planned.refresh_from_db()
        self.assertEqual(self.planned.transaction, transaction)

    def test_link_refuses_a_movement_of_another_type(self) -> None:
        transaction = self.make_transaction(
            operation_type=TransactionType.INCOME,
        )

        with self.assertRaises(ValidationError):
            self.service.link(self.user, self.planned.pk, transaction.pk)

    def test_link_refuses_a_movement_in_another_currency(self) -> None:
        other_account = AccountFactory.create(user=self.user, currency='USD')
        transaction = self.make_transaction(account=other_account)

        with self.assertRaises(ValidationError):
            self.service.link(self.user, self.planned.pk, transaction.pk)

    def test_link_refuses_a_foreign_movement(self) -> None:
        stranger = UserFactory.create()
        transaction = self.make_transaction(owner=stranger)

        with self.assertRaises(ValidationError):
            self.service.link(self.user, self.planned.pk, transaction.pk)

    def test_link_refuses_a_movement_closed_by_another_date(self) -> None:
        transaction = self.make_transaction()
        second = (
            PlannedOperation.objects.filter(
                recurring=self.operation,
            )
            .exclude(pk=self.planned.pk)
            .first()
        )
        if second is None:
            self.fail('второй плановой операции нет')
        self.service.link(self.user, second.pk, transaction.pk)

        with self.assertRaises(ValidationError):
            self.service.link(self.user, self.planned.pk, transaction.pk)

        self.assertEqual(
            PlannedOperation.objects.filter(
                status=PlannedOperationStatus.FULFILLED,
            ).count(),
            1,
        )

    def test_manual_link_is_one_meaningful_audit_operation(self) -> None:
        transaction = self.make_transaction()

        self.service.link(self.user, self.planned.pk, transaction.pk)

        entries = AuditLog.objects.filter(
            kind=AuditOperationKind.RECURRING_LINK,
        )
        self.assertEqual(entries.count(), 1)
        entry = entries.first()
        if entry is None:
            self.fail('связывание не попало в аудит')
        self.assertEqual(entry.object_name, 'Интернет')

    def test_unlink_returns_the_date_to_expected_and_keeps_the_movement(
        self,
    ) -> None:
        transaction = self.make_transaction()
        self.service.link(self.user, self.planned.pk, transaction.pk)

        self.service.unlink(self.user, self.planned.pk)

        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)
        self.assertIsNone(self.planned.transaction)
        self.assertTrue(Transaction.objects.filter(pk=transaction.pk).exists())

    def test_unlink_is_one_meaningful_audit_operation(self) -> None:
        transaction = self.make_transaction()
        self.service.link(self.user, self.planned.pk, transaction.pk)

        self.service.unlink(self.user, self.planned.pk)

        kinds = set(
            AuditLog.objects.values_list('kind', flat=True),
        )
        self.assertIn(AuditOperationKind.RECURRING_UNLINK, kinds)

    def test_unlink_refuses_an_expected_date(self) -> None:
        with self.assertRaises(ValidationError):
            self.service.unlink(self.user, self.planned.pk)


class CandidateTests(PlannedActionTestCase):
    """The manual pick offers only movements that may be linked."""

    def test_candidates_are_same_type_and_same_currency(self) -> None:
        matching = self.make_transaction()
        other_type = self.make_transaction(
            operation_type=TransactionType.INCOME,
        )
        other_currency = self.make_transaction(
            account=AccountFactory.create(user=self.user, currency='USD'),
        )

        candidates = self.service.candidates(
            self.user,
            self.planned.pk,
        ).movements

        self.assertIn(matching, candidates)
        self.assertNotIn(other_type, candidates)
        self.assertNotIn(other_currency, candidates)

    def test_candidates_skip_already_linked_movements(self) -> None:
        transaction = self.make_transaction()
        self.service.link(self.user, self.planned.pk, transaction.pk)
        second = (
            PlannedOperation.objects.filter(
                recurring=self.operation,
            )
            .exclude(pk=self.planned.pk)
            .first()
        )
        if second is None:
            self.fail('второй плановой операции нет')

        candidates = self.service.candidates(self.user, second.pk).movements

        self.assertNotIn(transaction, candidates)

    def test_candidates_are_limited(self) -> None:
        for _ in range(3):
            self.make_transaction()

        candidates = self.service.candidates(
            self.user,
            self.planned.pk,
        ).movements

        self.assertLessEqual(len(candidates), 3)

    def test_search_narrows_the_candidates(self) -> None:
        internet = self.make_transaction()
        internet.description = 'Домашний интернет'
        internet.save()
        cinema = self.make_transaction(amount='450.00')
        cinema.description = 'Кино'
        cinema.save()

        candidates = self.service.candidates(
            self.user,
            self.planned.pk,
            'Кино',
        ).movements

        self.assertEqual([movement.pk for movement in candidates], [cinema.pk])

    def test_a_nonexistent_date_does_not_break_the_search(self) -> None:
        movement = self.make_transaction(amount='650.00')
        movement.description = '2026-02-31'
        movement.save()

        candidates = self.service.candidates(
            self.user,
            self.planned.pk,
            '2026-02-31',
        ).movements

        self.assertEqual([item.pk for item in candidates], [movement.pk])

    def test_search_by_amount_finds_the_movement(self) -> None:
        wanted = self.make_transaction(amount='650.00')
        self.make_transaction(amount='1200.00')

        candidates = self.service.candidates(
            self.user,
            self.planned.pk,
            '650,00',
        ).movements

        self.assertEqual([movement.pk for movement in candidates], [wanted.pk])


class CandidatePageTests(PlannedActionTestCase):
    """A long list is walked page by page, so nothing stays out of reach."""

    def make_pile(self, count: int) -> list[Transaction]:
        """Movements identical in every field the search looks at."""
        return [
            Transaction.objects.create(
                user=self.user,
                account=self.account,
                category=self.expense_category,
                amount=Decimal('600.00'),
                date=timezone.now(),
                type=TransactionType.EXPENSE,
                description='Абонемент',
            )
            for _ in range(count)
        ]

    def test_the_first_page_says_that_more_follow(self) -> None:
        self.make_pile(constants.RECURRING_LINK_CANDIDATE_LIMIT + 1)

        candidates = self.service.candidates(self.user, self.planned.pk)

        self.assertEqual(
            len(candidates.movements),
            constants.RECURRING_LINK_CANDIDATE_LIMIT,
        )
        self.assertTrue(candidates.has_more)
        self.assertEqual(candidates.page, 1)

    def test_the_last_page_carries_the_rest_and_no_extra(self) -> None:
        self.make_pile(constants.RECURRING_LINK_CANDIDATE_LIMIT + 1)

        candidates = self.service.candidates(
            self.user,
            self.planned.pk,
            page=2,
        )

        self.assertEqual(len(candidates.movements), 1)
        self.assertFalse(candidates.has_more)
        self.assertEqual(candidates.page, 2)


class CandidateLabelTests(PlannedActionTestCase):
    """The pick names each movement so two of them never look alike."""

    def test_a_label_names_date_amount_account_and_category(self) -> None:
        movement = self.make_transaction(amount='650.00')
        movement.description = 'Интернет'
        movement.save()

        label = candidate_label(movement)

        self.assertIn(
            movement.date.strftime(constants.STATEMENT_DATE_FORMAT),
            label,
        )
        self.assertIn('650,00', label)
        self.assertIn('RUB', label)
        self.assertIn(self.account.name_account, label)
        self.assertIn(self.expense_category.name, label)
        self.assertIn('Интернет', label)

    def test_two_movements_of_one_category_look_different(self) -> None:
        first = self.make_transaction(amount='650.00')
        second = self.make_transaction(amount='1200.00')
        second.date = timezone.now() - timedelta(days=7)
        second.account = AccountFactory.create(
            user=self.user,
            name_account='Тинькофф',
        )
        second.save()

        self.assertNotEqual(candidate_label(first), candidate_label(second))

    def test_the_label_names_the_local_day(self) -> None:
        movement = self.make_transaction(amount='650.00')
        movement.date = datetime(2026, 12, 9, 22, 30, tzinfo=UTC)
        movement.save()

        self.assertIn('10.12.2026', candidate_label(movement))

    def test_the_pick_field_uses_that_label(self) -> None:
        movement = self.make_transaction()

        form = PlannedOperationLinkForm(
            user=self.user,
            candidates=self.service.candidates(self.user, self.planned.pk),
        )

        field = cast(
            'TransactionCandidateField',
            form.fields['transaction'],
        )
        self.assertEqual(
            field.label_from_instance(movement),
            candidate_label(movement),
        )


@override_settings(TIME_ZONE='Europe/Moscow')
class CandidateTimezoneTests(PlannedActionTestCase):
    """The day a movement is filed under is the day the user reads."""

    def test_the_search_and_the_label_name_the_same_day(self) -> None:
        movement = self.make_transaction(amount='650.00')
        movement.date = datetime(2026, 12, 9, 22, 30, tzinfo=UTC)
        movement.save()

        self.assertIn('10.12.2026', candidate_label(movement))

        candidates = self.service.candidates(
            self.user,
            self.planned.pk,
            '10.12.2026',
        ).movements

        self.assertEqual([item.pk for item in candidates], [movement.pk])


class LinkedMovementInvariantTests(PlannedActionTestCase):
    """Editing or deleting the movement keeps the link honest."""

    def setUp(self) -> None:
        super().setUp()
        self.transactions = (
            ApplicationContainer().transactions.transaction_service()
        )
        self.transaction = self.transactions.add_transaction(
            CreateTransactionCommand(
                user=self.user,
                account=self.account,
                category=self.expense_category,
                amount=Decimal('600.00'),
                transaction_date=TODAY,
                type_value=TransactionType.EXPENSE,
            ),
        )
        self.service.link(self.user, self.planned.pk, self.transaction.pk)

    def _update(
        self,
        *,
        amount: str = '600.00',
        operation_type: str = TransactionType.EXPENSE,
        account: 'Account | None' = None,
        category: Category | None = None,
        transaction_date: date | None = None,
    ) -> None:
        self.transactions.update_transaction(
            UpdateTransactionCommand(
                user=self.user,
                transaction_obj=self.transaction,
                account=account or self.account,
                category=category
                or (
                    self.expense_category
                    if operation_type == TransactionType.EXPENSE
                    else self.income_category
                ),
                amount=Decimal(amount),
                transaction_date=transaction_date or TODAY,
                type_value=operation_type,
            ),
        )

    def _assert_link_kept(self) -> None:
        self.planned.refresh_from_db()
        self.assertEqual(self.planned.transaction, self.transaction)
        self.assertEqual(self.planned.status, PlannedOperationStatus.FULFILLED)

    def test_allowed_edit_of_the_amount_keeps_the_link(self) -> None:
        self._update(amount='700.00')

        self._assert_link_kept()

    def test_allowed_edit_of_the_date_keeps_the_link(self) -> None:
        self._update(transaction_date=TODAY + timedelta(days=2))

        self._assert_link_kept()

    def test_allowed_edit_of_the_category_keeps_the_link(self) -> None:
        other_category = Category.objects.create(
            user=self.user,
            name='ЖКХ',
            type=TransactionType.EXPENSE,
        )

        self._update(category=other_category)

        self._assert_link_kept()

    def test_allowed_edit_of_the_account_keeps_the_link(self) -> None:
        other_account = AccountFactory.create(user=self.user, currency='RUB')

        self._update(account=other_account)

        self._assert_link_kept()

    def test_changing_the_type_unlinks_the_date(self) -> None:
        self._update(
            amount='1.00',
            operation_type=TransactionType.INCOME,
        )

        self.planned.refresh_from_db()
        self.assertIsNone(self.planned.transaction)
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)

    def test_changing_the_currency_unlinks_the_date(self) -> None:
        other_account = AccountFactory.create(user=self.user, currency='USD')

        self._update(account=other_account)

        self.planned.refresh_from_db()
        self.assertIsNone(self.planned.transaction)
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)

    def test_deleting_the_movement_unlinks_the_date(self) -> None:
        self.transactions.delete_transaction(
            user=self.user,
            transaction_obj=self.transaction,
        )

        self.planned.refresh_from_db()
        self.assertIsNone(self.planned.transaction)
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)
        self.account.refresh_from_db()
        self.assertEqual(self.account.balance, Decimal('1000.00'))


class PlannedActionViewTests(RecurringViewTestCase):
    """The same actions as the browser reaches them."""

    def setUp(self) -> None:
        super().setUp()
        self.client.post(reverse('recurring:create'), self.payload())
        self.client.get(reverse('recurring:list'))
        planned = PlannedOperation.objects.filter(
            recurring__user=self.user,
        ).first()
        if planned is None:
            self.fail('плановые операции не сгенерированы')
        self.planned: PlannedOperation = planned

    def confirm_url(self) -> str:
        return reverse('recurring:planned_confirm', args=[self.planned.pk])

    def valid_payload(self) -> dict[str, str]:
        return {
            'amount': '612.50',
            'date': TODAY.isoformat(),
            'account': str(self.account.pk),
            'category': str(self.expense_category.pk),
            'description': 'Интернет',
        }

    def test_list_shows_the_actions_of_an_expected_date(self) -> None:
        response = self.client.get(reverse('recurring:list'))

        self.assertContains(response, 'Подтвердить')
        self.assertContains(response, 'Связать с операцией')
        self.assertContains(response, 'Пропустить')

    def test_confirm_modal_prefills_the_planned_values(self) -> None:
        response = self.client.get(self.confirm_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '600')
        self.assertContains(response, TODAY.isoformat())
        self.assertContains(
            response,
            self.planned.due_date.strftime('%d.%m.%Y'),
        )
        self.assertContains(response, 'Интернет')

    def test_confirm_creates_one_movement(self) -> None:
        response = self.client.post(self.confirm_url(), self.valid_payload())

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Transaction.objects.count(), 1)
        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.FULFILLED)

    def test_confirm_refuses_an_archived_account_with_a_message(self) -> None:
        self.account.archived_at = timezone.now()
        self.account.save()

        response = self.client.post(
            self.confirm_url(),
            self.valid_payload(),
            follow=True,
        )

        self.assertContains(
            response,
            'Счёт в архиве. Выберите действующий счёт',
        )
        self.assertFalse(Transaction.objects.exists())

    def test_confirm_refuses_an_account_in_another_currency(self) -> None:
        usd_account = AccountFactory.create(user=self.user, currency='USD')

        response = self.client.post(
            self.confirm_url(),
            self.valid_payload() | {'account': str(usd_account.pk)},
            follow=True,
        )

        self.assertContains(response, 'Валюта счёта не совпадает')
        self.assertFalse(Transaction.objects.exists())

    def test_the_dialogs_are_native_and_wired_for_the_browser(self) -> None:
        page = self.client.get(reverse('recurring:list'))
        modal = self.client.get(self.confirm_url())

        self.assertContains(page, 'data-recurring-dialog-open')
        self.assertContains(page, 'js/dist/pages/recurring.js')
        self.assertContains(modal, '<dialog')
        self.assertContains(modal, 'data-recurring-dialog')
        self.assertContains(modal, 'data-recurring-dialog-close')
        self.assertContains(modal, 'aria-labelledby')

    def test_the_link_dialog_offers_a_search_field(self) -> None:
        response = self.client.get(
            reverse('recurring:planned_link', args=[self.planned.pk]),
        )

        self.assertContains(response, 'type="search"')
        self.assertContains(
            response,
            reverse(
                'recurring:planned_link_candidates',
                args=[self.planned.pk],
            ),
        )
        self.assertContains(response, 'hx-history="false"')

    def test_search_shows_only_the_matching_movements(self) -> None:
        internet = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('600.00'),
            date=timezone.now(),
            type=TransactionType.EXPENSE,
            description='Домашний интернет',
        )
        cinema = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('450.00'),
            date=timezone.now(),
            type=TransactionType.EXPENSE,
            description='Кино',
        )

        response = self.client.get(
            reverse(
                'recurring:planned_link_candidates',
                args=[self.planned.pk],
            ),
            {'q': 'Кино'},
        )

        self.assertContains(response, f'value="{cinema.pk}"')
        self.assertNotContains(response, f'value="{internet.pk}"')

    def test_a_nonexistent_date_is_not_a_server_error(self) -> None:
        response = self.client.get(
            reverse(
                'recurring:planned_link_candidates',
                args=[self.planned.pk],
            ),
            {'q': '2026-02-31'},
        )

        self.assertEqual(response.status_code, 200)

    def test_a_second_page_shows_the_movement_left_out(self) -> None:
        pile = [
            Transaction.objects.create(
                user=self.user,
                account=self.account,
                category=self.expense_category,
                amount=Decimal('600.00'),
                date=timezone.now(),
                type=TransactionType.EXPENSE,
                description='Абонемент',
            )
            for _ in range(constants.RECURRING_LINK_CANDIDATE_LIMIT + 1)
        ]
        left_out = pile[0]

        dialog = self.client.get(
            reverse('recurring:planned_link', args=[self.planned.pk]),
        )
        self.assertContains(dialog, 'Показать ещё')

        second_page = self.client.get(
            reverse(
                'recurring:planned_link_candidates',
                args=[self.planned.pk],
            ),
            {'q': '', 'page': '2'},
        )
        self.assertContains(second_page, f'value="{left_out.pk}"')
        self.assertNotContains(second_page, 'Показать ещё')

        response = self.client.post(
            reverse('recurring:planned_link', args=[self.planned.pk]),
            {'transaction': str(left_out.pk)},
        )

        self.assertEqual(response.status_code, 302)
        self.planned.refresh_from_db()
        self.assertEqual(self.planned.transaction, left_out)

    def test_the_second_page_offers_a_way_back_to_the_first(self) -> None:
        for _ in range(constants.RECURRING_LINK_CANDIDATE_LIMIT + 1):
            Transaction.objects.create(
                user=self.user,
                account=self.account,
                category=self.expense_category,
                amount=Decimal('600.00'),
                date=timezone.now(),
                type=TransactionType.EXPENSE,
                description='abonement',
            )

        second_page = self.client.get(
            reverse(
                'recurring:planned_link_candidates',
                args=[self.planned.pk],
            ),
            {'q': 'abonement', 'page': '2'},
        )

        self.assertContains(second_page, 'Назад')
        self.assertContains(second_page, 'q=abonement&amp;page=1')

    def test_the_first_page_has_no_way_back(self) -> None:
        Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('600.00'),
            date=timezone.now(),
            type=TransactionType.EXPENSE,
            description='abonement',
        )

        first_page = self.client.get(
            reverse(
                'recurring:planned_link_candidates',
                args=[self.planned.pk],
            ),
            {'q': 'abonement', 'page': '1'},
        )

        self.assertNotContains(first_page, 'Назад')

    def test_a_movement_beyond_the_visible_page_still_links(self) -> None:
        oldest = None
        for index in range(constants.RECURRING_LINK_CANDIDATE_LIMIT + 1):
            oldest = Transaction.objects.create(
                user=self.user,
                account=self.account,
                category=self.expense_category,
                amount=Decimal('600.00'),
                date=timezone.now() - timedelta(days=index),
                type=TransactionType.EXPENSE,
                description=f'Платёж {index}',
            )
        if oldest is None:
            self.fail('операции не созданы')

        dialog = self.client.get(
            reverse('recurring:planned_link', args=[self.planned.pk]),
        )
        self.assertNotContains(dialog, f'value="{oldest.pk}"')

        response = self.client.post(
            reverse('recurring:planned_link', args=[self.planned.pk]),
            {'transaction': str(oldest.pk)},
        )

        self.assertEqual(response.status_code, 302)
        self.planned.refresh_from_db()
        self.assertEqual(self.planned.transaction, oldest)
        self.assertEqual(self.planned.status, PlannedOperationStatus.FULFILLED)

    def test_skip_button_changes_the_status(self) -> None:
        response = self.client.post(
            reverse('recurring:planned_skip', args=[self.planned.pk]),
        )

        self.assertEqual(response.status_code, 302)
        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.SKIPPED)

    def test_restore_button_returns_the_date(self) -> None:
        self.client.post(
            reverse('recurring:planned_skip', args=[self.planned.pk]),
        )

        self.client.post(
            reverse('recurring:planned_restore', args=[self.planned.pk]),
        )

        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)

    def test_link_modal_lists_suitable_movements(self) -> None:
        transaction = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('600.00'),
            date=timezone.now(),
            type=TransactionType.EXPENSE,
        )

        response = self.client.get(
            reverse('recurring:planned_link', args=[self.planned.pk]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(transaction.pk))

    def test_link_closes_the_date(self) -> None:
        transaction = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('600.00'),
            date=timezone.now(),
            type=TransactionType.EXPENSE,
        )

        response = self.client.post(
            reverse('recurring:planned_link', args=[self.planned.pk]),
            {'transaction': str(transaction.pk)},
        )

        self.assertEqual(response.status_code, 302)
        self.planned.refresh_from_db()
        self.assertEqual(self.planned.transaction, transaction)

    def test_unlink_button_returns_the_date(self) -> None:
        transaction = Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.expense_category,
            amount=Decimal('600.00'),
            date=timezone.now(),
            type=TransactionType.EXPENSE,
        )
        PlannedOperation.objects.filter(pk=self.planned.pk).update(
            status=PlannedOperationStatus.FULFILLED,
            transaction=transaction,
        )

        response = self.client.post(
            reverse('recurring:planned_unlink', args=[self.planned.pk]),
        )

        self.assertEqual(response.status_code, 302)
        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)

    def test_an_outsider_cannot_act_on_a_foreign_date(self) -> None:
        outsider = UserFactory.create()
        self.client.force_login(outsider)

        for url in (
            self.confirm_url(),
            reverse('recurring:planned_link', args=[self.planned.pk]),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

        for url in (
            reverse('recurring:planned_skip', args=[self.planned.pk]),
            reverse('recurring:planned_unlink', args=[self.planned.pk]),
            reverse('recurring:planned_restore', args=[self.planned.pk]),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url).status_code, 404)

    def test_the_forms_carry_no_template_comments(self) -> None:
        content = self.client.get(self.confirm_url()).content.decode()

        self.assertNotIn('{#', content)
        self.assertNotIn('{% comment', content)


class PlannedCurrencyChangeTests(PlannedActionTestCase):
    """A schedule moved to another currency leaves its old dates alone.

    The dates stored before the change expect the money they were planned
    with, so confirming and linking one of them follows the date, not the
    schedule that has moved on to another account.
    """

    def setUp(self) -> None:
        super().setUp()
        self.usd_account = AccountFactory.create(
            user=self.user,
            currency='USD',
            balance=Decimal('100.00'),
        )
        self.old = self._plan_a_date_in_the_past()
        self._move_the_schedule_to_usd()

    def _plan_a_date_in_the_past(self) -> PlannedOperation:
        start = TODAY - timedelta(days=constants.RECURRING_WEEK_DAYS)
        cache_weekend_calendar(
            start.year,
            TODAY.year,
            TODAY.year + 1,
            TODAY.year + 2,
        )
        operation = self.schedule_service.create(
            self.user,
            {
                'name': 'Интернет',
                'type': TransactionType.EXPENSE,
                'amount': Decimal('600.00'),
                'account': self.account,
                'category': self.expense_category,
                'comment': '',
                'start_date': start,
                'interval': 1,
                'frequency_unit': 'months',
                'roll_rule': 'none',
                'stop_rule': 'never',
                'stop_date': None,
                'repeat_count': None,
            },
        )
        self.schedule_service.ensure_planned(operation, TODAY)
        self.schedule = operation
        planned = operation.planned_operations.filter(anchor_date=start).first()
        if planned is None:
            self.fail('прошлая плановая операция не сгенерирована')
        return planned

    def _move_the_schedule_to_usd(self) -> None:
        operation = self.schedule
        self.schedule_service.update(
            operation,
            {
                'name': operation.name,
                'amount': operation.amount,
                'account': self.usd_account,
                'category': operation.category,
                'comment': operation.comment,
                'interval': operation.interval,
                'frequency_unit': operation.frequency_unit,
                'roll_rule': operation.roll_rule,
                'stop_rule': operation.stop_rule,
                'stop_date': operation.stop_date,
                'repeat_count': operation.repeat_count,
            },
            TODAY,
        )

    def _confirm(self) -> None:
        self.service.confirm(
            self.user,
            self.old.pk,
            {
                'amount': Decimal('600.00'),
                'date': self.old.due_date,
                'account': self.account,
                'category': self.expense_category,
                'description': 'Интернет',
            },
        )

    def test_the_schedule_itself_moved_to_the_new_currency(self) -> None:
        self.schedule.refresh_from_db()
        future = self.schedule.planned_operations.filter(due_date__gte=TODAY)
        self.assertEqual(self.schedule.account, self.usd_account)
        self.assertEqual(
            set(future.values_list('currency', flat=True)),
            {'USD'},
        )

    def test_the_old_date_keeps_the_currency_it_was_planned_in(self) -> None:
        self.old.refresh_from_db()

        self.assertEqual(self.old.currency, 'RUB')
        self.assertEqual(self.old.account, self.account)
        self.assertEqual(self.old.status, PlannedOperationStatus.EXPECTED)

    def test_confirming_the_old_date_uses_the_planned_currency(self) -> None:
        self._confirm()

        self.old.refresh_from_db()
        self.assertEqual(self.old.status, PlannedOperationStatus.FULFILLED)
        movement = self.old.transaction
        if movement is None:
            self.fail('операция не связана')
        self.assertEqual(movement.account, self.account)
        self.assertEqual(movement.amount, Decimal('600.00'))

    def test_the_confirm_form_prefills_the_planned_account(self) -> None:
        form = PlannedOperationConfirmForm(
            user=self.user,
            planned=self.old,
        )
        fields = cast('dict[str, Any]', form.fields)

        self.assertEqual(fields['account'].initial, self.account.pk)

    def test_linking_an_old_date_follows_the_planned_currency(self) -> None:
        movement = self.make_transaction()

        self.service.link(self.user, self.old.pk, movement.pk)

        self.old.refresh_from_db()
        self.assertEqual(self.old.transaction, movement)

    def test_a_movement_in_the_new_currency_cannot_close_an_old_date(
        self,
    ) -> None:
        movement = self.make_transaction(account=self.usd_account)

        with self.assertRaises(ValidationError):
            self.service.link(self.user, self.old.pk, movement.pk)

        self.old.refresh_from_db()
        self.assertEqual(self.old.status, PlannedOperationStatus.EXPECTED)

    def test_candidates_follow_the_planned_currency(self) -> None:
        rub_movement = self.make_transaction()
        usd_movement = self.make_transaction(account=self.usd_account)

        candidates = self.service.candidates(self.user, self.old.pk)

        self.assertIn(rub_movement, candidates.movements)
        self.assertNotIn(usd_movement, candidates.movements)

    def test_the_confirm_form_leaves_the_account_empty_when_it_is_archived(
        self,
    ) -> None:
        self.account.archived_at = timezone.now()
        self.account.save()

        form = PlannedOperationConfirmForm(
            user=self.user,
            planned=self.old,
        )
        fields = cast('dict[str, Any]', form.fields)

        self.assertIsNone(fields['account'].initial)

    def test_the_confirm_form_leaves_the_account_empty_when_it_is_gone(
        self,
    ) -> None:
        PlannedOperation.objects.filter(pk=self.old.pk).update(account=None)
        self.old.refresh_from_db()

        form = PlannedOperationConfirmForm(
            user=self.user,
            planned=self.old,
        )
        fields = cast('dict[str, Any]', form.fields)

        self.assertIsNone(fields['account'].initial)

    def test_the_confirm_dialog_names_the_currency_to_choose(self) -> None:
        self.account.archived_at = timezone.now()
        self.account.save()
        self.client.force_login(self.user)

        content = self.client.get(
            reverse('recurring:planned_confirm', args=[self.old.pk]),
        ).content.decode()

        self.assertIn('Выберите действующий счёт в RUB', content)

    def test_the_list_names_the_currency_of_a_date_without_an_account(
        self,
    ) -> None:
        PlannedOperation.objects.filter(pk=self.old.pk).update(account=None)
        self.old.refresh_from_db()
        self.client.force_login(self.user)

        content = self.client.get(reverse('recurring:list')).content.decode()

        self.assertIn('Выберите действующий счёт в RUB', content)

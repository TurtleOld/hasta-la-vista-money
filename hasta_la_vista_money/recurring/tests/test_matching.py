"""Proposed pairings between waiting planned dates and movements.

The matcher only proposes: an equal sum before an approximate one, a
category before a different sum, a seven-day window around the date, and
never a movement that is already used or a pairing the user has ruled out.
What closes a date is always the user's click.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar

from django.contrib.messages import get_messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.finance_account.factories import AccountFactory
from hasta_la_vista_money.recurring.models import (
    DismissedPlannedMatch,
    PlannedOperation,
    PlannedOperationStatus,
    RecurringOperation,
)
from hasta_la_vista_money.recurring.types import MovementCriteria
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User

from .test_views import cache_weekend_calendar

if TYPE_CHECKING:
    from hasta_la_vista_money.finance_account.models import Account
    from hasta_la_vista_money.recurring.protocols import (
        PlannedMatchServiceProtocol,
        PlannedOperationActionServiceProtocol,
        RecurringOperationServiceProtocol,
    )

TODAY = timezone.localdate()


def _moment(day: date) -> datetime:
    """Noon of one day, in the timezone the user reads."""
    return timezone.make_aware(datetime.combine(day, time(hour=12)))


class PlannedMatchTestCase(TestCase):
    """One owner with one expense schedule and one movement to pair."""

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
        container = ApplicationContainer()
        self.match_service: PlannedMatchServiceProtocol = (
            container.recurring.planned_match_service()
        )
        self.actions: PlannedOperationActionServiceProtocol = (
            container.recurring.planned_operation_action_service()
        )
        self.schedule_service: RecurringOperationServiceProtocol = (
            container.recurring.recurring_operation_service()
        )

    def make_schedule(
        self,
        *,
        planned: bool = True,
        owner: 'User | None' = None,
        **overrides: Any,
    ) -> RecurringOperation:
        """One schedule of the owner, planned up to the horizon by default."""
        values: dict[str, Any] = {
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
        }
        values.update(overrides)
        operation = self.schedule_service.create(owner or self.user, values)
        if planned:
            self.schedule_service.ensure_planned(operation, TODAY)
        return operation

    def plan_at(
        self,
        operation: RecurringOperation,
        index: int = 0,
    ) -> PlannedOperation:
        """The ``index``-th planned date of a schedule, oldest first."""
        plans = list(
            PlannedOperation.objects.filter(recurring=operation).order_by(
                'due_date',
            ),
        )
        return plans[index]

    def make_movement(
        self,
        *,
        amount: str = '600.00',
        day: date | None = None,
        category: Category | None = None,
        account: 'Account | None' = None,
        operation_type: str = TransactionType.EXPENSE,
        owner: 'User | None' = None,
        description: str = '',
    ) -> Transaction:
        """One movement of the owner, dated at noon of ``day``."""
        return Transaction.objects.create(
            user=owner or self.user,
            account=account or self.account,
            category=category
            or (
                self.income_category
                if operation_type == TransactionType.INCOME
                else self.expense_category
            ),
            amount=Decimal(amount),
            date=_moment(day or TODAY),
            type=operation_type,
            description=description,
        )

    def suggestions(
        self,
        user: 'User | None' = None,
    ) -> 'list[Any]':
        """What the screen would propose for one owner."""
        return self.match_service.suggestions([user or self.user])

    def matches(self, criteria: MovementCriteria) -> list[PlannedOperation]:
        """What the composer would propose for a movement being typed."""
        return self.match_service.matches_for_movement(self.user, criteria)


class ExactAmountTests(PlannedMatchTestCase):
    """An equal sum is the first thing the matcher trusts."""

    def test_equal_amount_on_the_planned_day_is_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(day=planned.due_date)

        matches = self.suggestions()

        self.assertEqual(
            [(m.planned.pk, m.movement.pk, m.is_exact) for m in matches],
            [(planned.pk, movement.pk, True)],
        )

    def test_equal_amount_beats_a_close_one(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        self.make_movement(amount='690.00', day=planned.due_date)
        exact = self.make_movement(amount='600.00', day=planned.due_date)

        matches = self.suggestions()

        self.assertEqual([m.movement.pk for m in matches], [exact.pk])

    def test_an_amount_off_by_more_than_the_tolerance_is_not_offered(
        self,
    ) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        self.make_movement(amount='721.00', day=planned.due_date)

        self.assertEqual(self.suggestions(), [])

    def test_a_close_amount_is_offered_only_with_the_same_category(
        self,
    ) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        other_category = Category.objects.create(
            user=self.user,
            name='Продукты',
            type=TransactionType.EXPENSE,
        )

        self.make_movement(
            amount='690.00',
            day=planned.due_date,
            category=other_category,
        )
        self.assertEqual(self.suggestions(), [])

        close = self.make_movement(
            amount='690.00',
            day=planned.due_date,
            category=self.expense_category,
        )
        matches = self.suggestions()

        self.assertEqual([m.movement.pk for m in matches], [close.pk])
        self.assertFalse(matches[0].is_exact)


class WindowTests(PlannedMatchTestCase):
    """Only the seven days around the planned date are looked at."""

    def test_a_movement_seven_days_away_is_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(
            day=planned.due_date
            + timedelta(days=constants.RECURRING_MATCH_WINDOW_DAYS),
        )

        matches = self.suggestions()

        self.assertEqual([m.movement.pk for m in matches], [movement.pk])

    def test_a_movement_eight_days_away_is_not_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        self.make_movement(
            day=planned.due_date
            + timedelta(days=constants.RECURRING_MATCH_WINDOW_DAYS + 1),
        )

        self.assertEqual(self.suggestions(), [])

    def test_another_account_of_the_same_type_is_not_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        other_account = AccountFactory.create(user=self.user)
        self.make_movement(day=planned.due_date, account=other_account)

        self.assertEqual(self.suggestions(), [])

    def test_a_movement_of_the_other_type_is_not_offered(self) -> None:
        operation = self.make_schedule(
            type=TransactionType.INCOME,
            category=self.income_category,
        )
        planned = self.plan_at(operation)
        self.make_movement(
            day=planned.due_date,
            category=self.expense_category,
        )

        self.assertEqual(self.suggestions(), [])

    def test_a_movement_of_another_owner_is_not_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        stranger = UserFactory.create()
        stranger_account = AccountFactory.create(user=stranger)
        stranger_category = Category.objects.create(
            user=stranger,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        self.make_movement(
            day=planned.due_date,
            owner=stranger,
            account=stranger_account,
            category=stranger_category,
        )

        self.assertEqual(self.suggestions(), [])


class OneToOneTests(PlannedMatchTestCase):
    """A movement closes one date, and a closed date is not waiting."""

    def test_a_linked_movement_is_not_offered_again(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(day=planned.due_date)
        self.actions.link(self.user, planned.pk, movement.pk)

        self.assertEqual(self.suggestions(), [])

    def test_one_movement_is_offered_for_one_date_only(self) -> None:
        first = self.make_schedule(name='Интернет')
        second = self.make_schedule(name='Телефон')
        first_plan = self.plan_at(first)
        second_plan = self.plan_at(second)
        movement = self.make_movement(day=first_plan.due_date)

        matches = self.suggestions()

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].movement.pk, movement.pk)
        self.assertEqual(matches[0].planned.pk, first_plan.pk)
        self.assertNotEqual(first_plan.pk, second_plan.pk)

    def test_a_fulfilled_date_is_not_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(day=planned.due_date)
        PlannedOperation.objects.filter(pk=planned.pk).update(
            status=PlannedOperationStatus.FULFILLED,
            transaction=movement,
        )

        self.assertEqual(self.suggestions(), [])

    def test_a_dismissed_pairing_is_not_offered_again(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(day=planned.due_date)
        self.match_service.dismiss(self.user, planned.pk, movement.pk)

        self.assertEqual(self.suggestions(), [])
        self.assertEqual(DismissedPlannedMatch.objects.count(), 1)


class DismissTests(PlannedMatchTestCase):
    """«Не оно» is remembered, and it is only the owner's to say."""

    def test_the_refusal_is_stored_once(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(day=planned.due_date)

        self.match_service.dismiss(self.user, planned.pk, movement.pk)
        self.match_service.dismiss(self.user, planned.pk, movement.pk)

        dismissed = DismissedPlannedMatch.objects.get()
        self.assertEqual(dismissed.planned_operation_id, planned.pk)
        self.assertEqual(dismissed.transaction_id, movement.pk)

    def test_a_foreign_planned_date_is_refused(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(day=planned.due_date)
        stranger = UserFactory.create()

        with self.assertRaises(PermissionDenied):
            self.match_service.dismiss(stranger, planned.pk, movement.pk)

        self.assertFalse(DismissedPlannedMatch.objects.exists())

    def test_a_foreign_movement_is_refused(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        stranger = UserFactory.create()
        stranger_account = AccountFactory.create(user=stranger)
        stranger_category = Category.objects.create(
            user=stranger,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        movement = self.make_movement(
            owner=stranger,
            account=stranger_account,
            category=stranger_category,
            day=planned.due_date,
        )

        with self.assertRaises(PermissionDenied):
            self.match_service.dismiss(self.user, planned.pk, movement.pk)

        self.assertFalse(DismissedPlannedMatch.objects.exists())

    def test_a_closed_date_is_not_proposed_any_more(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(day=planned.due_date)
        self.actions.link(self.user, planned.pk, movement.pk)

        with self.assertRaises(PermissionDenied):
            self.match_service.dismiss(self.user, planned.pk, movement.pk)


class ComposerMatchTests(PlannedMatchTestCase):
    """The composer asks which waiting dates the typed movement may close."""

    def criteria(self, **overrides: Any) -> MovementCriteria:
        values: dict[str, Any] = {
            'type_value': TransactionType.EXPENSE,
            'account': self.account,
            'day': TODAY,
            'amount': Decimal('600.00'),
            'category_id': self.expense_category.pk,
        }
        values.update(overrides)
        return MovementCriteria(**values)

    def test_the_waiting_date_of_the_same_type_and_account_is_offered(
        self,
    ) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        matches = self.matches(self.criteria(day=planned.due_date))

        self.assertEqual([item.pk for item in matches], [planned.pk])

    def test_the_planned_dates_are_materialised_on_demand(self) -> None:
        operation = self.make_schedule(planned=False)
        self.assertFalse(
            PlannedOperation.objects.filter(recurring=operation).exists(),
        )

        matches = self.matches(self.criteria())

        self.assertTrue(matches)
        self.assertTrue(
            PlannedOperation.objects.filter(recurring=operation).exists(),
        )

    def test_a_date_of_another_type_is_not_offered(self) -> None:
        operation = self.make_schedule(
            type=TransactionType.INCOME,
            category=self.income_category,
        )
        planned = self.plan_at(operation)

        self.assertEqual(
            self.matches(self.criteria(day=planned.due_date)),
            [],
        )

    def test_a_date_of_another_account_is_not_offered(self) -> None:
        other_account = AccountFactory.create(user=self.user)
        operation = self.make_schedule(account=other_account)
        planned = self.plan_at(operation)

        self.assertEqual(
            self.matches(self.criteria(day=planned.due_date)),
            [],
        )

    def test_a_date_of_another_owner_is_not_offered(self) -> None:
        stranger = UserFactory.create()
        stranger_account = AccountFactory.create(user=stranger)
        stranger_category = Category.objects.create(
            user=stranger,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        stranger_operation = self.make_schedule(
            owner=stranger,
            account=stranger_account,
            category=stranger_category,
        )
        planned = self.plan_at(stranger_operation)

        self.assertEqual(
            self.matches(self.criteria(day=planned.due_date)),
            [],
        )

    def test_an_amount_far_off_is_not_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        self.assertEqual(
            self.matches(
                self.criteria(day=planned.due_date, amount=Decimal('900.00')),
            ),
            [],
        )

    def test_a_close_amount_of_another_category_is_not_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        other_category = Category.objects.create(
            user=self.user,
            name='Продукты',
            type=TransactionType.EXPENSE,
        )

        self.assertEqual(
            self.matches(
                self.criteria(
                    day=planned.due_date,
                    amount=Decimal('690.00'),
                    category_id=other_category.pk,
                ),
            ),
            [],
        )

    def test_an_unknown_amount_narrows_nothing(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        matches = self.matches(
            self.criteria(day=planned.due_date, amount=None),
        )

        self.assertEqual([item.pk for item in matches], [planned.pk])

    def test_only_the_schedules_of_this_shape_are_planned_on_demand(
        self,
    ) -> None:
        income = self.make_schedule(
            planned=False,
            type=TransactionType.INCOME,
            category=self.income_category,
        )
        other_account = AccountFactory.create(user=self.user)
        elsewhere = self.make_schedule(
            planned=False,
            account=other_account,
        )
        matching = self.make_schedule(planned=False)

        self.matches(self.criteria())

        self.assertFalse(
            PlannedOperation.objects.filter(recurring=income).exists(),
        )
        self.assertFalse(
            PlannedOperation.objects.filter(recurring=elsewhere).exists(),
        )
        self.assertTrue(
            PlannedOperation.objects.filter(recurring=matching).exists(),
        )

    def test_the_nearest_date_comes_first(self) -> None:
        operation = self.make_schedule()
        first = self.plan_at(operation, 0)

        matches = self.matches(self.criteria(day=first.due_date))

        self.assertTrue(matches)
        self.assertEqual(matches[0].pk, first.pk)


class TwoPassTests(PlannedMatchTestCase):
    """Equal sums are placed before approximate ones."""

    def test_an_equal_sum_belongs_to_the_later_date_it_matches(self) -> None:
        early = self.make_schedule(
            name='Связь',
            amount=Decimal('475.00'),
        )
        late = self.make_schedule(
            name='Интернет',
            amount=Decimal('550.00'),
            start_date=TODAY + timedelta(days=2),
        )
        early_plan = self.plan_at(early)
        late_plan = self.plan_at(late)
        movement = self.make_movement(
            amount='550.00',
            day=late_plan.due_date,
        )

        matches = self.suggestions()

        self.assertEqual(
            [(m.planned.pk, m.movement.pk, m.is_exact) for m in matches],
            [(late_plan.pk, movement.pk, True)],
        )
        self.assertNotEqual(early_plan.pk, late_plan.pk)


class ScreenTests(PlannedMatchTestCase):
    """The recurring screen proposes the pairings and acts only on a click."""

    def setUp(self) -> None:
        super().setUp()
        self.client.force_login(self.user)

    def test_the_block_shows_both_actions(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(
            day=planned.due_date,
            description='Списание за интернет',
        )

        response = self.client.get(reverse('recurring:list'))

        self.assertContains(response, 'Предложенные совпадения')
        self.assertContains(response, 'Связать с операцией')
        self.assertContains(response, 'Не оно')
        self.assertContains(response, 'Списание за интернет')
        self.assertContains(
            response,
            f'name="transaction" value="{movement.pk}"',
        )

    def test_an_empty_screen_proposes_nothing(self) -> None:
        self.make_schedule()

        response = self.client.get(reverse('recurring:list'))

        self.assertNotContains(response, 'Предложенные совпадения')

    def test_the_link_button_closes_the_date(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(day=planned.due_date)

        response = self.client.post(
            reverse('recurring:planned_link', args=[planned.pk]),
            {'transaction': movement.pk},
        )

        self.assertEqual(response.status_code, 302)
        planned.refresh_from_db()
        self.assertEqual(planned.status, PlannedOperationStatus.FULFILLED)
        self.assertEqual(planned.transaction_id, movement.pk)

    def test_the_refusal_hides_the_proposal(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(day=planned.due_date)

        response = self.client.post(
            reverse('recurring:planned_match_dismiss', args=[planned.pk]),
            {'transaction': movement.pk},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(DismissedPlannedMatch.objects.count(), 1)
        self.assertNotContains(
            self.client.get(reverse('recurring:list')),
            'Предложенные совпадения',
        )

    def test_a_non_ascii_digit_is_refused_by_the_refusal_action(
        self,
    ) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        response = self.client.post(
            reverse('recurring:planned_match_dismiss', args=[planned.pk]),
            {'transaction': '\u00b2'},
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(DismissedPlannedMatch.objects.exists())

    def test_a_stranger_cannot_dismiss_a_pairing(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(day=planned.due_date)
        self.client.force_login(UserFactory.create())

        response = self.client.post(
            reverse('recurring:planned_match_dismiss', args=[planned.pk]),
            {'transaction': movement.pk},
        )

        self.assertEqual(response.status_code, 404)
        self.assertFalse(DismissedPlannedMatch.objects.exists())


class ComposerEndpointTests(PlannedMatchTestCase):
    """The composer endpoint answers only about the caller's own dates."""

    def setUp(self) -> None:
        super().setUp()
        self.api = APIClient()
        self.api.force_authenticate(user=self.user)

    def get_matches(self, **params: Any) -> Any:
        return self.api.get(reverse('recurring:matches'), params)

    def test_authentication_is_required(self) -> None:
        response = APIClient().get(
            reverse('recurring:matches'),
            {
                'type': TransactionType.EXPENSE,
                'account': str(self.account.pk),
            },
        )

        self.assertIn(response.status_code, (401, 403))

    def test_a_web_session_without_a_jwt_cookie_is_accepted(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('recurring:matches'),
            {
                'type': TransactionType.EXPENSE,
                'account': str(self.account.pk),
                'date': planned.due_date.isoformat(),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item['id'] for item in response.json()['matches']],
            [planned.pk],
        )

    def test_the_waiting_date_is_returned_for_the_composer(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        response = self.get_matches(
            type=TransactionType.EXPENSE,
            account=self.account.pk,
            date=planned.due_date.isoformat(),
            amount='600.00',
            category=self.expense_category.pk,
        )

        self.assertEqual(response.status_code, 200)
        matches = response.json()['matches']
        self.assertEqual([item['id'] for item in matches], [planned.pk])
        self.assertEqual(matches[0]['name'], 'Интернет')
        self.assertEqual(matches[0]['currency'], 'RUB')

    def test_the_earliest_possible_date_is_answered(self) -> None:
        response = self.get_matches(
            type=TransactionType.EXPENSE,
            account=self.account.pk,
            date=date.min.isoformat(),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['matches'], [])

    def test_the_latest_possible_date_is_answered(self) -> None:
        response = self.get_matches(
            type=TransactionType.EXPENSE,
            account=self.account.pk,
            date=date.max.isoformat(),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['matches'], [])

    def test_the_snapshot_account_is_named(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        other_account = AccountFactory.create(
            user=self.user,
            name_account='Новый счёт',
        )
        RecurringOperation.objects.filter(pk=operation.pk).update(
            account=other_account,
        )

        response = self.get_matches(
            type=TransactionType.EXPENSE,
            account=self.account.pk,
            date=planned.due_date.isoformat(),
            amount='600.00',
            category=self.expense_category.pk,
        )

        matches = response.json()['matches']
        self.assertEqual([item['id'] for item in matches], [planned.pk])
        self.assertEqual(matches[0]['account_name'], self.account.name_account)

    def test_a_foreign_account_is_refused(self) -> None:
        stranger = UserFactory.create()
        stranger_account = AccountFactory.create(user=stranger)

        response = self.get_matches(
            type=TransactionType.EXPENSE,
            account=stranger_account.pk,
        )

        self.assertEqual(response.status_code, 400)

    def test_another_owner_date_is_not_returned(self) -> None:
        stranger = UserFactory.create()
        AccountFactory.create(user=stranger)
        self.api.force_authenticate(user=stranger)

        response = self.get_matches(
            type=TransactionType.EXPENSE,
            account=self.account.pk,
        )

        self.assertEqual(response.status_code, 400)


class ComposerLinkTests(PlannedMatchTestCase):
    """Saving with a chosen date closes it and creates one movement."""

    def setUp(self) -> None:
        super().setUp()
        self.client.force_login(self.user)

    def payload(self, **overrides: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            'operation_type': 'expense',
            'category': self.expense_category.pk,
            'account': self.account.pk,
            'date': '2026-04-01T12:00',
            'amount': '612.50',
            'description': 'Интернет',
        }
        data.update(overrides)
        return data

    def test_the_form_offers_the_linking_option(self) -> None:
        response = self.client.get(reverse('finances_create'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Связать с плановой операцией')
        self.assertContains(response, 'name="planned_operation"')
        self.assertContains(response, reverse('recurring:matches'))

    def test_saving_with_a_chosen_date_closes_it_once(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        response = self.client.post(
            reverse('finances_create'),
            self.payload(
                planned_operation=planned.pk,
                date=f'{planned.due_date.isoformat()}T12:00',
            ),
        )

        self.assertEqual(response.status_code, 302)
        planned.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(planned.status, PlannedOperationStatus.FULFILLED)
        self.assertEqual(Transaction.objects.count(), 1)
        movement = Transaction.objects.get()
        self.assertEqual(planned.transaction_id, movement.pk)
        self.assertEqual(movement.amount, Decimal('612.50'))
        self.assertEqual(
            self.account.balance,
            Decimal('1000.00') - Decimal('612.50'),
        )

    def test_a_repeated_submit_creates_no_second_movement(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        payload = self.payload(
            planned_operation=planned.pk,
            date=f'{planned.due_date.isoformat()}T12:00',
        )
        self.client.post(reverse('finances_create'), payload)
        response = self.client.post(reverse('finances_create'), payload)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Transaction.objects.count(), 1)
        self.account.refresh_from_db()
        self.assertEqual(
            self.account.balance,
            Decimal('1000.00') - Decimal('612.50'),
        )

    def test_a_broken_choice_is_an_error_not_a_plain_operation(self) -> None:
        self.make_schedule()

        response = self.client.post(
            reverse('finances_create'),
            self.payload(planned_operation='abc'),
        )

        messages = [str(item) for item in get_messages(response.wsgi_request)]
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], reverse('finances_create'))
        self.assertTrue(
            any('плановую операцию' in message for message in messages),
            messages,
        )
        self.assertFalse(Transaction.objects.exists())

    def test_a_non_ascii_digit_choice_is_a_form_error(self) -> None:
        self.make_schedule()

        response = self.client.post(
            reverse('finances_create'),
            self.payload(planned_operation='\u00b2'),
        )

        stored = [str(item) for item in get_messages(response.wsgi_request)]
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], reverse('finances_create'))
        self.assertTrue(
            any('плановую операцию' in message for message in stored),
            stored,
        )
        self.assertFalse(Transaction.objects.exists())

    def test_an_unknown_planned_date_creates_nothing(self) -> None:
        self.make_schedule()

        self.client.post(
            reverse('finances_create'),
            self.payload(planned_operation=999_999),
        )

        self.assertFalse(Transaction.objects.exists())

    def test_another_account_of_the_owner_does_not_close_the_date(
        self,
    ) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        other_account = AccountFactory.create(
            user=self.user,
            balance=Decimal('1000.00'),
        )

        self.client.post(
            reverse('finances_create'),
            self.payload(
                planned_operation=planned.pk,
                account=other_account.pk,
            ),
        )

        self.assertFalse(Transaction.objects.exists())
        planned.refresh_from_db()
        self.assertEqual(planned.status, PlannedOperationStatus.EXPECTED)
        other_account.refresh_from_db()
        self.assertEqual(other_account.balance, Decimal('1000.00'))

    def test_a_one_rouble_movement_does_not_close_the_date(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        self.client.post(
            reverse('finances_create'),
            self.payload(planned_operation=planned.pk, amount='1.00'),
        )

        self.assertFalse(Transaction.objects.exists())
        planned.refresh_from_db()
        self.assertEqual(planned.status, PlannedOperationStatus.EXPECTED)

    def test_a_day_outside_the_window_does_not_close_the_date(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        far_day = planned.due_date + timedelta(
            days=constants.RECURRING_MATCH_WINDOW_DAYS * 2,
        )

        self.client.post(
            reverse('finances_create'),
            self.payload(
                planned_operation=planned.pk,
                date=f'{far_day.isoformat()}T12:00',
            ),
        )

        self.assertFalse(Transaction.objects.exists())
        planned.refresh_from_db()
        self.assertEqual(planned.status, PlannedOperationStatus.EXPECTED)

    def test_a_foreign_planned_date_creates_nothing(self) -> None:
        stranger = UserFactory.create()
        stranger_account = AccountFactory.create(user=stranger)
        stranger_category = Category.objects.create(
            user=stranger,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        operation = self.make_schedule(
            owner=stranger,
            account=stranger_account,
            category=stranger_category,
        )
        planned = self.plan_at(operation)

        response = self.client.post(
            reverse('finances_create'),
            self.payload(planned_operation=planned.pk),
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(Transaction.objects.exists())
        planned.refresh_from_db()
        self.assertEqual(planned.status, PlannedOperationStatus.EXPECTED)

    def test_saving_without_a_chosen_date_creates_a_plain_movement(
        self,
    ) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        self.client.post(reverse('finances_create'), self.payload())

        self.assertEqual(Transaction.objects.count(), 1)
        planned.refresh_from_db()
        self.assertEqual(planned.status, PlannedOperationStatus.EXPECTED)
        self.assertIsNone(planned.transaction_id)

    def test_confirm_refuses_a_category_of_the_other_type(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        with self.assertRaises(ValidationError):
            self.actions.confirm(
                self.user,
                planned.pk,
                {
                    'amount': Decimal('600.00'),
                    'date': date(2026, 4, 1),
                    'account': self.account,
                    'category': self.income_category,
                    'description': 'Интернет',
                },
            )

        self.assertFalse(Transaction.objects.exists())


class OwnedScheduleGuardTests(PlannedMatchTestCase):
    """The matcher reads the owner's schedules only."""

    def test_suggestions_of_a_family_member_stay_out_of_another_scope(
        self,
    ) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        self.make_movement(day=planned.due_date)
        stranger = UserFactory.create()

        self.assertEqual(self.match_service.suggestions([stranger]), [])
        self.assertEqual(
            PlannedOperation.objects.get(pk=planned.pk).status,
            PlannedOperationStatus.EXPECTED,
        )

    def test_the_far_past_is_not_paired_by_its_own(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation, 3)
        self.make_movement(day=planned.due_date)

        matches = self.suggestions()

        self.assertTrue(matches)
        self.assertTrue(
            all(
                abs((m.movement.date.date() - m.planned.due_date).days)
                <= constants.RECURRING_MATCH_WINDOW_DAYS
                for m in matches
            ),
        )


class RowProposalTests(PlannedMatchTestCase):
    """The markup asks which waiting date each statement row closes."""

    def criteria(self, **overrides: Any) -> MovementCriteria:
        values: dict[str, Any] = {
            'type_value': TransactionType.EXPENSE,
            'account': self.account,
            'day': TODAY,
            'amount': Decimal('600.00'),
            'category_id': None,
        }
        values.update(overrides)
        return MovementCriteria(**values)

    def proposals(
        self,
        rows: dict[int, MovementCriteria],
    ) -> dict[int, PlannedOperation]:
        return self.match_service.proposals_for_criteria(self.user, rows)

    def test_the_waiting_date_of_a_row_is_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        offers = self.proposals(
            {7: self.criteria(day=planned.due_date)},
        )

        self.assertEqual(list(offers), [7])
        self.assertEqual(offers[7].pk, planned.pk)

    def test_a_row_of_another_sum_is_not_offered_without_a_category(
        self,
    ) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        self.assertEqual(
            self.proposals(
                {
                    7: self.criteria(
                        day=planned.due_date,
                        amount=Decimal(690),
                    ),
                },
            ),
            {},
        )

    def test_a_row_of_another_type_is_not_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)

        self.assertEqual(
            self.proposals(
                {
                    7: self.criteria(
                        day=planned.due_date,
                        type_value=TransactionType.INCOME,
                    ),
                },
            ),
            {},
        )

    def test_a_closed_date_is_not_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        self.actions.skip(self.user, planned.pk)

        self.assertEqual(
            self.proposals({7: self.criteria(day=planned.due_date)}),
            {},
        )

    def test_one_date_is_offered_for_one_row_only(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        rows = {
            1: self.criteria(day=planned.due_date),
            2: self.criteria(day=planned.due_date),
        }

        offers = self.proposals(rows)

        self.assertEqual(len(offers), 1)
        self.assertEqual(next(iter(offers.values())).pk, planned.pk)

    def test_the_dates_are_materialised_on_demand(self) -> None:
        operation = self.make_schedule(planned=False)
        self.assertFalse(
            PlannedOperation.objects.filter(recurring=operation).exists(),
        )

        offers = self.proposals({7: self.criteria()})

        self.assertTrue(offers)
        self.assertTrue(
            PlannedOperation.objects.filter(recurring=operation).exists(),
        )

    def test_a_row_far_from_the_date_is_not_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        far_day = planned.due_date + timedelta(
            days=constants.RECURRING_MATCH_WINDOW_DAYS + 1,
        )

        self.assertEqual(
            self.proposals({7: self.criteria(day=far_day)}),
            {},
        )


class MovementProposalTests(PlannedMatchTestCase):
    """The reconciliation asks which date each imported movement closes."""

    def proposals(
        self,
        movements: list[Transaction],
    ) -> dict[int, Any]:
        return self.match_service.proposals_for_movements(
            self.user,
            movements,
        )

    def test_the_waiting_date_of_a_movement_is_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(
            day=planned.due_date,
            description='Списание за интернет',
        )

        offers = self.proposals([movement])

        self.assertEqual(list(offers), [movement.pk])
        self.assertEqual(offers[movement.pk].planned.pk, planned.pk)
        self.assertTrue(offers[movement.pk].is_exact)

    def test_a_linked_movement_is_not_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(day=planned.due_date)
        self.actions.link(self.user, planned.pk, movement.pk)

        self.assertEqual(self.proposals([movement]), {})

    def test_a_dismissed_pairing_is_not_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(day=planned.due_date)
        self.match_service.dismiss(self.user, planned.pk, movement.pk)

        self.assertEqual(self.proposals([movement]), {})

    def test_one_date_is_offered_for_one_movement_only(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movements = [
            self.make_movement(day=planned.due_date),
            self.make_movement(day=planned.due_date),
        ]

        offers = self.proposals(movements)

        self.assertEqual(len(offers), 1)
        self.assertEqual(
            next(iter(offers.values())).planned.pk,
            planned.pk,
        )

    def test_a_movement_of_another_owner_is_not_offered(self) -> None:
        stranger = UserFactory.create()
        stranger_account = AccountFactory.create(user=stranger)
        stranger_category = Category.objects.create(
            user=stranger,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        operation = self.make_schedule(
            owner=stranger,
            account=stranger_account,
            category=stranger_category,
        )
        planned = self.plan_at(operation)
        movement = self.make_movement(
            day=planned.due_date,
            owner=stranger,
            account=stranger_account,
            category=stranger_category,
        )

        self.assertEqual(self.proposals([movement]), {})

    def test_a_movement_outside_the_window_is_not_offered(self) -> None:
        operation = self.make_schedule()
        planned = self.plan_at(operation)
        movement = self.make_movement(
            day=planned.due_date
            + timedelta(days=constants.RECURRING_MATCH_WINDOW_DAYS + 1),
        )

        self.assertEqual(self.proposals([movement]), {})

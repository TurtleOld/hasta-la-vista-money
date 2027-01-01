"""Proposed links between statement rows and waiting planned dates.

Both statement screens propose the planned date a movement probably closes;
neither one links anything without the owner's click. The markup closes a
date together with the single movement it posts, and the reconciliation
closes one with a movement the import already created.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, ClassVar, cast

from django.http import QueryDict
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.core.models import ProductionCalendarYear
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.recurring.models import (
    DismissedPlannedMatch,
    PlannedOperation,
    PlannedOperationStatus,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import (
    BankStatementRow,
    BankStatementUpload,
    MerchantCategory,
    User,
)
from hasta_la_vista_money.users.services.statement_markup import (
    StatementMarkupConflictError,
)


def cache_weekend_calendar(*years: int) -> None:
    """Store an empty production calendar so no year needs the network."""
    for year in years:
        ProductionCalendarYear.objects.update_or_create(
            year=year,
            defaults={'non_working_days': [], 'working_weekends': []},
        )


class StatementPlannedMatchFixture(TestCase):
    """One owner, one bank account and one monthly expense schedule."""

    user: ClassVar[User]
    account: ClassVar[Account]
    category: ClassVar[Category]
    upload: ClassVar[BankStatementUpload]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='РосДорБанк',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        cls.category = Category.objects.create(
            user=cls.user,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        cls.upload = BankStatementUpload.objects.create(
            user=cls.user,
            account=cls.account,
            pdf_file='rosdorbank.pdf',
            status=BankStatementUpload.Status.AWAITING_CONFIRMATION,
        )

    def setUp(self) -> None:
        self.today = timezone.localdate()
        cache_weekend_calendar(
            self.today.year,
            self.today.year + 1,
            self.today.year + 2,
        )
        self.schedules = (
            ApplicationContainer().recurring.recurring_operation_service()
        )
        self.client.force_login(self.user)

    def schedule(self, **overrides: Any) -> PlannedOperation:
        """One planned internet bill, and the first date it promised."""
        values: dict[str, Any] = {
            'name': 'Интернет',
            'type': TransactionType.EXPENSE,
            'amount': Decimal('600.00'),
            'account': self.account,
            'category': self.category,
            'comment': '',
            'start_date': self.today,
            'interval': 1,
            'frequency_unit': 'months',
            'roll_rule': 'none',
            'stop_rule': 'never',
            'stop_date': None,
            'repeat_count': None,
        }
        values.update(overrides)
        operation = self.schedules.create(self.user, values)
        self.schedules.ensure_planned(operation, self.today)
        return PlannedOperation.objects.filter(recurring=operation).order_by(
            'due_date',
        )[0]

    @staticmethod
    def moment(day: date) -> datetime:
        """Midnight of one day, in the timezone the user reads."""
        return datetime.combine(
            day,
            time.min,
            tzinfo=timezone.get_current_timezone(),
        )

    def row(
        self,
        *,
        amount: str = '600.00',
        day: date | None = None,
        position: int = 0,
        kind: str = 'card',
        decision: str = BankStatementRow.Decision.AWAITING_MARKUP,
        movement: Transaction | None = None,
    ) -> BankStatementRow:
        return BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type=TransactionType.EXPENSE,
            transaction_date=self.moment(day or self.today),
            amount=Decimal(amount),
            description='СПИСАНИЕ ЗА ИНТЕРНЕТ',
            source_ref=f'{position}-{self.today.isoformat()}',
            source_row_position=position,
            merchant_key='INTERNET',
            kind=kind,
            decision=decision,
            transaction=movement,
        )

    def movement(self, *, amount: str = '600.00') -> Transaction:
        return Transaction.objects.create(
            user=self.user,
            account=self.account,
            category=self.category,
            amount=Decimal(amount),
            date=self.moment(self.today),
            type=TransactionType.EXPENSE,
            description='СПИСАНИЕ ЗА ИНТЕРНЕТ',
        )


class MarkupPlannedLinkTests(StatementPlannedMatchFixture):
    """The markup row offers a waiting date and closes it when posted."""

    def url(self) -> str:
        return reverse(
            'finance_account:bank_statement_markup',
            args=[self.upload.pk],
        )

    def decide(self, payload: dict[str, str]) -> int:
        return self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            payload,
        ).status_code

    def test_the_page_offers_the_waiting_date_of_the_row(self) -> None:
        planned = self.schedule()
        row = self.row()

        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Интернет')
        self.assertContains(response, f'name="planned-{row.pk}"')
        self.assertContains(response, f'value="{planned.pk}"')
        self.assertContains(response, 'Связать при проведении')

    def test_a_row_of_another_sum_is_not_offered(self) -> None:
        self.schedule()
        row = self.row(amount='999.00')

        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, f'name="planned-{row.pk}"')

    def test_posting_the_link_closes_the_date_once(self) -> None:
        planned = self.schedule()
        row = self.row()

        self.decide(
            {
                'row': str(row.pk),
                f'category-{row.pk}': str(self.category.pk),
                f'planned-{row.pk}': str(planned.pk),
            },
        )

        row.refresh_from_db()
        planned.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(self.account.balance, Decimal('400.00'))
        self.assertEqual(row.decision, BankStatementRow.Decision.NEW)
        self.assertEqual(planned.status, PlannedOperationStatus.FULFILLED)
        self.assertEqual(planned.transaction_id, row.transaction_id)

    def test_posting_without_the_link_leaves_the_date_waiting(self) -> None:
        planned = self.schedule()
        row = self.row()

        self.decide(
            {
                'row': str(row.pk),
                f'category-{row.pk}': str(self.category.pk),
            },
        )

        row.refresh_from_db()
        planned.refresh_from_db()
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(planned.status, PlannedOperationStatus.EXPECTED)
        self.assertIsNone(planned.transaction_id)

    def test_a_broken_link_choice_keeps_the_row_unresolved(self) -> None:
        planned = self.schedule()
        row = self.row()

        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {
                'row': str(row.pk),
                f'category-{row.pk}': str(self.category.pk),
                f'planned-{row.pk}': '²',
            },
            follow=True,
        )

        row.refresh_from_db()
        planned.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Строка осталась неразмеченной')
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertFalse(Transaction.objects.exists())
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(planned.status, PlannedOperationStatus.EXPECTED)

    def test_an_empty_link_choice_keeps_the_row_unresolved(self) -> None:
        planned = self.schedule()
        row = self.row()

        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            {
                'row': str(row.pk),
                f'category-{row.pk}': str(self.category.pk),
                f'planned-{row.pk}': '',
            },
            follow=True,
        )

        row.refresh_from_db()
        planned.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Строка осталась неразмеченной')
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertFalse(Transaction.objects.exists())
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(planned.status, PlannedOperationStatus.EXPECTED)

    def test_a_row_of_another_sum_cannot_close_the_date(self) -> None:
        planned = self.schedule()
        row = self.row(amount='1.00')

        self.decide(
            {
                'row': str(row.pk),
                f'category-{row.pk}': str(self.category.pk),
                f'planned-{row.pk}': str(planned.pk),
            },
        )

        row.refresh_from_db()
        planned.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertFalse(Transaction.objects.exists())
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(planned.status, PlannedOperationStatus.EXPECTED)

    def test_a_row_of_a_later_day_cannot_close_the_date(self) -> None:
        planned = self.schedule()
        row = self.row(day=self.today + timedelta(days=8))

        self.decide(
            {
                'row': str(row.pk),
                f'category-{row.pk}': str(self.category.pk),
                f'planned-{row.pk}': str(planned.pk),
            },
        )

        row.refresh_from_db()
        planned.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertFalse(Transaction.objects.exists())
        self.assertEqual(planned.status, PlannedOperationStatus.EXPECTED)

    def test_a_close_sum_with_the_remembered_category_is_offered(self) -> None:
        planned = self.schedule()
        row = self.row(amount='540.00')
        MerchantCategory.objects.create(
            user=self.user,
            merchant_key=row.merchant_key,
            transaction_type=TransactionType.EXPENSE,
            category=self.category,
        )

        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'name="planned-{row.pk}"')
        self.assertContains(response, f'value="{planned.pk}"')

    def test_one_date_closes_one_of_two_rows(self) -> None:
        planned = self.schedule()
        first = self.row(position=0)
        second = self.row(position=1)

        payload = QueryDict('', mutable=True)
        payload.setlist('row', [str(first.pk), str(second.pk)])
        payload[f'category-{first.pk}'] = str(self.category.pk)
        payload[f'category-{second.pk}'] = str(self.category.pk)
        payload[f'planned-{first.pk}'] = str(planned.pk)
        payload[f'planned-{second.pk}'] = str(planned.pk)
        self.client.post(
            reverse(
                'finance_account:bank_statement_markup_decide',
                args=[self.upload.pk],
            ),
            payload,
        )

        first.refresh_from_db()
        second.refresh_from_db()
        planned.refresh_from_db()
        self.account.refresh_from_db()
        decisions = sorted([first.decision, second.decision])
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(self.account.balance, Decimal('400.00'))
        self.assertEqual(planned.status, PlannedOperationStatus.FULFILLED)
        self.assertEqual(
            decisions,
            sorted(
                [
                    BankStatementRow.Decision.NEW,
                    BankStatementRow.Decision.AWAITING_MARKUP,
                ],
            ),
        )

    def test_a_date_closed_meanwhile_posts_nothing(self) -> None:
        planned = self.schedule()
        row = self.row()
        ApplicationContainer().recurring.planned_operation_action_service().skip(
            self.user,
            planned.pk,
        )

        self.decide(
            {
                'row': str(row.pk),
                f'category-{row.pk}': str(self.category.pk),
                f'planned-{row.pk}': str(planned.pk),
            },
        )

        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertFalse(Transaction.objects.exists())
        self.assertEqual(self.account.balance, Decimal('1000.00'))

    def test_a_foreign_planned_date_posts_nothing(self) -> None:
        row = self.row()
        stranger = cast('User', UserFactory())
        stranger_account = Account.objects.create(
            user=stranger,
            name_account='Чужой банк',
            balance=Decimal('0.00'),
            currency='RUB',
        )
        stranger_category = Category.objects.create(
            user=stranger,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        operation = self.schedules.create(
            stranger,
            {
                'name': 'Чужой интернет',
                'type': TransactionType.EXPENSE,
                'amount': Decimal('600.00'),
                'account': stranger_account,
                'category': stranger_category,
                'comment': '',
                'start_date': self.today,
                'interval': 1,
                'frequency_unit': 'months',
                'roll_rule': 'none',
                'stop_rule': 'never',
                'stop_date': None,
                'repeat_count': None,
            },
        )
        self.schedules.ensure_planned(operation, self.today)
        foreign = PlannedOperation.objects.filter(recurring=operation)[0]

        self.decide(
            {
                'row': str(row.pk),
                f'category-{row.pk}': str(self.category.pk),
                f'planned-{row.pk}': str(foreign.pk),
            },
        )

        row.refresh_from_db()
        foreign.refresh_from_db()
        self.assertEqual(
            row.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertFalse(Transaction.objects.exists())
        self.assertEqual(foreign.status, PlannedOperationStatus.EXPECTED)


class ReconciliationPlannedMatchTests(StatementPlannedMatchFixture):
    """The reconciliation closes a date with the movement the import made."""

    def setUp(self) -> None:
        super().setUp()
        self.planned = self.schedule()
        self.imported = self.movement()
        self.statement_row = self.row(
            decision=BankStatementRow.Decision.NEW,
            movement=self.imported,
        )

    def url(self) -> str:
        return reverse(
            'finance_account:bank_statement_reconciliation',
            args=[self.upload.pk],
        )

    def decide_url(self, action: str, planned_id: int) -> str:
        return reverse(
            f'finance_account:bank_statement_reconciliation_planned_{action}',
            args=[self.upload.pk, self.statement_row.pk, planned_id],
        )

    def test_the_page_offers_the_pairing_with_both_actions(self) -> None:
        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Интернет')
        self.assertContains(response, 'Связать с операцией')
        self.assertContains(response, 'Не оно')
        self.assertContains(
            response,
            self.decide_url('link', self.planned.pk),
        )

    def test_the_page_links_nothing_by_itself(self) -> None:
        self.client.get(self.url())

        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)
        self.assertIsNone(self.planned.transaction_id)

    def test_linking_closes_the_date_without_a_second_movement(self) -> None:
        self.client.post(self.decide_url('link', self.planned.pk))

        self.planned.refresh_from_db()
        self.account.refresh_from_db()
        self.statement_row.refresh_from_db()
        self.assertEqual(Transaction.objects.count(), 1)
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(self.planned.status, PlannedOperationStatus.FULFILLED)
        self.assertEqual(self.planned.transaction_id, self.imported.pk)
        self.assertEqual(
            self.statement_row.decision,
            BankStatementRow.Decision.NEW,
        )

    def test_the_refusal_hides_the_pairing_for_good(self) -> None:
        self.client.post(self.decide_url('dismiss', self.planned.pk))

        self.assertTrue(DismissedPlannedMatch.objects.exists())
        self.planned.refresh_from_db()
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)
        response = self.client.get(self.url())
        self.assertNotContains(
            response,
            self.decide_url('link', self.planned.pk),
        )

    def test_a_mixed_statement_offers_its_imported_pairing(self) -> None:
        """The block belongs to the upload, not to the filtered page."""
        self.row(
            position=5,
            decision=BankStatementRow.Decision.PENDING,
        )

        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['outcome'],
            BankStatementRow.Decision.PENDING,
        )
        self.assertContains(response, 'Предложенные совпадения')
        self.assertContains(
            response,
            self.decide_url('link', self.planned.pk),
        )

    def test_a_moved_import_is_refused_by_the_open_page(self) -> None:
        Transaction.objects.filter(pk=self.imported.pk).update(
            date=self.imported.date + timedelta(days=8),
        )

        response = self.client.post(
            self.decide_url('link', self.planned.pk),
            follow=True,
        )

        self.planned.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)
        self.assertIsNone(self.planned.transaction_id)

    def test_an_expired_upload_takes_no_decision(self) -> None:
        BankStatementUpload.objects.filter(pk=self.upload.pk).update(
            expires_at=timezone.now() - timedelta(days=1),
        )

        response = self.client.post(
            self.decide_url('link', self.planned.pk),
        )

        self.planned.refresh_from_db()
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)
        self.assertIsNone(self.planned.transaction_id)

    def test_a_foreign_planned_date_links_nothing(self) -> None:
        stranger = cast('User', UserFactory())
        stranger_account = Account.objects.create(
            user=stranger,
            name_account='Чужой банк',
            balance=Decimal('0.00'),
            currency='RUB',
        )
        stranger_category = Category.objects.create(
            user=stranger,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        operation = self.schedules.create(
            stranger,
            {
                'name': 'Чужой интернет',
                'type': TransactionType.EXPENSE,
                'amount': Decimal('600.00'),
                'account': stranger_account,
                'category': stranger_category,
                'comment': '',
                'start_date': self.today,
                'interval': 1,
                'frequency_unit': 'months',
                'roll_rule': 'none',
                'stop_rule': 'never',
                'stop_date': None,
                'repeat_count': None,
            },
        )
        self.schedules.ensure_planned(operation, self.today)
        foreign = PlannedOperation.objects.filter(recurring=operation)[0]

        response = self.client.post(
            self.decide_url('link', foreign.pk),
            follow=True,
        )

        foreign.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(foreign.status, PlannedOperationStatus.EXPECTED)
        self.assertIsNone(foreign.transaction_id)


class OneDateTwoRowsTests(StatementPlannedMatchFixture):
    """Two rows cannot close the same planned date."""

    def setUp(self) -> None:
        super().setUp()
        self.planned = self.schedule()
        self.first = self.row(position=0)
        self.second = self.row(position=1)
        self.markup = ApplicationContainer().users.statement_markup_service()

    def test_the_bulk_posting_rolls_the_whole_batch_back(self) -> None:
        with self.assertRaises(StatementMarkupConflictError):
            self.markup.post_many(
                [self.first.pk, self.second.pk],
                self.user.pk,
                self.category.pk,
                {
                    self.first.pk: self.planned.pk,
                    self.second.pk: self.planned.pk,
                },
            )

        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.planned.refresh_from_db()
        self.account.refresh_from_db()
        self.assertFalse(Transaction.objects.exists())
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        self.assertEqual(self.planned.status, PlannedOperationStatus.EXPECTED)
        self.assertEqual(
            self.first.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )
        self.assertEqual(
            self.second.decision,
            BankStatementRow.Decision.AWAITING_MARKUP,
        )

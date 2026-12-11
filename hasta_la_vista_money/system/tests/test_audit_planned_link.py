"""The audit entry of a manual link carries what the user actually reads."""

from datetime import UTC, date, datetime
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone

from hasta_la_vista_money.finance_account.factories import AccountFactory
from hasta_la_vista_money.recurring.models import (
    PlannedOperation,
    RecurringOperation,
)
from hasta_la_vista_money.system.audit_registry import PLANNED_LINK_LABEL
from hasta_la_vista_money.system.models import AuditLog
from hasta_la_vista_money.system.services.audit_planned_link import (
    record_planned_link_summary,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)
from hasta_la_vista_money.users.factories import UserFactory


class PlannedLinkSummaryTests(TestCase):
    """Linking writes the currency of the date and the local day."""

    def setUp(self) -> None:
        self.user = UserFactory.create()
        self.account = AccountFactory.create(user=self.user)
        self.category = Category.objects.create(
            user=self.user,
            name='Связь',
            type=TransactionType.EXPENSE,
        )
        self.operation = RecurringOperation.objects.create(
            user=self.user,
            name='Интернет',
            type=TransactionType.EXPENSE,
            amount=Decimal('600.00'),
            account=self.account,
            category=self.category,
            start_date=date(2026, 4, 1),
        )

    def plan(self, currency: str) -> PlannedOperation:
        return PlannedOperation.objects.create(
            recurring=self.operation,
            anchor_date=date(2026, 4, 1),
            due_date=date(2026, 4, 1),
            amount=Decimal('600.00'),
            account=self.account,
            category=self.category,
            currency=currency,
        )

    def record(
        self,
        planned: PlannedOperation,
        movement: Transaction | None = None,
    ) -> AuditLog:
        record_planned_link_summary(
            planned=planned,
            movement=movement,
            linked=True,
        )
        return AuditLog.objects.get(
            model_name=PLANNED_LINK_LABEL,
            object_pk=str(planned.pk),
        )

    def test_the_currency_of_the_date_is_recorded(self) -> None:
        planned = self.plan(currency='USD')

        entry = self.record(planned)

        self.assertEqual(entry.diff['currency'], 'USD')

    @override_settings(TIME_ZONE='Europe/Moscow')
    def test_the_movement_date_is_the_day_the_user_reads(self) -> None:
        with timezone.override('Europe/Moscow'):
            planned = self.plan(currency='RUB')
            moment = datetime(2026, 3, 31, 21, 30, tzinfo=UTC)
            self.assertNotEqual(moment.date(), timezone.localdate(moment))
            movement = Transaction.objects.create(
                user=self.user,
                account=self.account,
                category=self.category,
                type=TransactionType.EXPENSE,
                amount=Decimal('600.00'),
                date=moment,
                description='Интернет',
            )

            entry = self.record(planned, movement)

            self.assertEqual(entry.diff['movement_date'], '2026-04-01')

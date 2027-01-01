from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import ClassVar, Final
from unittest.mock import patch

from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.finance_account.models import (
    Account,
    TransferMoneyLog,
)
from hasta_la_vista_money.transactions.models import Category, Transaction
from hasta_la_vista_money.users.models import (
    BankStatementCandidate,
    BankStatementDecisionAudit,
    BankStatementRow,
    BankStatementUpload,
    User,
)
from hasta_la_vista_money.users.services.bank_statement_reconciliation import (
    BankStatementReconciliationService,
    StaleStatementCandidateError,
)

DAY = date(2026, 11, 11)
EXCLUSION_CODE = BankStatementRow.ExclusionCode.CONSCIOUS_ACCOUNTING_OMISSION
NO_MATCHING_MOVEMENTS: Final = (
    'За расширенный период операций этого направления с той же суммой нет.'
)


class StatementCandidateFixture(TestCase):
    fixtures: list[str] = ['users.yaml']

    user: ClassVar[User]
    account: ClassVar[Account]
    category: ClassVar[Category]
    upload: ClassVar[BankStatementUpload]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = User.objects.get(pk=1)
        cls.account = Account.objects.create(
            user=cls.user,
            name_account='РосДорБанк *** 0281',
            balance=Decimal('1000.00'),
            currency='RUB',
        )
        cls.category = Category.objects.create(
            user=cls.user,
            name='Кешбэк',
            type='income',
        )
        cls.upload = BankStatementUpload.objects.create(
            user=cls.user,
            account=cls.account,
            pdf_file='bank_statements/rosdorbank.pdf',
            status=BankStatementUpload.Status.AWAITING_CONFIRMATION,
            total_transactions=1,
        )

    def setUp(self) -> None:
        self.client = Client()
        self.client.force_login(self.user)
        self.service = (
            ApplicationContainer().users.bank_statement_reconciliation_service()
        )

    def _row(
        self,
        *,
        amount: str = '6110.00',
        transaction_type: str = 'income',
        position: int = 0,
        match_calendar_date: bool = False,
        day: date = DAY,
    ) -> BankStatementRow:
        return BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type=transaction_type,
            transaction_date=self._midnight(day),
            amount=Decimal(amount),
            description='Кешбэк по карте',
            suggested_category='Кешбэк',
            source_row_position=position,
            match_calendar_date=match_calendar_date,
        )

    @staticmethod
    def _midnight(day: date = DAY) -> datetime:
        return datetime.combine(
            day,
            time.min,
            tzinfo=timezone.get_current_timezone(),
        )

    def _movement(
        self,
        *,
        moment: datetime | None = None,
        amount: str = '6110.00',
        transaction_type: str = 'income',
        account: Account | None = None,
    ) -> Transaction:
        return Transaction.objects.create(
            user=self.user,
            account=account or self.account,
            category=self.category,
            type=transaction_type,
            amount=Decimal(amount),
            date=moment or self._midnight(),
            description='Кешбэк по карте',
        )

    def _reconciliation_url(self, **params: str) -> str:
        url = reverse(
            'finance_account:bank_statement_reconciliation',
            args=[self.upload.pk],
        )
        return f'{url}?{params["query"]}' if 'query' in params else url

    def _transfer(
        self,
        *,
        amount: str = '6110.00',
        moment: datetime | None = None,
        from_account: Account | None = None,
        to_account: Account | None = None,
    ) -> TransferMoneyLog:
        return TransferMoneyLog.objects.create(
            user=self.user,
            from_account=from_account or self.other_account(),
            to_account=to_account or self.account,
            amount=Decimal(amount),
            exchange_date=moment or self._midnight(),
        )

    def other_account(self) -> Account:
        account = Account.objects.filter(
            user=self.user,
            name_account='Другой счёт',
        ).first()
        if account is not None:
            return account
        return Account.objects.create(
            user=self.user,
            name_account='Другой счёт',
            balance=Decimal('0.00'),
            currency='RUB',
        )

    def _manual_link_url(self, row: BankStatementRow) -> str:
        return reverse(
            'finance_account:bank_statement_reconciliation_manual_link',
            args=[self.upload.pk, row.pk],
        )


class StatementCandidateSearchTest(StatementCandidateFixture):
    def test_movement_recorded_after_import_is_offered_on_open(self) -> None:
        row = self._row()
        movement = self._movement()

        response = self.client.get(self._reconciliation_url())

        self.assertEqual(response.status_code, 200)
        candidate = BankStatementCandidate.objects.get(row=row)
        self.assertEqual(candidate.transaction, movement)
        self.assertContains(response, f'value="{candidate.pk}"')

    def test_row_without_bank_time_matches_movement_with_a_time(self) -> None:
        row = self._row()
        movement = self._movement(
            moment=self._midnight() + timedelta(hours=12, minutes=34),
        )

        candidates = self.service.current_candidates(row)

        self.assertEqual(list(candidates), [movement])

    def test_row_without_bank_time_is_offered_on_open(self) -> None:
        row = self._row()
        movement = self._movement(
            moment=self._midnight() + timedelta(hours=12, minutes=34),
        )

        response = self.client.get(self._reconciliation_url())

        candidate = BankStatementCandidate.objects.get(row=row)
        self.assertEqual(candidate.transaction, movement)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'value="{candidate.pk}"')
        self.assertNotContains(
            response,
            'Подходящих учтённых операций нет.',
        )

    def test_movement_of_another_day_is_not_a_candidate(self) -> None:
        row = self._row()
        self._movement(moment=self._midnight() + timedelta(days=1))

        response = self.client.get(self._reconciliation_url())

        self.assertFalse(
            BankStatementCandidate.objects.filter(row=row).exists(),
        )
        self.assertContains(response, 'Подходящих учтённых операций нет.')

    def test_movement_linked_to_another_row_is_explained(self) -> None:
        row = self._row()
        movement = self._movement()
        BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type='income',
            transaction_date=movement.date,
            amount=movement.amount,
            description='Та же операция в другой выписке',
            source_row_position=1,
            transaction=movement,
            decision=BankStatementRow.Decision.LINKED,
        )

        response = self.client.get(self._reconciliation_url())

        self.assertFalse(
            BankStatementCandidate.objects.filter(row=row).exists(),
        )
        self.assertContains(
            response,
            'Уже связана с другой строкой выписки',
        )
        self.assertContains(response, 'Кешбэк')

    def test_free_mirroring_transfer_is_offered(self) -> None:
        row = self._row()
        transfer = self._transfer()

        response = self.client.get(self._reconciliation_url())

        candidate = BankStatementCandidate.objects.get(row=row)
        self.assertEqual(candidate.transfer, transfer)
        self.assertContains(response, f'value="{candidate.pk}"')

    def test_transfer_linked_to_another_row_is_explained(self) -> None:
        row = self._row()
        transfer = self._transfer()
        BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type='income',
            transaction_date=transfer.exchange_date,
            amount=transfer.amount,
            description='Тот же перевод в другой выписке',
            source_row_position=1,
            transfer=transfer,
            decision=BankStatementRow.Decision.LINKED,
        )

        response = self.client.get(self._reconciliation_url())

        self.assertFalse(
            BankStatementCandidate.objects.filter(row=row).exists(),
        )
        self.assertContains(
            response,
            'Уже связана с другой строкой выписки',
        )
        self.assertContains(response, 'Перевод')

    def test_reopened_page_keeps_one_candidate_per_movement(self) -> None:
        row = self._row()
        self._movement()

        first = self.client.get(self._reconciliation_url())
        candidate = BankStatementCandidate.objects.get(row=row)
        second = self.client.get(self._reconciliation_url())

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(
            BankStatementCandidate.objects.filter(row=row).count(),
            1,
        )
        self.assertEqual(
            BankStatementCandidate.objects.get(row=row).pk,
            candidate.pk,
        )

    def test_concurrent_refresh_ignores_the_candidate_the_other_wrote(
        self,
    ) -> None:
        row = self._row()
        movement = self._movement()
        page = list(
            self.service.reconciliation_rows(
                self.upload,
                BankStatementRow.Decision.PENDING,
            ),
        )
        stored_candidates = (
            BankStatementReconciliationService._stored_candidates
        )
        raced: list[BankStatementCandidate] = []

        def with_racing_insert(
            rows: list[BankStatementRow],
        ) -> dict[int, list[BankStatementCandidate]]:
            found = stored_candidates(rows)
            if not raced:
                raced.append(
                    BankStatementCandidate.objects.create(
                        row=row,
                        transaction=movement,
                        description='Кешбэк',
                        rank=0,
                    ),
                )
            return found

        with patch.object(
            self.service,
            '_stored_candidates',
            side_effect=with_racing_insert,
        ):
            snapshot = self.service.refresh_candidates(page)

        self.assertEqual(
            BankStatementCandidate.objects.filter(row=row).count(),
            1,
        )
        self.assertEqual(
            [item.transaction_id for item in snapshot[row.pk].candidates],
            [movement.pk],
        )

    def test_page_queries_do_not_grow_with_rows(self) -> None:
        for position in range(8):
            self._row(position=position, amount=f'{100 + position}.00')
            self._movement(
                moment=self._midnight() + timedelta(minutes=position),
                amount=f'{100 + position}.00',
            )

        self.client.get(self._reconciliation_url())
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(self._reconciliation_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['rows']), 8)
        self.assertLessEqual(len(queries), 21)

    def test_already_recorded_is_disabled_without_candidates(self) -> None:
        row = self._row()

        response = self.client.get(self._reconciliation_url())

        content = response.content.decode()
        self.assertContains(response, f'id="already-recorded-{row.pk}"')
        self.assertRegex(
            content,
            rf'id="already-recorded-{row.pk}"[^>]*disabled',
        )
        self.assertNotContains(response, f'id="linked-{row.pk}"')
        self.assertContains(response, 'Найти операцию вручную')
        self.assertContains(response, 'Исключить с причиной…')
        self.assertContains(response, EXCLUSION_CODE)


class StatementManualLinkTest(StatementCandidateFixture):
    def test_search_lists_account_movements_within_a_week(self) -> None:
        row = self._row()
        inside = self._movement(
            moment=self._midnight() - timedelta(days=3),
        )
        self._movement(moment=self._midnight() + timedelta(days=8))
        self._movement(
            moment=self._midnight(),
            account=Account.objects.create(
                user=self.user,
                name_account='Другой счёт',
                balance=Decimal('0.00'),
                currency='RUB',
            ),
        )

        response = self.client.get(self._manual_link_url(row))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'value="{inside.pk}"')
        self.assertEqual(
            response.context['movements'].count(),
            1,
        )

    def test_movement_of_another_amount_is_not_offered(self) -> None:
        row = self._row()
        self._movement(moment=self._midnight(), amount='6000.00')

        response = self.client.get(self._manual_link_url(row))

        self.assertEqual(response.context['movements'].count(), 0)
        self.assertContains(response, NO_MATCHING_MOVEMENTS)

    def test_owner_links_a_movement_the_search_found(self) -> None:
        row = self._row()
        movement = self._movement(
            moment=self._midnight() + timedelta(days=2),
        )

        response = self.client.post(
            self._manual_link_url(row),
            {'transaction': movement.pk},
        )

        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.account.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.LINKED)
        self.assertEqual(row.transaction, movement)
        self.assertEqual(self.account.balance, Decimal('1000.00'))
        audit = BankStatementDecisionAudit.objects.get(row=row)
        self.assertEqual(audit.decision, BankStatementRow.Decision.LINKED)
        self.assertEqual(audit.transaction, movement)

    def test_service_rejects_a_movement_outside_the_window(self) -> None:
        row = self._row()
        movement = self._movement(
            moment=self._midnight() + timedelta(days=8),
        )

        with self.assertRaises(StaleStatementCandidateError):
            self.service.link_recorded_movement(
                row.pk,
                movement.pk,
                self.user.pk,
            )

        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.PENDING)

    def test_service_rejects_a_movement_of_another_amount(self) -> None:
        row = self._row()
        movement = self._movement(moment=self._midnight(), amount='6000.00')

        with self.assertRaises(StaleStatementCandidateError):
            self.service.link_recorded_movement(
                row.pk,
                movement.pk,
                self.user.pk,
            )

        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.PENDING)
        self.assertIsNone(row.transaction)

    def test_rejected_link_keeps_the_row_unresolved(self) -> None:
        row = self._row()
        movement = self._movement(
            moment=self._midnight() + timedelta(days=8),
        )

        response = self.client.post(
            self._manual_link_url(row),
            {'transaction': movement.pk},
        )

        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.PENDING)
        self.assertIsNone(row.transaction)

    def test_movement_of_another_direction_is_not_offered(self) -> None:
        row = self._row()
        self._movement(moment=self._midnight(), transaction_type='expense')

        response = self.client.get(self._manual_link_url(row))

        self.assertEqual(response.context['movements'].count(), 0)
        self.assertContains(
            response,
            NO_MATCHING_MOVEMENTS,
        )

    def test_movement_of_another_row_is_not_offered(self) -> None:
        row = self._row()
        movement = self._movement(moment=self._midnight())
        BankStatementRow.objects.create(
            upload=self.upload,
            transaction_type='income',
            transaction_date=movement.date,
            amount=movement.amount,
            description='Уже связана',
            source_row_position=1,
            transaction=movement,
            decision=BankStatementRow.Decision.LINKED,
        )

        response = self.client.get(self._manual_link_url(row))

        self.assertEqual(response.context['movements'].count(), 0)


class StatementExclusionTest(StatementCandidateFixture):
    def _decide_url(self, row: BankStatementRow) -> str:
        return reverse(
            'finance_account:bank_statement_reconciliation_decide',
            args=[self.upload.pk, row.pk],
        )

    def test_owner_excludes_a_row_with_a_reason(self) -> None:
        row = self._row()

        response = self.client.post(
            self._decide_url(row),
            {'decision': 'skipped', 'exclusion': EXCLUSION_CODE},
        )

        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.SKIPPED)
        self.assertEqual(row.exclusion_code, EXCLUSION_CODE)
        audit = BankStatementDecisionAudit.objects.get(row=row)
        self.assertEqual(audit.decision, BankStatementRow.Decision.SKIPPED)
        self.assertEqual(audit.exclusion_code, EXCLUSION_CODE)

    def test_exclusion_without_a_reason_is_rejected(self) -> None:
        row = self._row()

        response = self.client.post(
            self._decide_url(row),
            {'decision': 'skipped'},
        )

        self.assertEqual(response.status_code, 400)
        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.PENDING)

    def test_undoing_an_exclusion_returns_the_row_to_reconciliation(
        self,
    ) -> None:
        row = self._row()
        self.client.post(
            self._decide_url(row),
            {'decision': 'skipped', 'exclusion': EXCLUSION_CODE},
        )

        response = self.client.post(
            reverse(
                'finance_account:bank_statement_markup_undo_exclusion',
                args=[self.upload.pk, row.pk],
            ),
        )

        self.assertEqual(response.status_code, 302)
        row.refresh_from_db()
        self.assertEqual(row.decision, BankStatementRow.Decision.PENDING)
        self.assertEqual(row.exclusion_code, '')

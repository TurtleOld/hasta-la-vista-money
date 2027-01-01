import re
from datetime import timedelta
from decimal import Decimal
from typing import ClassVar, cast
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.deposits.commands import (
    CreateDepositCommand,
    ForecastTerms,
    RenewDepositCommand,
)
from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositPrincipalEvent,
    DepositTerm,
)
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.users.factories import UserFactory
from hasta_la_vista_money.users.models import User


def _sberbank() -> Bank:
    bank, _ = Bank.objects.get_or_create(
        code='SBERBANK',
        defaults={'name': 'Сбербанк', 'is_system': True},
    )
    return bank


def _tag_for(content: str, attribute: str) -> str | None:
    match = re.search(
        rf'<[a-z]+[^>]*{re.escape(attribute)}[^>]*>',
        content,
    )
    if match is None:
        return None
    return match.group(0)


class DepositCreateFormLayoutTests(TestCase):
    user: ClassVar[User]
    bank: ClassVar[Bank]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        cls.bank = _sberbank()

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.url = reverse('deposits:create')

    def _base_data(self) -> dict[str, str]:
        opened_on = timezone.localdate()
        return {
            'opening_method': 'opening_position',
            'tracking_started_on': opened_on.isoformat(),
            'rate_kind': 'fixed',
            'name': 'Вклад с новым экраном',
            'bank': str(self.bank.pk),
            'currency': 'RUB',
            'balance': '50000.00',
            'opened_on': opened_on.isoformat(),
            'matures_on': (opened_on + timedelta(days=184)).isoformat(),
            'annual_rate': '12.00',
        }

    def test_base_fields_precede_collapsed_contract_terms(self) -> None:
        response = self.client.get(self.url)

        content = response.content.decode()
        terms = content.index('Дополнительные условия договора')
        self.assertLess(content.index('name="name"'), terms)
        self.assertLess(content.index('name="annual_rate"'), terms)
        self.assertLess(content.index('name="matures_on"'), terms)
        self.assertLess(terms, content.index('name="top_up_allowed"'))
        details = _tag_for(content, 'data-deposit-advanced')
        if details is None:
            self.fail('Advanced contract terms block is missing.')
        self.assertNotIn('open', details)

    def test_opening_method_explains_both_workflows(self) -> None:
        """Each mode states whether it moves money off an account.

        The trap this documents: a deposit already opened at the bank made
        users pick the opening-position mode without realising it records
        the balance without debiting any account in the app.
        """
        response = self.client.get(self.url)

        self.assertContains(response, 'Открываю новый вклад')
        self.assertContains(response, 'Добавляю уже открытый вклад')
        self.assertContains(response, 'Спишет сумму с выбранного счёта')
        self.assertContains(
            response,
            'Деньги ни с какого счёта не спишутся',
        )
        content = response.content.decode()
        funding = _tag_for(content, 'data-deposit-opening-group="funding"')
        existing = _tag_for(
            content,
            'data-deposit-opening-group="opening_position"',
        )
        if funding is None or existing is None:
            self.fail('Opening method groups are missing.')
        self.assertNotIn('is-hidden-icon', funding)
        self.assertIn('is-hidden-icon', existing)

    def test_collapsed_contract_terms_carry_their_own_default_choice(
        self,
    ) -> None:
        """The rare-terms block never holds a required choice with no default.

        ``rate_kind`` is hidden inside the collapsed block, so the form has
        to preselect the fixed-rate contract — otherwise the first submit is
        rejected by a field the user never saw.
        """
        response = self.client.get(self.url)

        content = response.content.decode()
        self.assertIsNotNone(
            re.search(
                r'<input[^>]*name="rate_kind"[^>]*value="fixed"[^>]*checked',
                content,
            ),
        )

    def test_existing_deposit_method_shows_tracking_date_not_source(
        self,
    ) -> None:
        data = self._base_data()
        data.pop('tracking_started_on')

        response = self.client.post(self.url, data)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        funding = _tag_for(content, 'data-deposit-opening-group="funding"')
        existing = _tag_for(
            content,
            'data-deposit-opening-group="opening_position"',
        )
        if funding is None or existing is None:
            self.fail('Opening method groups are missing.')
        self.assertIn('is-hidden-icon', funding)
        self.assertNotIn('is-hidden-icon', existing)
        self.assertContains(
            response,
            'Укажите дату начала учёта вклада.',
        )

    def test_contract_term_error_opens_advanced_block(self) -> None:
        data = self._base_data()
        data['payout_schedule_kind'] = 'custom'

        response = self.client.post(self.url, data)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        details = _tag_for(content, 'data-deposit-advanced')
        if details is None:
            self.fail('Advanced contract terms block is missing.')
        self.assertIn('open', details)
        self.assertContains(
            response,
            'Для индивидуального расписания укажите хотя бы одну',
        )

    def test_opening_position_without_source_account_creates_deposit(
        self,
    ) -> None:
        response = self.client.post(self.url, self._base_data())

        deposit = Deposit.objects.get(account__user=self.user)
        self.assertRedirects(response, deposit.get_absolute_url())
        event = DepositPrincipalEvent.objects.get(deposit=deposit)
        self.assertEqual(
            event.type,
            DepositPrincipalEvent.Type.OPENING_POSITION,
        )

    def test_quick_bank_url_is_passed_through_data_attribute(self) -> None:
        response = self.client.get(self.url)

        self.assertContains(
            response,
            f'data-quick-bank-url="{reverse("finance_account:quick_bank")}"',
        )
        self.assertNotContains(response, 'window.HLVM_DEPOSIT_FORM_CONFIG')


class DepositDetailLayoutTests(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.service = ApplicationContainer().deposits.deposit_service()
        self.deposit = self.service.create_term_deposit(
            CreateDepositCommand(
                user=self.user,
                name='Вклад с новым экраном',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=timezone.localdate() - timedelta(days=30),
                matures_on=timezone.localdate() + timedelta(days=335),
                annual_rate=Decimal('12.50'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        self.term = self.deposit.current_term

    def _content(self) -> str:
        response = self.client.get(self.deposit.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_active_deposit_prioritises_interest_confirmation(self) -> None:
        content = self._content()

        main = _tag_for(content, 'data-deposit-primary-actions')
        if main is None:
            self.fail('Primary actions block is missing.')
        self.assertIn('Подтвердить выплату', content)
        self.assertIn('data-cif-form', content)
        self.assertIn('id="capitalize"', content)
        self.assertNotIn('Пополнить вклад', content)
        self.assertNotIn('Снять тело вклада', content)

    def test_allowed_operations_are_shown(self) -> None:
        self.term.top_up_allowed = True
        self.term.withdrawal_allowed = True
        self.term.save(update_fields=['top_up_allowed', 'withdrawal_allowed'])

        content = self._content()

        self.assertIn('Пополнить вклад', content)
        self.assertIn('Снять тело вклада', content)

    def test_rare_actions_are_collapsed(self) -> None:
        content = self._content()

        rare = _tag_for(content, 'data-deposit-secondary="rare-actions"')
        if rare is None:
            self.fail('Rare actions block is missing.')
        self.assertNotIn('open', rare)
        self.assertIn('Оценить досрочное закрытие', content)
        self.assertIn('Исправить расписание выплат', content)

    def test_forecast_rows_offer_quick_confirm(self) -> None:
        forecast = self.term.interest_forecasts.get(confirmed=False)

        content = self._content()

        self.assertIn(f'data-forecast-id="{forecast.pk}"', content)
        self.assertIn(f'?forecast={forecast.pk}#capitalize', content)
        self.assertIn('data-deposit-forecast-table', content)

    def test_get_with_forecast_parameter_prefills_capitalize_form(
        self,
    ) -> None:
        forecast = self.term.interest_forecasts.get(confirmed=False)
        url = f'{self.deposit.get_absolute_url()}?forecast={forecast.pk}'

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        form = response.context['capitalize_form']
        self.assertEqual(form.initial['forecast'], forecast)
        self.assertEqual(form.initial['gross'], forecast.amount)
        self.assertContains(
            response,
            f'value="{forecast.pk}" selected',
        )

    def test_invalid_forecast_query_parameter_is_ignored(self) -> None:
        for raw_value in ('²', '99999999999999999999999'):
            with self.subTest(raw_value=raw_value):
                response = self.client.get(
                    f'{self.deposit.get_absolute_url()}?forecast={raw_value}',
                )

                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context['capitalize_prefilled'])

    def test_term_history_does_not_duplicate_forecast_rows(self) -> None:
        content = self._content()

        start = content.index('data-deposit-term-history')
        end = content.index('</section>', start)
        history = content[start:end]
        self.assertNotIn('Ожидаемая выплата', history)

    def test_reconciliation_and_audit_sections_are_collapsed(self) -> None:
        content = self._content()

        reconciliation = _tag_for(
            content,
            'data-deposit-secondary="reconciliation"',
        )
        if reconciliation is None:
            self.fail('Reconciliation section is missing.')
        self.assertNotIn('open', reconciliation)

    def test_matured_deposit_prioritises_close_and_renew(self) -> None:
        self.term.opened_on = timezone.localdate() - timedelta(days=365)
        self.term.matures_on = timezone.localdate()
        self.term.save(update_fields=['opened_on', 'matures_on'])

        content = self._content()

        actions = _tag_for(content, 'data-deposit-primary-actions')
        if actions is None:
            self.fail('Primary actions block is missing.')
        start = content.index('data-deposit-primary-actions')
        actions_html = content[start : content.index('</section>', start)]
        self.assertIn('Закрыть вклад', actions_html)
        self.assertIn('Пролонгировать вклад', actions_html)
        self.assertIn('id="close-deposit"', content)
        self.assertLess(
            content.index('data-deposit-primary-actions'),
            content.index('data-deposit-forecast-table'),
        )

    def test_closed_deposit_hides_active_operation_forms(self) -> None:
        self.term.opened_on = timezone.localdate() - timedelta(days=365)
        self.term.matures_on = timezone.localdate()
        self.term.save(update_fields=['opened_on', 'matures_on'])
        destination = Account.objects.create(
            user=self.user,
            name_account='Счёт возврата',
            currency='RUB',
            balance=Decimal('0.00'),
        )

        response = self.client.post(
            reverse('deposits:close', kwargs={'pk': self.deposit.pk}),
            {
                'destination': 'internal_account',
                'destination_account': str(destination.pk),
                'principal': '100000.00',
                'gross': '12500.00',
                'withholding': '0.00',
                'posting_on': timezone.localdate().isoformat(),
            },
        )
        self.assertRedirects(response, self.deposit.get_absolute_url())

        content = self._content()
        self.assertIn('Закрыт', content)
        self.assertNotIn('data-cif-form', content)
        self.assertNotIn('Пополнить вклад', content)
        self.assertNotIn('Снять тело вклада', content)
        self.assertNotIn('Оценить досрочное закрытие', content)


class DepositListLayoutTests(TestCase):
    user: ClassVar[User]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.url = reverse('deposits:list')

    def test_card_separates_key_facts(self) -> None:
        ApplicationContainer().deposits.deposit_service().create_term_deposit(
            CreateDepositCommand(
                user=self.user,
                name='Вклад в карточке',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('250000.00'),
                opened_on=timezone.localdate() - timedelta(days=10),
                matures_on=timezone.localdate() + timedelta(days=355),
                annual_rate=Decimal('13.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        response = self.client.get(self.url)

        content = response.content.decode()
        start = content.index('data-deposit-card')
        end = content.index('</a>', start)
        card = content[start:end]
        self.assertIn('Вклад в карточке', card)
        self.assertIn('Активен', card)
        self.assertIn('Текущая ставка', card)
        self.assertIn('Дата окончания', card)
        self.assertIn('Ближайшая выплата', card)
        self.assertIn('250 000.00', card)

    def _create_deposits(self, count: int) -> None:
        service = ApplicationContainer().deposits.deposit_service()
        for index in range(count):
            opened_on = timezone.localdate() - timedelta(days=10 + index)
            service.create_term_deposit(
                CreateDepositCommand(
                    user=self.user,
                    name=f'Вклад {index}',
                    bank=_sberbank(),
                    currency='RUB',
                    balance=Decimal('10000.00'),
                    opened_on=opened_on,
                    matures_on=opened_on + timedelta(days=365),
                    annual_rate=Decimal('12.00'),
                    rate_kind=DepositTerm.RateKind.FIXED,
                ),
            )

    def test_list_query_count_does_not_grow_with_deposit_count(self) -> None:
        self._create_deposits(1)
        with CaptureQueriesContext(connection) as single_deposit_queries:
            self.client.get(self.url)

        self._create_deposits(3)
        with CaptureQueriesContext(connection) as four_deposit_queries:
            self.client.get(self.url)

        self.assertEqual(
            len(single_deposit_queries),
            len(four_deposit_queries),
        )
        with self.assertNumQueries(len(single_deposit_queries)):
            self.client.get(self.url)

    def test_empty_state_prompts_to_open_deposit(self) -> None:
        response = self.client.get(self.url)

        content = response.content.decode()
        empty = content.index('Активных вкладов пока нет')
        self.assertIn(
            reverse('deposits:create'),
            content[empty - 1000 : empty + 1000],
        )
        self.assertIn('data-deposit-empty', content)


class DepositDetailFormErrorTests(TestCase):
    user: ClassVar[User]
    deposit: ClassVar[Deposit]
    term: ClassVar[DepositTerm]
    source: ClassVar[Account]
    destination: ClassVar[Account]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        opened_on = timezone.localdate() - timedelta(days=30)
        cls.deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=cls.user,
                name='Вклад с вторичными формами',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=opened_on,
                matures_on=opened_on + timedelta(days=335),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )
        cls.term = cls.deposit.current_term
        cls.term.top_up_allowed = True
        cls.term.withdrawal_allowed = True
        cls.term.save(
            update_fields=['top_up_allowed', 'withdrawal_allowed'],
        )
        cls.source = Account.objects.create(
            user=cls.user,
            name_account='Счёт пополнения',
            currency='RUB',
            balance=Decimal('50000.00'),
        )
        cls.destination = Account.objects.create(
            user=cls.user,
            name_account='Счёт снятия',
            currency='RUB',
            balance=Decimal('0.00'),
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.forecast = self.term.interest_forecasts.get(confirmed=False)

    def test_invalid_forecast_amount_keeps_value_and_opens_row(self) -> None:
        response = self.client.post(
            reverse(
                'deposits:correct-forecast-amount',
                kwargs={
                    'pk': self.deposit.pk,
                    'forecast_id': self.forecast.pk,
                },
            ),
            {'amount': '-5.00'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        adjust = _tag_for(
            content,
            'data-forecast-adjust',
        )
        if adjust is None:
            self.fail('Forecast adjustment block is missing.')
        self.assertIn('open', adjust)
        self.assertIn('value="-5.00"', content)
        self.assertIn('Сумма ожидаемой выплаты', content)

    def test_service_error_on_forecast_amount_opens_row(self) -> None:
        with patch(
            'hasta_la_vista_money.deposits.services.DepositService'
            '.correct_forecast_amount',
            side_effect=ValidationError('Тестовая ошибка суммы.'),
        ):
            response = self.client.post(
                reverse(
                    'deposits:correct-forecast-amount',
                    kwargs={
                        'pk': self.deposit.pk,
                        'forecast_id': self.forecast.pk,
                    },
                ),
                {'amount': '100.00'},
            )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        adjust = _tag_for(content, 'data-forecast-adjust')
        if adjust is None:
            self.fail('Forecast adjustment block is missing.')
        self.assertIn('open', adjust)
        self.assertIn('Тестовая ошибка суммы.', content)
        self.assertIn('value="100.00"', content)

    def test_error_for_confirmed_forecast_stays_visible(self) -> None:
        self.forecast.confirmed = True
        self.forecast.save(update_fields=['confirmed'])

        response = self.client.post(
            reverse(
                'deposits:correct-forecast-amount',
                kwargs={
                    'pk': self.deposit.pk,
                    'forecast_id': self.forecast.pk,
                },
            ),
            {'amount': '100.00'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(
            'Подтверждённую ожидаемую выплату нельзя изменить.',
            content,
        )
        self.assertIn('accounts-form-errors', content)

    def test_invalid_schedule_keeps_input_and_opens_rare_actions(
        self,
    ) -> None:
        response = self.client.post(
            reverse(
                'deposits:correct-schedule',
                kwargs={'pk': self.deposit.pk, 'term_id': self.term.pk},
            ),
            {'payout_schedule_kind': 'unknown'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        rare = _tag_for(content, 'data-deposit-secondary="rare-actions"')
        if rare is None:
            self.fail('Rare actions block is missing.')
        self.assertIn('open', rare)
        self.assertIn('Исправить расписание выплат', content)

    def test_service_error_on_schedule_opens_rare_actions(self) -> None:
        with patch(
            'hasta_la_vista_money.deposits.services.DepositService'
            '.correct_payout_schedule',
            side_effect=ValidationError('Тестовая ошибка расписания.'),
        ):
            response = self.client.post(
                reverse(
                    'deposits:correct-schedule',
                    kwargs={'pk': self.deposit.pk, 'term_id': self.term.pk},
                ),
                {
                    'payout_schedule_kind': 'monthly',
                    'interest_payout_destination': 'internal_account',
                },
            )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        rare = _tag_for(content, 'data-deposit-secondary="rare-actions"')
        if rare is None:
            self.fail('Rare actions block is missing.')
        self.assertIn('open', rare)
        self.assertIn('Тестовая ошибка расписания.', content)

    def test_invalid_top_up_keeps_input_and_opens_section(self) -> None:
        response = self.client.post(
            reverse('deposits:top-up', kwargs={'pk': self.deposit.pk}),
            {},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        top_up = _tag_for(content, 'data-deposit-secondary="top-up"')
        if top_up is None:
            self.fail('Top-up section is missing.')
        self.assertIn('open', top_up)
        self.assertIn('Сумма пополнения', content)

    def test_service_error_on_top_up_keeps_input(self) -> None:
        with patch(
            'hasta_la_vista_money.deposits.services.DepositService'
            '.top_up_deposit_principal',
            side_effect=ValidationError('Тестовая ошибка пополнения.'),
        ):
            response = self.client.post(
                reverse('deposits:top-up', kwargs={'pk': self.deposit.pk}),
                {
                    'source_account': str(self.source.pk),
                    'amount': '250.00',
                    'effective_on': timezone.localdate().isoformat(),
                },
            )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        top_up = _tag_for(content, 'data-deposit-secondary="top-up"')
        if top_up is None:
            self.fail('Top-up section is missing.')
        self.assertIn('open', top_up)
        self.assertIn('Тестовая ошибка пополнения.', content)
        self.assertIn('value="250.00"', content)

    def test_invalid_withdraw_keeps_input_and_opens_section(self) -> None:
        response = self.client.post(
            reverse('deposits:withdraw', kwargs={'pk': self.deposit.pk}),
            {},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        withdraw = _tag_for(content, 'data-deposit-secondary="withdraw"')
        if withdraw is None:
            self.fail('Withdraw section is missing.')
        self.assertIn('open', withdraw)
        self.assertIn('Сумма снятия', content)

    def test_service_error_on_withdraw_keeps_input(self) -> None:
        with patch(
            'hasta_la_vista_money.deposits.services.DepositService'
            '.withdraw_deposit_principal',
            side_effect=ValidationError('Тестовая ошибка снятия.'),
        ):
            response = self.client.post(
                reverse('deposits:withdraw', kwargs={'pk': self.deposit.pk}),
                {
                    'destination_account': str(self.destination.pk),
                    'amount': '100.00',
                    'effective_on': timezone.localdate().isoformat(),
                },
            )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        withdraw = _tag_for(content, 'data-deposit-secondary="withdraw"')
        if withdraw is None:
            self.fail('Withdraw section is missing.')
        self.assertIn('open', withdraw)
        self.assertIn('Тестовая ошибка снятия.', content)
        self.assertIn('value="100.00"', content)


class MaturedDepositPastPayoutTests(TestCase):
    user: ClassVar[User]
    deposit: ClassVar[Deposit]
    term: ClassVar[DepositTerm]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        matures_on = timezone.localdate()
        cls.deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=cls.user,
                name='Вклад с прошлыми выплатами',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=matures_on - timedelta(days=120),
                matures_on=matures_on,
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.MONTHLY
                    ),
                ),
            ),
        )
        cls.term = cls.deposit.current_term

    def setUp(self) -> None:
        self.client.force_login(self.user)
        self.service = ApplicationContainer().deposits.deposit_service()
        self.past_forecast = next(
            line
            for line in self.term.interest_forecasts.filter(confirmed=False)
            if line.period_ends_on != self.term.matures_on
        )

    def test_matured_deposit_offers_separate_past_payout_confirmation(
        self,
    ) -> None:
        response = self.client.get(self.deposit.get_absolute_url())

        content = response.content.decode()
        past = _tag_for(content, 'data-deposit-secondary="past-payouts"')
        if past is None:
            self.fail('Past payouts section is missing.')
        self.assertIn('Подтвердить прошлые выплаты', content)
        self.assertIn(f'?forecast={self.past_forecast.pk}#capitalize', content)

    def test_forecast_parameter_ignores_final_row_on_matured_term(
        self,
    ) -> None:
        final_forecast = self.term.interest_forecasts.get(
            confirmed=False,
            period_ends_on=self.term.matures_on,
        )

        response = self.client.get(
            f'{self.deposit.get_absolute_url()}?forecast={final_forecast.pk}',
        )

        self.assertFalse(response.context['capitalize_prefilled'])
        form = response.context['capitalize_form']
        self.assertEqual(form.initial['gross'], self.past_forecast.amount)

    def test_user_confirms_past_payout_without_closing_deposit(self) -> None:
        response = self.client.post(
            reverse('deposits:capitalize', kwargs={'pk': self.deposit.pk}),
            {
                'forecast': str(self.past_forecast.pk),
                'gross': str(self.past_forecast.amount),
                'withholding': '0.00',
                'posting_on': self.past_forecast.payout_on.isoformat(),
            },
        )

        self.assertRedirects(response, self.deposit.get_absolute_url())
        self.past_forecast.refresh_from_db()
        self.assertTrue(self.past_forecast.confirmed)

    def test_matured_secondary_form_excludes_final_forecast(self) -> None:
        response = self.client.get(self.deposit.get_absolute_url())

        form = response.context['capitalize_form']
        forecast_queryset = form.fields['forecast'].queryset
        final_forecast = self.term.interest_forecasts.get(
            period_ends_on=self.term.matures_on,
        )
        if forecast_queryset is None:
            self.fail('Forecast queryset was not configured.')
        self.assertNotIn(final_forecast, forecast_queryset)
        self.assertIn(self.past_forecast, forecast_queryset)
        content = response.content.decode()
        self.assertEqual(content.count('id="id_forecast"'), 1)
        self.assertEqual(content.count('id="id_gross"'), 1)
        self.assertEqual(
            content.count('id="id_matured_cap_forecast"'),
            1,
        )
        self.assertEqual(
            content.count('id="id_matured_cap_gross"'),
            1,
        )

    def test_schedule_form_errors_open_section_on_matured_deposit(
        self,
    ) -> None:
        response = self.client.post(
            reverse(
                'deposits:correct-schedule',
                kwargs={'pk': self.deposit.pk, 'term_id': self.term.pk},
            ),
            {'payout_schedule_kind': 'unknown'},
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        rare = _tag_for(content, 'data-deposit-secondary="rare-actions"')
        if rare is None:
            self.fail('Rare actions block is missing.')
        self.assertIn('open', rare)
        self.assertNotIn('Оценить досрочное закрытие', content)

    def test_renewal_returns_fresh_current_term(self) -> None:
        opened_on = timezone.localdate() + timedelta(days=1)

        new_term = self.service.renew_matured_deposit(
            RenewDepositCommand(
                user=self.user,
                deposit_id=self.deposit.pk,
                opened_on=opened_on,
                matures_on=opened_on + timedelta(days=180),
                annual_rate=Decimal('10.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
            ),
        )

        self.assertEqual(new_term.deposit.current_term, new_term)

    def test_invalid_past_payout_form_opens_section(self) -> None:
        response = self.client.post(
            reverse('deposits:capitalize', kwargs={'pk': self.deposit.pk}),
            {
                'forecast': str(self.past_forecast.pk),
                'gross': '',
                'posting_on': self.past_forecast.payout_on.isoformat(),
            },
        )

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        past = _tag_for(content, 'data-deposit-secondary="past-payouts"')
        if past is None:
            self.fail('Past payouts section is missing.')
        self.assertIn('open', past)
        self.assertIn(
            f'value="{self.past_forecast.pk}" selected',
            content,
        )


class PlannedDepositDetailTests(TestCase):
    user: ClassVar[User]
    deposit: ClassVar[Deposit]
    term: ClassVar[DepositTerm]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        service = ApplicationContainer().deposits.deposit_service()
        opened_on = timezone.localdate() + timedelta(days=30)
        cls.deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=cls.user,
                name='Запланированный вклад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('100000.00'),
                opened_on=opened_on,
                matures_on=opened_on + timedelta(days=180),
                annual_rate=Decimal('12.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    payout_schedule_kind=(
                        DepositTerm.PayoutScheduleKind.MONTHLY
                    ),
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.PRECEDING
                    ),
                ),
            ),
        )
        cls.term = cls.deposit.current_term
        cls.term.top_up_allowed = True
        cls.term.withdrawal_allowed = True
        cls.term.save(
            update_fields=['top_up_allowed', 'withdrawal_allowed'],
        )

    def setUp(self) -> None:
        self.client.force_login(self.user)

    def test_planned_deposit_restores_operation_forms(self) -> None:
        response = self.client.get(self.deposit.get_absolute_url())

        content = response.content.decode()
        self.assertIn('Запланирован', content)
        self.assertIn('Подтвердить выплату процентов', content)
        self.assertIn('Пополнить вклад', content)
        self.assertIn('Снять тело вклада', content)
        self.assertNotIn('Оценить досрочное закрытие', content)

    def test_planned_deposit_confirms_expected_payout(self) -> None:
        forecast = (
            self.term.interest_forecasts.filter(confirmed=False)
            .order_by('payout_on', 'pk')
            .first()
        )
        if forecast is None:
            self.fail('Expected payout forecast is missing.')

        response = self.client.post(
            reverse('deposits:capitalize', kwargs={'pk': self.deposit.pk}),
            {
                'forecast': str(forecast.pk),
                'gross': str(forecast.amount),
                'withholding': '0.00',
                'posting_on': forecast.payout_on.isoformat(),
            },
        )

        self.assertRedirects(response, self.deposit.get_absolute_url())
        forecast.refresh_from_db()
        self.assertTrue(forecast.confirmed)

import re
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, cast

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from config.containers import ApplicationContainer
from hasta_la_vista_money.deposits.commands import CreateDepositCommand
from hasta_la_vista_money.deposits.models import DepositTerm
from hasta_la_vista_money.finance_account.models import Account, Bank
from hasta_la_vista_money.users.factories import UserFactory

if TYPE_CHECKING:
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
    def setUp(self) -> None:
        self.user = cast('User', UserFactory())
        self.client.force_login(self.user)
        self.url = reverse('deposits:create')
        self.bank = _sberbank()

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
        response = self.client.get(self.url)

        self.assertContains(response, 'Открываю новый вклад')
        self.assertContains(response, 'Добавляю уже открытый вклад')
        self.assertContains(response, 'собственного счёта')
        self.assertContains(response, 'задним числом')
        content = response.content.decode()
        funding = _tag_for(content, 'data-deposit-opening-group="funding"')
        existing = _tag_for(content, 'data-deposit-opening-group="existing"')
        if funding is None or existing is None:
            self.fail('Opening method groups are missing.')
        self.assertNotIn('is-hidden-icon', funding)
        self.assertIn('is-hidden-icon', existing)

    def test_existing_deposit_method_shows_tracking_date_not_source(
        self,
    ) -> None:
        data = self._base_data()
        data.pop('tracking_started_on')

        response = self.client.post(self.url, data)

        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        funding = _tag_for(content, 'data-deposit-opening-group="funding"')
        existing = _tag_for(content, 'data-deposit-opening-group="existing"')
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


class DepositDetailLayoutTests(TestCase):
    def setUp(self) -> None:
        self.user = cast('User', UserFactory())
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
    def setUp(self) -> None:
        self.user = cast('User', UserFactory())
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

    def test_empty_state_prompts_to_open_deposit(self) -> None:
        response = self.client.get(self.url)

        content = response.content.decode()
        empty = content.index('Активных вкладов пока нет')
        self.assertIn(
            reverse('deposits:create'),
            content[empty - 1000 : empty + 1000],
        )
        self.assertIn('data-deposit-empty', content)

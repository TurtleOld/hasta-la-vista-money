from datetime import date, timedelta
from decimal import Decimal
from typing import Any, ClassVar, cast

from django.forms import ChoiceField, DateField, DateInput, ModelChoiceField
from django.test import TestCase
from django.utils import timezone, translation

from config.containers import ApplicationContainer
from hasta_la_vista_money import constants
from hasta_la_vista_money.deposits.commands import (
    CreateDepositCommand,
    ForecastTerms,
)
from hasta_la_vista_money.deposits.forms import (
    AddFloatingRatePeriodForm,
    CapitalizeInterestForm,
    CloseMaturedDepositForm,
    CorrectForecastAmountForm,
    CorrectPayoutScheduleForm,
    CreateDepositForm,
    RenewDepositForm,
    ReverseDepositEventForm,
    TopUpDepositForm,
    WithdrawDepositForm,
)
from hasta_la_vista_money.deposits.models import (
    Deposit,
    DepositInterestForecast,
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


class TopUpDepositFormLabelTests(TestCase):
    def test_labels_are_translated_under_english_locale(self) -> None:
        user = cast('User', UserFactory())
        with translation.override('en'):
            form = TopUpDepositForm(user=user, currency='RUB')
            self.assertEqual(
                str(form.fields['source_account'].label),
                'Source account',
            )
            self.assertEqual(
                str(form.fields['amount'].label),
                'Top-up amount',
            )


class CreateDepositFormTests(TestCase):
    def test_date_fields_use_project_date_widget(self) -> None:
        form = CreateDepositForm()

        for field_name in ('opened_on', 'matures_on'):
            with self.subTest(field_name=field_name):
                field = form.fields[field_name]
                self.assertIsInstance(field, DateField)
                self.assertIsInstance(field.widget, DateInput)
                self.assertEqual(
                    field.widget.format,
                    constants.HTML5_DATE_INPUT_VALUE_FORMAT,
                )
                self.assertEqual(field.widget.attrs['data-flatpickr'], 'true')
                self.assertEqual(field.widget.attrs['lang'], 'ru-RU')
                self.assertEqual(
                    field.widget.attrs['placeholder'],
                    'ДД.ММ.ГГГГ',
                )

    def test_date_input_renders_iso_value_for_browser_calendar(self) -> None:
        form = ReverseDepositEventForm(
            initial={'reversed_on': date(2026, 1, 15)},
        )

        self.assertIn('value="2026-01-15"', str(form['reversed_on']))

    def test_new_deposit_excludes_arrival_and_includes_return_day(self) -> None:
        form = CreateDepositForm()

        self.assertFalse(form.fields['accrual_start_included'].initial)
        self.assertTrue(form.fields['accrual_end_included'].initial)

    def test_opening_method_offers_only_funding_and_opening_position(
        self,
    ) -> None:
        form = CreateDepositForm()
        choices = list(
            cast('Any', form.fields['opening_method']).choices,
        )

        self.assertEqual(
            [value for value, _label in choices],
            [
                DepositPrincipalEvent.Type.FUNDING,
                DepositPrincipalEvent.Type.OPENING_POSITION,
            ],
        )

    def test_funding_workflow_requires_owned_source_account(self) -> None:
        """Source account queryset includes only the user's own
        non-deposit accounts."""
        user = cast('User', UserFactory())
        other_user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
            currency='RUB',
            balance='100000.00',
        )
        foreign_account = Account.objects.create(
            user=other_user,
            name_account='Чужой счёт',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
            currency='RUB',
            balance='100000.00',
        )

        form = CreateDepositForm(
            user=user,
            data={
                'name': 'Новый вклад',
                'bank': _sberbank().pk,
                'currency': 'RUB',
                'balance': '50000.00',
                'opened_on': '2026-08-01',
                'matures_on': '2027-02-01',
                'annual_rate': '15.50',
                'opening_method': 'funding',
                'rate_kind': 'fixed',
                'source_account': source_account.pk,
            },
        )

        self.assertTrue(form.is_valid(), form.errors)
        source_field = cast(
            'ModelChoiceField[Account]',
            form.fields['source_account'],
        )
        source_queryset = source_field.queryset
        if source_queryset is None:
            self.fail('Source account queryset was not configured.')
        self.assertIn(source_account, source_queryset)
        self.assertNotIn(foreign_account, source_queryset)

    def test_opening_position_workflow_requires_tracking_date(self) -> None:
        """Opening-position form is invalid when tracking_started_on
        is missing."""
        user = cast('User', UserFactory())
        form = CreateDepositForm(
            user=user,
            data={
                'name': 'Действующий вклад',
                'bank': _sberbank().pk,
                'currency': 'RUB',
                'balance': '50000.00',
                'opened_on': '2026-06-01',
                'matures_on': '2027-02-01',
                'annual_rate': '15.50',
                'opening_method': 'opening_position',
            },
        )

        self.assertFalse(form.is_valid())
        self.assertIn('tracking_started_on', form.errors)

    def test_rate_kind_defaults_to_fixed_when_the_form_omits_it(self) -> None:
        """An untouched rate kind falls back to the fixed-rate contract.

        ``rate_kind`` lives in the collapsed rare-terms block, so the
        default create form posts without any explicit choice — the same
        way ``day_count_convention`` and the payout schedule already do.
        """
        user = cast('User', UserFactory())
        form = CreateDepositForm(
            user=user,
            data={
                'name': 'Действующий вклад',
                'bank': _sberbank().pk,
                'currency': 'RUB',
                'balance': '50000.00',
                'opened_on': '2026-06-01',
                'matures_on': '2027-02-01',
                'annual_rate': '15.50',
                'opening_method': 'opening_position',
                'tracking_started_on': '2026-06-01',
            },
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.cleaned_data['rate_kind'],
            DepositTerm.RateKind.FIXED,
        )

    def test_opening_position_rejects_a_source_account(self) -> None:
        """Recording an already open deposit never moves money.

        A submitted source account must not be dropped silently: that
        would create a deposit whose amount was never debited from the
        account the user picked to fund it.
        """
        user = cast('User', UserFactory())
        source_account = Account.objects.create(
            user=user,
            name_account='Основной счёт',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
            currency='RUB',
            balance='100000.00',
        )
        form = CreateDepositForm(
            user=user,
            data={
                'name': 'Действующий вклад',
                'bank': _sberbank().pk,
                'currency': 'RUB',
                'balance': '50000.00',
                'opened_on': '2026-06-01',
                'matures_on': '2027-02-01',
                'annual_rate': '15.50',
                'opening_method': 'opening_position',
                'tracking_started_on': '2026-06-01',
                'rate_kind': 'fixed',
                'source_account': source_account.pk,
            },
        )

        self.assertFalse(form.is_valid())
        self.assertIn('opening_method', form.errors)


class CreateDepositFormForecastTermsTests(TestCase):
    def _base_data(self) -> dict[str, object]:
        return {
            'name': 'Вклад с прогнозом',
            'bank': _sberbank().pk,
            'currency': 'RUB',
            'balance': '50000.00',
            'opened_on': '2026-06-01',
            'matures_on': '2027-02-01',
            'annual_rate': '15.50',
            'opening_method': 'opening_position',
            'tracking_started_on': '2026-06-01',
            'rate_kind': 'fixed',
        }

    def test_forecast_fields_default_when_omitted(self) -> None:
        """Omitting the new forecast-terms fields (e.g. programmatic POST)
        falls back to the previous fixed behaviour instead of failing
        validation."""
        form = CreateDepositForm(data=self._base_data())

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.cleaned_data['day_count_convention'],
            DepositTerm.DayCountConvention.ACTUAL_ACTUAL,
        )
        self.assertEqual(
            form.cleaned_data['payout_schedule_kind'],
            DepositTerm.PayoutScheduleKind.MATURITY,
        )
        self.assertEqual(
            form.cleaned_data['business_day_convention'],
            DepositTerm.BusinessDayConvention.NONE,
        )
        self.assertEqual(form.cleaned_data['custom_payout_dates'], [])

    def test_user_can_select_actual_365_and_monthly_schedule(self) -> None:
        data = self._base_data()
        data['day_count_convention'] = 'actual_365'
        data['payout_schedule_kind'] = 'monthly'
        data['business_day_convention'] = 'following'

        form = CreateDepositForm(data=data)

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.cleaned_data['day_count_convention'],
            DepositTerm.DayCountConvention.ACTUAL_365,
        )
        self.assertEqual(
            form.cleaned_data['payout_schedule_kind'],
            DepositTerm.PayoutScheduleKind.MONTHLY,
        )
        self.assertEqual(
            form.cleaned_data['business_day_convention'],
            DepositTerm.BusinessDayConvention.FOLLOWING,
        )

    def test_equal_open_and_maturity_dates_are_field_errors(self) -> None:
        data = self._base_data()
        data['payout_schedule_kind'] = 'monthly'
        data['matures_on'] = data['opened_on']

        form = CreateDepositForm(data=data)

        self.assertFalse(form.is_valid())
        self.assertIn('matures_on', form.errors)

    def test_custom_payout_date_after_maturity_is_field_error(self) -> None:
        data = self._base_data()
        data['payout_schedule_kind'] = 'custom'
        data['custom_payout_dates'] = '01/01/2028'

        form = CreateDepositForm(data=data)

        self.assertFalse(form.is_valid())
        self.assertIn('custom_payout_dates', form.errors)

    def test_duplicate_custom_payout_dates_are_field_error(self) -> None:
        data = self._base_data()
        data['payout_schedule_kind'] = 'custom'
        data['custom_payout_dates'] = '01/07/2026, 01/07/2026'

        form = CreateDepositForm(data=data)

        self.assertFalse(form.is_valid())
        self.assertIn('custom_payout_dates', form.errors)

    def test_custom_schedule_requires_at_least_one_date(self) -> None:
        data = self._base_data()
        data['payout_schedule_kind'] = 'custom'

        form = CreateDepositForm(data=data)

        self.assertFalse(form.is_valid())
        self.assertIn('custom_payout_dates', form.errors)

    def test_custom_schedule_parses_comma_and_newline_separated_dates(
        self,
    ) -> None:
        data = self._base_data()
        data['payout_schedule_kind'] = 'custom'
        data['custom_payout_dates'] = '15/07/2026,\n01/09/2026'

        form = CreateDepositForm(data=data)

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.cleaned_data['custom_payout_dates'],
            [date(2026, 7, 15), date(2026, 9, 1)],
        )

    def test_custom_schedule_rejects_unparseable_date(self) -> None:
        data = self._base_data()
        data['payout_schedule_kind'] = 'custom'
        data['custom_payout_dates'] = 'not-a-date'

        form = CreateDepositForm(data=data)

        self.assertFalse(form.is_valid())
        self.assertIn('custom_payout_dates', form.errors)


class CreateDepositFormRateKindTests(TestCase):
    def test_rate_kind_field_offers_fixed_and_floating(self) -> None:
        form = CreateDepositForm()
        rate_kind_field = cast('ChoiceField', form.fields['rate_kind'])
        choices = cast(
            'list[tuple[str, str]]',
            rate_kind_field.choices,
        )
        choice_values = [choice[0] for choice in choices]
        self.assertIn(DepositTerm.RateKind.FIXED, choice_values)
        self.assertIn(DepositTerm.RateKind.FLOATING, choice_values)


class AddFloatingRatePeriodFormTests(TestCase):
    def test_requires_non_blank_note(self) -> None:
        form = AddFloatingRatePeriodForm(
            data={
                'starts_on': '2026-03-01',
                'annual_rate': '11.50',
                'note': '   ',
            },
        )

        self.assertFalse(form.is_valid())
        self.assertIn('note', form.errors)

    def test_valid_with_note_and_positive_rate(self) -> None:
        form = AddFloatingRatePeriodForm(
            data={
                'starts_on': '2026-03-01',
                'annual_rate': '11.50',
                'note': 'КС ЦБ РФ + 2%',
            },
        )

        self.assertTrue(form.is_valid(), form.errors)


class RenewDepositFormTests(TestCase):
    def test_initial_values_preserve_previous_terms_for_explicit_editing(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        account = Account.objects.create(
            user=user,
            name_account='Вклад',
            type_account=constants.ACCOUNT_TYPE_DEBIT,
            currency='RUB',
            balance='50000.00',
        )
        Account.objects.filter(pk=account.pk).update(
            type_account=constants.ACCOUNT_TYPE_DEPOSIT,
        )
        account.refresh_from_db()
        deposit = Deposit.objects.create(
            account=account,
            name='Вклад',
            bank=_sberbank(),
        )
        term = DepositTerm.objects.create(
            deposit=deposit,
            opened_on=date(2025, 1, 1),
            matures_on=date(2026, 1, 1),
            payout_schedule_kind=DepositTerm.PayoutScheduleKind.CUSTOM,
            withdrawal_allowed=True,
            withdrawal_deadline=date(2025, 7, 1),
            minimum_balance=Decimal('10000.00'),
            top_up_allowed=True,
            top_up_deadline=date(2025, 8, 1),
        )
        term.rate_periods.create(
            starts_on=term.opened_on,
            ends_on=term.matures_on,
            annual_rate='12.50',
        )
        term.payout_schedule_dates.create(payout_on=date(2025, 6, 1))

        form = RenewDepositForm(term=term)

        self.assertEqual(form.initial['opened_on'], date(2026, 1, 2))
        self.assertEqual(form.initial['matures_on'], date(2027, 1, 2))
        self.assertEqual(form.initial['annual_rate'], Decimal('12.50'))
        self.assertEqual(
            form.initial['payout_schedule_kind'],
            DepositTerm.PayoutScheduleKind.CUSTOM,
        )
        self.assertEqual(form.initial['custom_payout_dates'], '02/06/2026')
        self.assertTrue(form.initial['withdrawal_allowed'])
        self.assertEqual(form.initial['withdrawal_deadline'], date(2026, 7, 2))
        self.assertEqual(form.initial['minimum_balance'], Decimal('10000.00'))
        self.assertEqual(form.initial['top_up_deadline'], date(2026, 8, 2))
        self.assertNotIn('name', form.fields)
        self.assertNotIn('balance', form.fields)

    def test_renewal_keeps_the_rate_kind_required(self) -> None:
        """A renewal never falls back to a fixed rate on its own.

        Only the create form treats an untouched rate kind as the
        fixed-rate default; a renewal must state it, otherwise a floating
        deposit could silently continue as a fixed one.
        """
        user = cast('User', UserFactory())
        term = _active_term(user)
        data = {
            'opened_on': '2027-01-01',
            'matures_on': '2027-12-31',
            'annual_rate': '12.00',
        }

        form = RenewDepositForm(term=term, data=data)

        self.assertFalse(form.is_valid())
        self.assertIn('rate_kind', form.errors)


def _active_term(user: 'User') -> DepositTerm:
    service = ApplicationContainer().deposits.deposit_service()
    deposit = service.create_term_deposit(
        CreateDepositCommand(
            user=user,
            name='Вклад для формы подтверждения',
            bank=_sberbank(),
            currency='RUB',
            balance=Decimal('500.00'),
            opened_on=date(2026, 1, 1),
            matures_on=date(2026, 12, 31),
            annual_rate=Decimal('12.00'),
            rate_kind=DepositTerm.RateKind.FIXED,
        ),
    )
    return cast('DepositTerm', deposit.current_term)


class CapitalizeInterestFormTests(TestCase):
    def _base_data(self) -> dict[str, object]:
        return {
            'destination': 'capitalization',
            'gross': '100.00',
            'withholding': '10.00',
            'posting_on': '2026-07-01',
        }

    def test_offers_single_received_interest_amount_and_operation_date(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)

        form = CapitalizeInterestForm(term=term, user=user)

        self.assertEqual(
            str(form.fields['gross'].label),
            'Полученные проценты',
        )
        self.assertEqual(
            str(form.fields['posting_on'].label),
            'Дата операции',
        )
        self.assertNotIn('net', form.fields)
        self.assertFalse(form.fields['withholding'].required)
        self.assertFalse(form.fields['value_on'].required)
        self.assertEqual(form.fields['withholding'].initial, Decimal(0))
        self.assertIn(
            'банк налог не удерживает',
            str(
                form.fields['gross'].help_text,
            ),
        )

    def test_net_is_derived_on_the_server_from_amount_and_withholding(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        data = self._base_data()
        data['reason'] = 'Внеплановая выплата банка.'

        form = CapitalizeInterestForm(data=data, term=term, user=user)

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['net'], Decimal('90.00'))

    def test_value_on_defaults_to_operation_date(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        data = self._base_data()
        data['reason'] = 'Внеплановая выплата банка.'

        form = CapitalizeInterestForm(data=data, term=term, user=user)

        self.assertNotIn('value_on', form.initial)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.cleaned_data['value_on'],
            date(2026, 7, 1),
        )

    def test_changed_operation_date_drives_empty_value_on(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        data = self._base_data()
        data['posting_on'] = '2026-08-15'
        data['reason'] = 'Внеплановая выплата банка.'

        form = CapitalizeInterestForm(data=data, term=term, user=user)

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.cleaned_data['value_on'],
            date(2026, 8, 15),
        )

    def test_withholding_cannot_exceed_received_interest(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        data = self._base_data()
        data['withholding'] = '150.00'
        data['reason'] = 'Внеплановая выплата банка.'

        form = CapitalizeInterestForm(data=data, term=term, user=user)

        self.assertFalse(form.is_valid())
        self.assertIn('withholding', form.errors)

    def test_withholding_cannot_be_negative(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        data = self._base_data()
        data['withholding'] = '-1.00'
        data['reason'] = 'Внеплановая выплата банка.'

        form = CapitalizeInterestForm(data=data, term=term, user=user)

        self.assertFalse(form.is_valid())
        self.assertIn('withholding', form.errors)

    def test_withholding_rejects_more_than_two_decimals(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        data = self._base_data()
        data['withholding'] = '1.234'
        data['reason'] = 'Внеплановая выплата банка.'

        form = CapitalizeInterestForm(data=data, term=term, user=user)

        self.assertFalse(form.is_valid())
        self.assertIn('withholding', form.errors)

    def test_advanced_fields_start_collapsed_until_error_or_value(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        unbound_form = CapitalizeInterestForm(term=term, user=user)
        self.assertFalse(unbound_form.advanced_fields_open)

        data = self._base_data()
        data['reason'] = 'Внеплановая выплата банка.'
        data['withholding'] = '5.00'
        explicit_form = CapitalizeInterestForm(data=data, term=term, user=user)
        self.assertTrue(explicit_form.is_valid(), explicit_form.errors)
        self.assertTrue(explicit_form.advanced_fields_open)

        data['withholding'] = '200.00'
        invalid_form = CapitalizeInterestForm(data=data, term=term, user=user)
        self.assertFalse(invalid_form.is_valid())
        self.assertTrue(invalid_form.advanced_fields_open)

    def test_requires_reason_when_forecast_not_selected(self) -> None:
        """Hiding `forecast`/`reason` in the frontend scenario switch must
        not weaken server-side validation."""
        user = cast('User', UserFactory())
        term = _active_term(user)

        form = CapitalizeInterestForm(
            data=self._base_data(),
            term=term,
            user=user,
        )

        self.assertFalse(form.is_valid())
        self.assertIn(
            'Выберите ожидаемую выплату или укажите причину',
            str(form.errors),
        )

    def test_reason_scenario_ignores_preselected_forecast(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        forecast = term.interest_forecasts.get()
        data = self._base_data()
        data['forecast'] = forecast.pk
        data['cif_scenario_switch'] = 'reason'
        data['reason'] = 'Внеплановая выплата банка.'

        form = CapitalizeInterestForm(data=data, term=term, user=user)

        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.cleaned_data['forecast'])
        self.assertEqual(
            form.cleaned_data['reason'],
            'Внеплановая выплата банка.',
        )

    def test_forecast_scenario_drops_reason(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        forecast = term.interest_forecasts.get()
        data = self._base_data()
        data['forecast'] = forecast.pk
        data['cif_scenario_switch'] = 'forecast'
        data['reason'] = 'Пояснение, которое не должно сохраниться.'

        form = CapitalizeInterestForm(data=data, term=term, user=user)

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['reason'], '')

    def test_reason_alone_is_sufficient_without_forecast(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        data = self._base_data()
        data['reason'] = 'Внеплановая выплата банка.'

        form = CapitalizeInterestForm(data=data, term=term, user=user)

        self.assertTrue(form.is_valid(), form.errors)

    def test_forecast_alone_is_sufficient_without_reason(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        forecast = term.interest_forecasts.create(
            payout_on=date(2026, 7, 1),
            amount=Decimal('90.00'),
            period_starts_on=date(2026, 1, 1),
            period_ends_on=date(2026, 7, 1),
        )
        data = self._base_data()
        data['forecast'] = forecast.pk

        form = CapitalizeInterestForm(data=data, term=term, user=user)

        self.assertTrue(form.is_valid(), form.errors)

    def test_internal_account_destination_requires_destination_account(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        data = self._base_data()
        data['reason'] = 'Внеплановая выплата банка.'
        data['destination'] = 'internal_account'

        form = CapitalizeInterestForm(data=data, term=term, user=user)

        self.assertFalse(form.is_valid())
        self.assertIn('destination_account', form.errors)


class CapitalizeInterestForecastAutofillTests(TestCase):
    def _term_with_forecast(self) -> tuple['User', DepositTerm]:
        user = cast('User', UserFactory())
        term = _active_term(user)
        forecast = term.interest_forecasts.get()
        forecast.amount = Decimal('4321.09')
        forecast.save(update_fields=['amount'])
        return user, term

    def test_earliest_forecast_is_preselected_with_amount_and_date(
        self,
    ) -> None:
        user, term = self._term_with_forecast()

        form = CapitalizeInterestForm(term=term, user=user)

        forecast = term.interest_forecasts.get()
        self.assertEqual(form.initial['forecast'], forecast.pk)
        self.assertEqual(form.initial['gross'], Decimal('4321.09'))
        self.assertEqual(form.initial['posting_on'], forecast.payout_on)
        self.assertNotIn('value_on', form.initial)

    def test_forecast_options_carry_amount_and_date_for_autofill(
        self,
    ) -> None:
        user, term = self._term_with_forecast()
        forecast = term.interest_forecasts.get()

        form = CapitalizeInterestForm(term=term, user=user)
        html = str(form['forecast'])

        self.assertIn('data-amount="4321.09"', html)
        self.assertIn(
            f'data-payout-on="{forecast.payout_on.isoformat()}"',
            html,
        )

    def test_operation_date_defaults_to_today_without_forecast(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        term.interest_forecasts.all().delete()

        form = CapitalizeInterestForm(term=term, user=user)

        self.assertEqual(
            form.initial['posting_on'],
            timezone.localdate(),
        )


class CloseMaturedDepositFormTests(TestCase):
    def _bound_data(self, term: DepositTerm) -> dict[str, object]:
        return {
            'destination': 'external',
            'principal': str(term.deposit.account.balance),
            'gross': '500.00',
            'withholding': '50.00',
            'posting_on': term.matures_on.isoformat(),
        }

    def test_offers_single_received_interest_amount_and_operation_date(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)

        form = CloseMaturedDepositForm(term=term, user=user)

        self.assertEqual(
            str(form.fields['gross'].label),
            'Полученные проценты',
        )
        self.assertEqual(
            str(form.fields['posting_on'].label),
            'Дата операции',
        )
        self.assertNotIn('net', form.fields)
        self.assertFalse(form.fields['withholding'].required)
        self.assertFalse(form.fields['value_on'].required)

    def test_default_operation_date_is_term_maturity(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)

        form = CloseMaturedDepositForm(term=term, user=user)

        self.assertEqual(form.initial['posting_on'], term.matures_on)
        self.assertNotIn('value_on', form.initial)

    def test_net_is_derived_on_the_server_from_amount_and_withholding(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)

        form = CloseMaturedDepositForm(
            data=self._bound_data(term),
            term=term,
            user=user,
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data['net'], Decimal('450.00'))
        self.assertEqual(
            form.cleaned_data['value_on'],
            term.matures_on,
        )

    def test_withholding_cannot_exceed_received_interest(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        data = self._bound_data(term)
        data['withholding'] = '600.00'

        form = CloseMaturedDepositForm(
            data=data,
            term=term,
            user=user,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('withholding', form.errors)


class CloseMaturedPrecedingDepositFormTests(TestCase):
    user: ClassVar[User]
    deposit: ClassVar[Deposit]
    term: ClassVar[DepositTerm]
    forecast: ClassVar[DepositInterestForecast]

    @classmethod
    def setUpTestData(cls) -> None:
        cls.user = cast('User', UserFactory())
        today = timezone.localdate()
        matures_on = today - timedelta(days=(today.weekday() - 5) % 7)
        service = ApplicationContainer().deposits.deposit_service()
        cls.deposit = service.create_term_deposit(
            CreateDepositCommand(
                user=cls.user,
                name='Вклад с переносом выплаты назад',
                bank=_sberbank(),
                currency='RUB',
                balance=Decimal('10000.00'),
                opened_on=matures_on - timedelta(days=365),
                matures_on=matures_on,
                annual_rate=Decimal('10.00'),
                rate_kind=DepositTerm.RateKind.FIXED,
                forecast_terms=ForecastTerms(
                    business_day_convention=(
                        DepositTerm.BusinessDayConvention.PRECEDING
                    ),
                ),
            ),
        )
        cls.term = cls.deposit.current_term
        cls.forecast = cls.term.interest_forecasts.get()

    def test_rolled_final_forecast_date_is_allowed(self) -> None:
        self.assertLess(self.forecast.payout_on, self.term.matures_on)

        form = CloseMaturedDepositForm(
            data={
                'destination': 'external',
                'forecast': self.forecast.pk,
                'principal': str(self.term.deposit.account.balance),
                'gross': str(self.forecast.amount),
                'posting_on': self.forecast.payout_on.isoformat(),
            },
            term=self.term,
            user=self.user,
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.cleaned_data['value_on'],
            self.forecast.payout_on,
        )

    def test_default_operation_date_is_rolled_payout(self) -> None:
        form = CloseMaturedDepositForm(term=self.term, user=self.user)

        self.assertEqual(
            form.initial['posting_on'],
            self.forecast.payout_on,
        )


class DepositFormHelpTextTests(TestCase):
    def test_create_form_explains_non_obvious_fields(self) -> None:
        form = CreateDepositForm()

        for field_name in (
            'balance',
            'annual_rate',
            'tracking_started_on',
            'rate_kind',
            'day_count_convention',
            'payout_schedule_kind',
            'interest_payout_destination',
            'business_day_convention',
            'withdrawal_allowed',
            'top_up_allowed',
            'early_closure_annual_rate',
        ):
            with self.subTest(field_name=field_name):
                self.assertTrue(
                    str(form.fields[field_name].help_text).strip(),
                )

    def test_money_forms_explain_operation_date_and_amount(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)

        capitalize_form = CapitalizeInterestForm(term=term, user=user)
        close_form = CloseMaturedDepositForm(term=term, user=user)
        top_up_form = TopUpDepositForm(user=user, currency='RUB')
        withdraw_form = WithdrawDepositForm(user=user, currency='RUB')

        for form, field_name in (
            (capitalize_form, 'posting_on'),
            (capitalize_form, 'withholding'),
            (close_form, 'posting_on'),
            (close_form, 'withholding'),
            (top_up_form, 'effective_on'),
            (withdraw_form, 'effective_on'),
        ):
            with self.subTest(form=type(form).__name__, field=field_name):
                self.assertTrue(
                    str(form.fields[field_name].help_text).strip(),
                )

    def test_transfer_date_and_clear_labels_in_deposit_forms(self) -> None:
        user = cast('User', UserFactory())
        create_form = CreateDepositForm(user=user)
        top_up_form = TopUpDepositForm(user=user, currency='RUB')
        withdraw_form = WithdrawDepositForm(user=user, currency='RUB')

        self.assertEqual(
            str(top_up_form.fields['effective_on'].label),
            'Дата валютирования',
        )
        self.assertIn(
            'Может отличаться от даты отправки',
            str(top_up_form.fields['effective_on'].help_text),
        )
        self.assertEqual(
            str(withdraw_form.fields['effective_on'].label),
            'Дата перевода',
        )
        self.assertEqual(
            str(create_form.fields['source_account'].label),
            'Счёт списания',
        )
        self.assertIn(
            'Actual/Actual',
            str(create_form.fields['day_count_convention'].help_text),
        )
        schedule_field = cast(
            'ChoiceField',
            create_form.fields['payout_schedule_kind'],
        )
        schedule_choices = cast(
            'list[tuple[str, Any]]',
            schedule_field.choices,
        )
        schedule_values = [value for value, _label in schedule_choices]
        self.assertIn(
            DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY,
            schedule_values,
        )
        self.assertIn(
            'interest_accrual_starts_on',
            CreateDepositForm.ADVANCED_FIELD_NAMES,
        )
        self.assertIn('interest_accrual_starts_on', create_form.fields)

    def test_interest_accrual_starts_on_validates_term_bounds(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        invalid_form = CorrectPayoutScheduleForm(
            data={
                'payout_schedule_kind': (
                    DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                ),
                'interest_payout_destination': (
                    term.interest_payout_destination
                ),
                'interest_accrual_starts_on': (
                    term.opened_on - timedelta(days=1)
                ).isoformat(),
            },
            term=term,
        )
        self.assertFalse(invalid_form.is_valid())
        self.assertIn('interest_accrual_starts_on', invalid_form.errors)

        valid_form = CorrectPayoutScheduleForm(
            data={
                'payout_schedule_kind': (
                    DepositTerm.PayoutScheduleKind.MONTHLY_FIRST_DAY
                ),
                'interest_payout_destination': (
                    term.interest_payout_destination
                ),
                'interest_accrual_starts_on': (
                    term.opened_on + timedelta(days=1)
                ).isoformat(),
            },
            term=term,
        )
        self.assertTrue(valid_form.is_valid(), valid_form.errors)
        self.assertEqual(
            valid_form.cleaned_data['interest_accrual_starts_on'],
            term.opened_on + timedelta(days=1),
        )


class CorrectForecastAmountFormTests(TestCase):
    def test_rejects_negative_amount(self) -> None:
        form = CorrectForecastAmountForm(data={'amount': '-1.00'})

        self.assertFalse(form.is_valid())
        self.assertIn('amount', form.errors)

    def test_accepts_zero_and_positive_amounts(self) -> None:
        for raw in ('0.00', '150.50'):
            with self.subTest(raw=raw):
                form = CorrectForecastAmountForm(data={'amount': raw})
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(
                    form.cleaned_data['amount'],
                    Decimal(raw),
                )


class CorrectPayoutScheduleFormTests(TestCase):
    def test_initial_values_come_from_the_term(self) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)
        term.payout_schedule_kind = DepositTerm.PayoutScheduleKind.MONTHLY
        term.interest_payout_destination = 'internal_account'
        term.save(
            update_fields=[
                'payout_schedule_kind',
                'interest_payout_destination',
            ],
        )

        form = CorrectPayoutScheduleForm(term=term)

        self.assertEqual(
            form.initial['payout_schedule_kind'],
            DepositTerm.PayoutScheduleKind.MONTHLY,
        )
        self.assertEqual(
            form.initial['interest_payout_destination'],
            'internal_account',
        )

    def test_offers_the_full_set_of_choices_including_custom_and_external(
        self,
    ) -> None:
        user = cast('User', UserFactory())
        term = _active_term(user)

        form = CorrectPayoutScheduleForm(term=term)
        schedule_field = cast(
            'ChoiceField',
            form.fields['payout_schedule_kind'],
        )
        destination_field = cast(
            'ChoiceField',
            form.fields['interest_payout_destination'],
        )
        schedule_choices = cast(
            'list[tuple[str, str]]',
            schedule_field.choices,
        )
        destination_choices = cast(
            'list[tuple[str, str]]',
            destination_field.choices,
        )

        schedule_values = [choice[0] for choice in schedule_choices]
        destination_values = [choice[0] for choice in destination_choices]
        self.assertIn(DepositTerm.PayoutScheduleKind.CUSTOM, schedule_values)
        self.assertIn('external', destination_values)

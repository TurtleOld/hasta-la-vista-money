from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, cast

from django import forms
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from hasta_la_vista_money import constants
from hasta_la_vista_money.deposits.models import (
    DepositCapitalizationEvent,
    DepositInterestForecast,
    DepositPrincipalEvent,
    DepositTerm,
)
from hasta_la_vista_money.finance_account.bank_constants import (
    BANK_DEFAULT,
)
from hasta_la_vista_money.finance_account.currencies import currency_choices
from hasta_la_vista_money.finance_account.models import Account, Bank

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User


def _deposit_date_widget() -> forms.DateInput:
    return forms.DateInput(
        format=constants.HTML5_DATE_INPUT_VALUE_FORMAT,
        attrs={
            'type': 'date',
            'lang': 'ru-RU',
            'data-flatpickr': 'true',
            'data-flatpickr-mode': 'date',
            'placeholder': _('ДД.ММ.ГГГГ'),
        },
    )


def _parse_html5_date(token: str) -> date:
    for date_format in constants.HTML5_DATE_INPUT_FORMATS:
        try:
            return (
                datetime.strptime(token, date_format)
                .replace(
                    tzinfo=UTC,
                )
                .date()
            )
        except ValueError:
            continue
    message = _('Неверный формат даты: %(token)s') % {'token': token}
    raise ValidationError(message)


class ReverseDepositEventForm(forms.Form):
    reason = forms.CharField(
        max_length=constants.TWO_HUNDRED_FIFTY,
        label=_('Причина аннулирования'),
        widget=forms.Textarea(attrs={'rows': 2}),
    )
    reversed_on = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата аннулирования'),
    )

    def clean_reason(self) -> str:
        reason = cast('str', self.cleaned_data['reason']).strip()
        if not reason:
            raise ValidationError(_('Укажите причину аннулирования.'))
        return reason


class CreateDepositForm(forms.Form):
    """Deposit contract with the common fields shown before rare terms."""

    PRIMARY_FIELD_NAMES: ClassVar[tuple[str, ...]] = (
        'name',
        'bank',
        'currency',
        'balance',
        'annual_rate',
        'opened_on',
        'matures_on',
        'payout_schedule_kind',
        'interest_payout_destination',
    )
    OPENING_DETAIL_FIELD_NAMES: ClassVar[tuple[str, ...]] = (
        'source_account',
        'tracking_started_on',
    )
    ADVANCED_FIELD_NAMES: ClassVar[tuple[str, ...]] = (
        'rate_kind',
        'custom_payout_dates',
        'day_count_convention',
        'interest_accrual_starts_on',
        'accrual_start_included',
        'accrual_end_included',
        'business_day_convention',
        'top_up_allowed',
        'minimum_top_up_amount',
        'maximum_top_up_amount',
        'top_up_deadline',
        'maximum_balance',
        'withdrawal_allowed',
        'minimum_withdrawal_amount',
        'maximum_withdrawal_amount',
        'withdrawal_deadline',
        'minimum_balance',
        'early_closure_recalculation_scope',
        'early_closure_annual_rate',
        'early_closure_withdrawn_amount',
    )

    early_closure_annual_rate = forms.DecimalField(
        required=False,
        min_value=0,
        max_digits=6,
        decimal_places=2,
        label=_('Ставка досрочного расторжения, %'),
        help_text=_(
            'Ставка, которую банк применяет, если закрыть вклад раньше '
            'срока. Если банк её не меняет, оставьте поле пустым.',
        ),
    )
    early_closure_recalculation_scope = forms.ChoiceField(
        choices=DepositTerm.EarlyClosureRecalculationScope.choices,
        initial=DepositTerm.EarlyClosureRecalculationScope.UNSUPPORTED,
        required=False,
        label=_('Область пересчёта при досрочном расторжении'),
        help_text=_(
            'Как банк пересчитывает уже начисленные проценты при '
            'досрочном закрытии. Обычно достаточно «формула банка '
            'не поддерживается»',
        ),
    )
    early_closure_withdrawn_amount = forms.DecimalField(
        required=False,
        min_value=0,
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=_('Сумма для пересчёта'),
        help_text=_(
            'Только если банк пересчитывает проценты по части вклада. '
            'Укажите эту часть.',
        ),
    )
    withdrawal_allowed = forms.BooleanField(
        required=False,
        label=_('Разрешено частичное снятие'),
        help_text=_('Отметьте, если по договору можно снимать часть денег.'),
    )
    minimum_withdrawal_amount = forms.DecimalField(
        required=False,
        min_value=constants.MIN_MONEY_AMOUNT,
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=_('Минимальная сумма снятия'),
        help_text=_('Наименьшая сумма одного снятия по договору.'),
    )
    maximum_withdrawal_amount = forms.DecimalField(
        required=False,
        min_value=constants.MIN_MONEY_AMOUNT,
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=_('Максимальная сумма снятия'),
        help_text=_('Наибольшая сумма одного снятия по договору.'),
    )
    withdrawal_deadline = forms.DateField(
        required=False,
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Крайний срок снятия'),
        help_text=_(
            'Последняя дата, когда банк разрешает частичное снятие.',
        ),
    )
    minimum_balance = forms.DecimalField(
        required=False,
        min_value=0,
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        initial=Decimal(),
        label=_('Неснижаемый остаток'),
        help_text=_(
            'Сумма, которая должна остаться на вкладе после снятия.',
        ),
    )
    top_up_allowed = forms.BooleanField(
        required=False,
        label=_('Разрешено пополнение'),
        help_text=_('Отметьте, если вклад можно пополнять.'),
    )
    minimum_top_up_amount = forms.DecimalField(
        required=False,
        min_value=constants.MIN_MONEY_AMOUNT,
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=_('Минимальная сумма пополнения'),
        help_text=_('Наименьшая сумма одного пополнения по договору.'),
    )
    maximum_top_up_amount = forms.DecimalField(
        required=False,
        min_value=constants.MIN_MONEY_AMOUNT,
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=_('Максимальная сумма пополнения'),
        help_text=_('Наибольшая сумма одного пополнения по договору.'),
    )
    top_up_deadline = forms.DateField(
        required=False,
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Крайний срок пополнения'),
        help_text=_('Последняя дата, когда вклад можно пополнить.'),
    )
    maximum_balance = forms.DecimalField(
        required=False,
        min_value=constants.MIN_MONEY_AMOUNT,
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=_('Максимальный остаток после пополнения'),
        help_text=_(
            'Предел, выше которого банк не принимает пополнения.',
        ),
    )
    opening_method = forms.ChoiceField(
        choices=(
            (
                DepositPrincipalEvent.Type.FUNDING,
                _('Открываю новый вклад'),
            ),
            (
                DepositPrincipalEvent.Type.OPENING_POSITION,
                _('Добавляю уже открытый вклад'),
            ),
        ),
        label=_('Способ учёта вклада'),
        help_text=_(
            'Выберите, откуда возьмётся тело вклада: переведёте его '
            'со своего счёта или только зафиксируете уже открытый вклад.',
        ),
        widget=forms.RadioSelect,
    )
    rate_kind = forms.ChoiceField(
        choices=DepositTerm.RateKind.choices,
        initial=DepositTerm.RateKind.FIXED,
        required=False,
        label=_('Тип ставки'),
        help_text=_(
            'Фиксированная — одна ставка на весь срок. Плавающая — '
            'ставка меняется по периодам.',
        ),
        widget=forms.RadioSelect,
    )
    day_count_convention = forms.ChoiceField(
        choices=DepositTerm.DayCountConvention.choices,
        initial=DepositTerm.DayCountConvention.ACTUAL_ACTUAL,
        required=False,
        label=_('Метод расчёта дней'),
        help_text=_(
            'Как банк делит годовую ставку на дни: Actual/Actual '
            '(365 или 366 в високосный год, стандарт для РФ) или Actual/365.',
        ),
    )
    interest_accrual_starts_on = forms.DateField(
        required=False,
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата начала начисления процентов'),
        help_text=_(
            'Укажите, если банк начал начислять проценты позже даты открытия. '
            'Если оставить пустым, используется дата открытия.',
        ),
    )
    accrual_start_included = forms.BooleanField(
        required=False,
        initial=False,
        label=_('Учитывать день поступления средств'),
        help_text=_(
            'Обычно день открытия и день пополнения не учитываются — '
            'проценты начисляются со следующего дня.',
        ),
    )
    accrual_end_included = forms.BooleanField(
        required=False,
        initial=True,
        label=_('Учитывать день возврата вклада'),
        help_text=_(
            'Обычно день окончания срока входит в расчёт процентов.',
        ),
    )
    payout_schedule_kind = forms.ChoiceField(
        choices=DepositTerm.PayoutScheduleKind.choices,
        initial=DepositTerm.PayoutScheduleKind.MATURITY,
        required=False,
        label=_('Расписание выплат'),
        help_text=_(
            'Когда банк выплачивает проценты: в конце срока, каждый месяц '
            'в день открытия, 1-го числа за календарный месяц или в свои даты.',
        ),
    )
    interest_payout_destination = forms.ChoiceField(
        choices=DepositTerm.PayoutDestination.choices,
        initial=DepositTerm.PayoutDestination.CAPITALIZATION,
        required=False,
        label=_('Обычный способ выплаты процентов'),
        help_text=_(
            'Что банк обычно делает с процентами: добавляет к вкладу '
            'или переводит на счёт.',
        ),
    )
    custom_payout_dates = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={'rows': 2}),
        label=_('Даты индивидуального расписания'),
        help_text=_(
            'Только для индивидуального расписания. Через запятую или '
            'с новой строки, формат ДД/ММ/ГГГГ. Дата окончания срока '
            'учитывается автоматически.',
        ),
    )
    business_day_convention = forms.ChoiceField(
        choices=DepositTerm.BusinessDayConvention.choices,
        initial=DepositTerm.BusinessDayConvention.NONE,
        required=False,
        label=_('Перенос выплаты на рабочий день'),
        help_text=_(
            'Как банк поступает, если дата выплаты выпадает на выходной.',
        ),
    )
    name = forms.CharField(
        max_length=constants.TWO_HUNDRED_FIFTY,
        label=_('Название вклада'),
        help_text=_('Как вклад будет называться в приложении.'),
    )
    bank = forms.ModelChoiceField(
        queryset=Bank.objects.none(),
        label=_('Банк'),
        help_text=_('Выберите банк из списка или добавьте свой.'),
    )
    currency = forms.ChoiceField(
        choices=currency_choices(),
        label=_('Валюта'),
        help_text=_('Валюта вклада по договору.'),
    )
    balance = forms.DecimalField(
        min_value=0,
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=_('Сумма вклада'),
        help_text=_('Сумма, которую вы положили на вклад.'),
    )
    source_account = forms.ModelChoiceField(
        queryset=Account.objects.none(),
        required=False,
        label=_('Счёт списания'),
        help_text=_('Только собственный счёт в валюте вклада.'),
    )
    tracking_started_on = forms.DateField(
        required=False,
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата начала учёта'),
        help_text=_(
            'Дата, с которой приложение начнёт учитывать вклад. Если '
            'не знаете точную дату, укажите сегодняшнюю.',
        ),
    )
    opened_on = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата открытия'),
        help_text=_('Дата из договора вклада.'),
    )
    matures_on = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата окончания'),
        help_text=_('Дата, когда банк вернёт вклад.'),
    )
    annual_rate = forms.DecimalField(
        min_value=constants.MIN_ANNUAL_RATE,
        max_digits=6,
        decimal_places=2,
        label=_('Годовая ставка, %'),
        help_text=_(
            'Годовая ставка из договора, например 12,5. Проценты '
            'считаются от неё автоматически.',
        ),
    )

    def __init__(
        self,
        *args: Any,
        user: 'User | None' = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        bank_field = cast(
            'forms.ModelChoiceField[Bank]',
            self.fields['bank'],
        )
        if user is not None:
            source_account_field = cast(
                'forms.ModelChoiceField[Account]',
                self.fields['source_account'],
            )
            source_account_field.queryset = (
                Account.objects.available_for_operations()
                .filter(user=user)
                .exclude(type_account=constants.ACCOUNT_TYPE_DEPOSIT)
            )
            bank_field.queryset = Bank.objects.filter(
                models.Q(is_system=True) | models.Q(user=user),
            )
        else:
            bank_field.queryset = Bank.objects.filter(
                is_system=True,
            )
        self.initial.setdefault(
            'opening_method',
            DepositPrincipalEvent.Type.FUNDING,
        )

    @property
    def primary_fields(self) -> list[forms.BoundField]:
        return [
            self[name]
            for name in self.PRIMARY_FIELD_NAMES
            if name in self.fields
        ]

    @property
    def opening_detail_fields(self) -> list[forms.BoundField]:
        return [
            self[name]
            for name in self.OPENING_DETAIL_FIELD_NAMES
            if name in self.fields
        ]

    @property
    def advanced_fields(self) -> list[forms.BoundField]:
        return [
            self[name]
            for name in self.ADVANCED_FIELD_NAMES
            if name in self.fields
        ]

    @property
    def advanced_fields_open(self) -> bool:
        return any(self.errors.get(name) for name in self.ADVANCED_FIELD_NAMES)

    @property
    def selected_opening_method(self) -> str:
        if self.is_bound:
            selected = self.data.get('opening_method')
        else:
            selected = self.initial.get('opening_method')
        return str(selected or DepositPrincipalEvent.Type.FUNDING)

    def opening_method_options(self) -> list[dict[str, str]]:
        return [
            {
                'value': DepositPrincipalEvent.Type.FUNDING.value,
                'title': str(_('Открываю новый вклад')),
                'description': str(
                    _(
                        'Спишет сумму с выбранного счёта в приложении. '
                        'Выберите, если деньги вклада уже лежат на одном '
                        'из ваших счетов — даже когда вклад в банке уже '
                        'открыт.',
                    ),
                ),
            },
            {
                'value': DepositPrincipalEvent.Type.OPENING_POSITION.value,
                'title': str(_('Добавляю уже открытый вклад')),
                'description': str(
                    _(
                        'Деньги ни с какого счёта не спишутся: остаток '
                        'вклада только фиксируется. Только для вкладов, '
                        'деньги которых уже не входят в остатки ваших '
                        'счетов в приложении.',
                    ),
                ),
            },
        ]

    def clean_bank(self) -> str:
        bank = cast('Bank | None', self.cleaned_data.get('bank'))
        if bank is None or bank.code == BANK_DEFAULT:
            raise ValidationError(_('Выберите банк для срочного вклада.'))
        return bank.code

    def clean_custom_payout_dates(self) -> list[date]:
        raw = str(self.cleaned_data.get('custom_payout_dates', '')).strip()
        if not raw:
            return []
        tokens = [
            token.strip()
            for token in raw.replace('\n', ',').split(',')
            if token.strip()
        ]
        parsed_dates = [_parse_html5_date(token) for token in tokens]
        return sorted(parsed_dates)

    def clean(self) -> dict[str, Any]:
        cleaned_data = super().clean() or {}
        self._clean_rate_kind(cleaned_data)
        cleaned_data.setdefault('day_count_convention', None)
        if not cleaned_data['day_count_convention']:
            cleaned_data['day_count_convention'] = (
                DepositTerm.DayCountConvention.ACTUAL_ACTUAL
            )
        cleaned_data.setdefault('payout_schedule_kind', None)
        if not cleaned_data['payout_schedule_kind']:
            cleaned_data['payout_schedule_kind'] = (
                DepositTerm.PayoutScheduleKind.MATURITY
            )
        cleaned_data.setdefault('business_day_convention', None)
        if not cleaned_data['business_day_convention']:
            cleaned_data['business_day_convention'] = (
                DepositTerm.BusinessDayConvention.NONE
            )
        cleaned_data.setdefault('interest_payout_destination', None)
        if not cleaned_data['interest_payout_destination']:
            cleaned_data['interest_payout_destination'] = (
                DepositTerm.PayoutDestination.CAPITALIZATION
            )
        opened_on = cleaned_data.get('opened_on')
        matures_on = cleaned_data.get('matures_on')
        if opened_on and matures_on and matures_on <= opened_on:
            self.add_error(
                'matures_on',
                _('Дата окончания должна быть позже даты открытия.'),
            )
        accrual_start = cleaned_data.get('interest_accrual_starts_on')
        if (
            accrual_start is not None
            and opened_on is not None
            and matures_on is not None
            and not (opened_on <= accrual_start < matures_on)
        ):
            self.add_error(
                'interest_accrual_starts_on',
                _(
                    'Дата начала начисления процентов должна быть не раньше '
                    'даты открытия и раньше даты окончания вклада.',
                ),
            )
        opening_method = cleaned_data.get('opening_method')
        if (
            opening_method == DepositPrincipalEvent.Type.OPENING_POSITION
            and cleaned_data.get('tracking_started_on') is None
        ):
            self.add_error(
                'tracking_started_on',
                _('Укажите дату начала учёта вклада.'),
            )
        self._clean_opening_method(cleaned_data)
        if cleaned_data.get(
            'payout_schedule_kind',
        ) == DepositTerm.PayoutScheduleKind.CUSTOM and not cleaned_data.get(
            'custom_payout_dates',
        ):
            self.add_error(
                'custom_payout_dates',
                _(
                    'Для индивидуального расписания укажите хотя бы одну '
                    'дату выплаты.',
                ),
            )
        self._clean_custom_payout_dates(cleaned_data)
        self._clean_withdrawal_terms(cleaned_data)
        self._clean_top_up_terms(cleaned_data)
        self._clean_early_closure_terms(cleaned_data)
        return cleaned_data

    def _clean_rate_kind(self, cleaned_data: dict[str, Any]) -> None:
        """Fill in the rate kind only where the choice is optional.

        The create form leaves the rare terms untouched by default, so the
        fixed-rate contract is its fallback; the renewal form keeps the
        choice required, because a renewal must not silently turn a
        floating-rate deposit into a fixed-rate one.
        """
        rate_kind_field = cast('forms.ChoiceField', self.fields['rate_kind'])
        if rate_kind_field.required or cleaned_data.get('rate_kind'):
            return
        cleaned_data['rate_kind'] = DepositTerm.RateKind.FIXED

    def _clean_opening_method(self, cleaned_data: dict[str, Any]) -> None:
        """Keep the accounting method and the money source consistent.

        Funding requires an account to debit, while the opening position
        never moves money — a source account submitted there would be
        dropped silently and leave the deposit's amount undebited. The
        rejection is reported on the switch the user can see, because the
        source account field is hidden in that mode.
        """
        source_account = cleaned_data.get('source_account')
        opening_method = cleaned_data.get('opening_method')
        if opening_method == DepositPrincipalEvent.Type.FUNDING:
            if source_account is None:
                self.add_error(
                    'source_account',
                    _('Выберите счёт для финансирования вклада.'),
                )
            return
        if (
            opening_method == DepositPrincipalEvent.Type.OPENING_POSITION
            and source_account is not None
        ):
            self.add_error(
                'opening_method',
                _(
                    'Начальная позиция не переводит деньги: выберите '
                    '«Открываю новый вклад», чтобы списать сумму со счёта.',
                ),
            )

    def _clean_early_closure_terms(
        self,
        cleaned_data: dict[str, Any],
    ) -> None:
        scope = cleaned_data.get('early_closure_recalculation_scope') or (
            DepositTerm.EarlyClosureRecalculationScope.UNSUPPORTED
        )
        cleaned_data['early_closure_recalculation_scope'] = scope
        rate = cleaned_data.get('early_closure_annual_rate')
        if (
            scope != DepositTerm.EarlyClosureRecalculationScope.UNSUPPORTED
            and rate is None
        ):
            self.add_error(
                'early_closure_annual_rate',
                _('Укажите ставку досрочного расторжения.'),
            )
        if (
            scope == DepositTerm.EarlyClosureRecalculationScope.WITHDRAWN_AMOUNT
            and cleaned_data.get('early_closure_withdrawn_amount') is None
        ):
            self.add_error(
                'early_closure_withdrawn_amount',
                _('Укажите сумму для пересчёта.'),
            )

    def _clean_custom_payout_dates(
        self,
        cleaned_data: dict[str, Any],
    ) -> None:
        if (
            cleaned_data.get(
                'payout_schedule_kind',
            )
            != DepositTerm.PayoutScheduleKind.CUSTOM
        ):
            return
        payout_dates = cleaned_data.get('custom_payout_dates') or []
        if not payout_dates:
            return
        if len(payout_dates) != len(set(payout_dates)):
            self.add_error(
                'custom_payout_dates',
                _('Даты индивидуального расписания не должны повторяться.'),
            )
            return
        opened_on = cleaned_data.get('opened_on')
        matures_on = cleaned_data.get('matures_on')
        if opened_on is None or matures_on is None:
            return
        if any(
            not opened_on < payout_on <= matures_on
            for payout_on in payout_dates
        ):
            self.add_error(
                'custom_payout_dates',
                _('Дата выплаты должна попадать в срок вклада.'),
            )

    def _clean_withdrawal_terms(
        self,
        cleaned_data: dict[str, Any],
    ) -> None:
        if not cleaned_data.get('withdrawal_allowed'):
            for field_name in (
                'minimum_withdrawal_amount',
                'maximum_withdrawal_amount',
                'withdrawal_deadline',
            ):
                cleaned_data[field_name] = None
            cleaned_data['minimum_balance'] = Decimal()
            return
        minimum = cleaned_data.get('minimum_withdrawal_amount')
        maximum = cleaned_data.get('maximum_withdrawal_amount')
        if minimum and maximum and minimum > maximum:
            self.add_error(
                'maximum_withdrawal_amount',
                _('Максимальная сумма не может быть меньше минимальной.'),
            )

    def _clean_top_up_terms(self, cleaned_data: dict[str, Any]) -> None:
        if not cleaned_data.get('top_up_allowed'):
            for field_name in (
                'minimum_top_up_amount',
                'maximum_top_up_amount',
                'top_up_deadline',
                'maximum_balance',
            ):
                cleaned_data[field_name] = None
            return
        minimum = cleaned_data.get('minimum_top_up_amount')
        maximum = cleaned_data.get('maximum_top_up_amount')
        if minimum and maximum and minimum > maximum:
            self.add_error(
                'maximum_top_up_amount',
                _('Максимальная сумма не может быть меньше минимальной.'),
            )


class RenewDepositForm(CreateDepositForm):
    """Collect explicit contract terms for a deposit's next term."""

    def __init__(
        self,
        *args: Any,
        term: DepositTerm,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        for field_name in (
            'opening_method',
            'name',
            'bank',
            'currency',
            'balance',
            'source_account',
            'tracking_started_on',
        ):
            self.fields.pop(field_name)

        rate_kind_field = cast('forms.ChoiceField', self.fields['rate_kind'])
        rate_kind_field.required = True

        next_opened_on = term.matures_on + timedelta(days=1)
        duration = term.matures_on - term.opened_on
        renewal_delta = next_opened_on - term.opened_on
        latest_rate = term.rate_periods.order_by('-starts_on').first()
        custom_dates = ', '.join(
            (scheduled.payout_on + renewal_delta).strftime('%d/%m/%Y')
            for scheduled in term.payout_schedule_dates.all()
        )
        self.initial.update(
            {
                'opened_on': next_opened_on,
                'matures_on': next_opened_on + duration,
                'annual_rate': (
                    latest_rate.annual_rate if latest_rate is not None else None
                ),
                'rate_kind': term.rate_kind,
                'day_count_convention': term.day_count_convention,
                'accrual_start_included': term.accrual_start_included,
                'accrual_end_included': term.accrual_end_included,
                'payout_schedule_kind': term.payout_schedule_kind,
                'custom_payout_dates': custom_dates,
                'business_day_convention': term.business_day_convention,
                'interest_payout_destination': (
                    term.interest_payout_destination
                ),
                'withdrawal_allowed': term.withdrawal_allowed,
                'minimum_withdrawal_amount': term.minimum_withdrawal_amount,
                'maximum_withdrawal_amount': term.maximum_withdrawal_amount,
                'withdrawal_deadline': (
                    term.withdrawal_deadline + renewal_delta
                    if term.withdrawal_deadline is not None
                    else None
                ),
                'minimum_balance': term.minimum_balance,
                'top_up_allowed': term.top_up_allowed,
                'minimum_top_up_amount': term.minimum_top_up_amount,
                'maximum_top_up_amount': term.maximum_top_up_amount,
                'top_up_deadline': (
                    term.top_up_deadline + renewal_delta
                    if term.top_up_deadline is not None
                    else None
                ),
                'maximum_balance': term.maximum_balance,
            },
        )


class TopUpDepositForm(forms.Form):
    source_account = forms.ModelChoiceField(
        queryset=Account.objects.none(),
        label=pgettext_lazy('deposits', 'Счёт списания'),
        help_text=_('С какого вашего счёта уйдут деньги.'),
    )
    amount = forms.DecimalField(
        min_value=constants.MIN_MONEY_AMOUNT,
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=pgettext_lazy('deposits', 'Сумма пополнения'),
        help_text=_('Сумма, которую вы переводите на вклад.'),
    )
    effective_on = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата валютирования'),
        help_text=_(
            'Дата, с которой банк учёл пополнение на вкладе. Может отличаться '
            'от даты отправки перевода.',
        ),
    )
    exception_reason = forms.CharField(
        required=False,
        max_length=constants.TWO_HUNDRED_FIFTY,
        widget=forms.Textarea(attrs={'rows': 2}),
        label=_('Причина фактического исключения'),
        help_text=_(
            'Заполняйте, только если пополнение нарушает условия вклада, '
            'но банк его всё равно принял.',
        ),
    )

    def __init__(
        self,
        *args: Any,
        user: 'User',
        currency: str,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        field = cast(
            'forms.ModelChoiceField[Account]',
            self.fields['source_account'],
        )
        field.queryset = (
            Account.objects.available_for_operations()
            .filter(user=user, currency=currency)
            .exclude(type_account=constants.ACCOUNT_TYPE_DEPOSIT)
        )

    def clean_exception_reason(self) -> str:
        return str(self.cleaned_data['exception_reason']).strip()


class AdvancedInterestFieldsMixin:
    """Expose whether the collapsed rare fields should start expanded."""

    is_bound: bool
    data: Any
    errors: Any

    @property
    def advanced_fields_open(self) -> bool:
        if self.errors.get('withholding') or self.errors.get('value_on'):
            return True
        if not self.is_bound:
            return False
        withholding = (
            str(self.data.get('withholding', '')).strip().replace(',', '.')
        )
        value_on = str(self.data.get('value_on', '')).strip()
        return bool(value_on) or withholding not in ('', '0', '0.00')


class ForecastSelect(forms.Select):
    """Render forecast options with data for client-side autofill."""

    def create_option(
        self,
        name: str,
        value: Any,
        label: int | str,
        selected: bool,
        index: int,
        subindex: int | None = None,
        attrs: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        option = super().create_option(
            name,
            value,
            label,
            selected,
            index,
            subindex,
            attrs,
        )
        instance = getattr(value, 'instance', None)
        if isinstance(instance, DepositInterestForecast):
            option['attrs']['data-amount'] = str(instance.amount)
            option['attrs']['data-payout-on'] = instance.payout_on.isoformat()
        return option


class CapitalizeInterestForm(AdvancedInterestFieldsMixin, forms.Form):
    forecast = forms.ModelChoiceField(
        queryset=DepositInterestForecast.objects.none(),
        required=False,
        label=_('Ожидаемая выплата'),
        help_text=_(
            'Выберите строку из графика — сумма и дата подставятся '
            'автоматически, их можно изменить вручную.',
        ),
        widget=ForecastSelect,
    )
    destination = forms.ChoiceField(
        choices=DepositCapitalizationEvent.Destination.choices,
        required=False,
        label=_('Фактическое назначение выплаты'),
        help_text=_(
            'Куда банк зачислил проценты: на этот же вклад, на ваш счёт '
            'или внешнему получателю.',
        ),
    )
    destination_account = forms.ModelChoiceField(
        queryset=Account.objects.none(),
        required=False,
        label=_('Собственный счёт для выплаты'),
        help_text=_('Нужен только при выплате на другой ваш счёт.'),
    )
    gross = forms.DecimalField(
        min_value=constants.MIN_MONEY_AMOUNT,
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=_('Полученные проценты'),
        help_text=_(
            'Сумма процентов, которая пришла от банка. По вкладам в РФ '
            'банк налог не удерживает — укажите всю сумму.',
        ),
    )
    withholding = forms.DecimalField(
        required=False,
        min_value=Decimal(0),
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        initial=Decimal(0),
        label=_('Удержание налога'),
        help_text=_(
            'Заполняйте только если банк удержал налог. К зачислению '
            'придёт сумма процентов минус удержание.',
        ),
    )
    posting_on = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата операции'),
        help_text=_(
            'Дата, когда банк провёл выплату. Обычно это дата из '
            'выписки или уведомления банка.',
        ),
    )
    value_on = forms.DateField(
        required=False,
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата валютирования'),
        help_text=_(
            'Заполняйте только если банк учитывает деньги другой датой. '
            'Если оставить пустым, будет использована дата операции.',
        ),
    )
    reason = forms.CharField(
        required=False,
        max_length=constants.TWO_HUNDRED_FIFTY,
        widget=forms.Textarea(attrs={'rows': 2}),
        label=_('Причина внеплановой выплаты'),
        help_text=_(
            'Коротко объясните, почему выплаты нет в графике. '
            'Например: банк начислил проценты досрочно.',
        ),
    )

    def __init__(
        self,
        *args: Any,
        term: DepositTerm,
        user: 'User | None' = None,
        forecast_queryset: (
            models.QuerySet[DepositInterestForecast] | None
        ) = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.initial.setdefault(
            'destination',
            term.interest_payout_destination,
        )
        field = cast(
            'forms.ModelChoiceField[DepositInterestForecast]',
            self.fields['forecast'],
        )
        field.queryset = (
            forecast_queryset
            if forecast_queryset is not None
            else term.interest_forecasts.filter(
                confirmed=False,
                skipped=False,
            )
        )
        account_field = cast(
            'forms.ModelChoiceField[Account]',
            self.fields['destination_account'],
        )
        if user is not None:
            account_field.queryset = (
                Account.objects.available_for_operations()
                .filter(
                    user=user,
                    currency=term.deposit.account.currency,
                )
                .exclude(pk=term.deposit.account_id)
            )
        next_forecast = field.queryset.order_by('payout_on', 'pk').first()
        operation_on = timezone.localdate()
        if next_forecast is not None:
            operation_on = next_forecast.payout_on
            self.initial.setdefault('forecast', next_forecast.pk)
            self.initial.setdefault('gross', next_forecast.amount)
        self.initial.setdefault('posting_on', operation_on)

    def clean(self) -> dict[str, Any] | None:
        cleaned = super().clean()
        if cleaned is None:
            return cleaned
        gross = cleaned.get('gross')
        withholding = cleaned.get('withholding')
        if withholding is None:
            withholding = Decimal()
            cleaned['withholding'] = withholding
        scenario = (
            str(self.data.get('cif_scenario_switch', ''))
            if self.is_bound
            else ''
        )
        forecast = cleaned.get('forecast')
        reason = str(cleaned.get('reason', '')).strip()
        if scenario == 'reason':
            forecast = None
            cleaned['forecast'] = None
        elif scenario == 'forecast':
            reason = ''
            cleaned['reason'] = ''
        destination = (
            cleaned.get('destination') or (self.initial['destination'])
        )
        destination_account = cleaned.get('destination_account')
        cleaned['destination'] = destination
        posting_on = cleaned.get('posting_on')
        cleaned['value_on'] = cleaned.get('value_on') or posting_on
        if not self._derive_net(cleaned, gross, withholding):
            return cleaned
        if not forecast and not reason:
            raise ValidationError(
                _(
                    'Выберите ожидаемую выплату или укажите причину '
                    'внеплановой выплаты.',
                ),
            )
        if (
            destination
            == DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
            and destination_account is None
        ):
            self.add_error(
                'destination_account',
                _('Выберите собственный счёт для выплаты процентов.'),
            )
        if (
            destination
            != DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
            and destination_account is not None
        ):
            self.add_error(
                'destination_account',
                _('Счёт можно указать только для внутренней выплаты.'),
            )
        return cleaned

    def _derive_net(
        self,
        cleaned: dict[str, Any],
        gross: Any,
        withholding: Any,
    ) -> bool:
        if not isinstance(gross, Decimal) or not isinstance(
            withholding,
            Decimal,
        ):
            return False
        if withholding > gross:
            self.add_error(
                'withholding',
                _('Удержание не может быть больше полученных процентов.'),
            )
            return False
        net = gross - withholding
        if net <= 0:
            self.add_error(
                'gross',
                _('К зачислению должна прийти положительная сумма.'),
            )
            return False
        cleaned['net'] = net
        return True


class CloseMaturedDepositForm(AdvancedInterestFieldsMixin, forms.Form):
    destination = forms.ChoiceField(
        choices=(
            (
                DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT,
                _('На собственный счёт'),
            ),
            (
                DepositCapitalizationEvent.Destination.EXTERNAL,
                _('Внешнему получателю'),
            ),
        ),
        label=_('Назначение возврата'),
        help_text=_('Куда банк вернул тело вклада и проценты.'),
    )
    destination_account = forms.ModelChoiceField(
        queryset=Account.objects.none(),
        required=False,
        label=_('Собственный счёт для возврата'),
        help_text=_('Нужен только при возврате на другой ваш счёт.'),
    )
    forecast = forms.ModelChoiceField(
        queryset=DepositInterestForecast.objects.none(),
        required=False,
        label=_('Ожидаемая финальная выплата'),
        help_text=_(
            'Выберите строку из графика — сумма и дата подставятся '
            'автоматически, их можно изменить вручную.',
        ),
        widget=ForecastSelect,
    )
    principal = forms.DecimalField(
        min_value=Decimal(),
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=_('Возвращаемое тело вклада'),
        help_text=_(
            'Сумма, которую банк вернул без процентов. Обычно совпадает '
            'с остатком вклада.',
        ),
    )
    gross = forms.DecimalField(
        min_value=Decimal(),
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=_('Полученные проценты'),
        help_text=_(
            'Сумма процентов, которая пришла от банка. По вкладам в РФ '
            'банк налог не удерживает — укажите всю сумму.',
        ),
    )
    withholding = forms.DecimalField(
        required=False,
        min_value=Decimal(),
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        initial=Decimal(),
        label=_('Удержание налога'),
        help_text=_(
            'Заполняйте только если банк удержал налог. К зачислению '
            'придёт сумма процентов минус удержание.',
        ),
    )
    posting_on = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата операции'),
        help_text=_(
            'Дата, когда банк вернул вклад. По умолчанию — дата '
            'окончания срока.',
        ),
    )
    value_on = forms.DateField(
        required=False,
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата валютирования'),
        help_text=_(
            'Заполняйте только если банк учитывает деньги другой датой. '
            'Если оставить пустым, будет использована дата операции.',
        ),
    )

    def __init__(
        self,
        *args: Any,
        term: DepositTerm,
        user: 'User',
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.term = term
        account_field = cast(
            'forms.ModelChoiceField[Account]',
            self.fields['destination_account'],
        )
        account_field.queryset = (
            Account.objects.available_for_operations()
            .filter(user=user, currency=term.deposit.account.currency)
            .exclude(type_account=constants.ACCOUNT_TYPE_DEPOSIT)
        )
        forecast_field = cast(
            'forms.ModelChoiceField[DepositInterestForecast]',
            self.fields['forecast'],
        )
        forecast_field.queryset = term.interest_forecasts.filter(
            confirmed=False,
            skipped=False,
            period_ends_on=term.matures_on,
        )
        final_forecast = forecast_field.queryset.order_by(
            'payout_on',
            'pk',
        ).last()
        closed_on = term.matures_on
        if final_forecast is not None:
            closed_on = final_forecast.payout_on
            self.initial.setdefault('forecast', final_forecast.pk)
            self.initial.setdefault('gross', final_forecast.amount)
        self.initial.setdefault(
            'principal',
            term.deposit.account.balance,
        )
        self.initial.setdefault('posting_on', closed_on)

    def clean(self) -> dict[str, Any] | None:
        cleaned = super().clean()
        if cleaned is None:
            return cleaned
        destination = cleaned.get('destination')
        account = cleaned.get('destination_account')
        principal = cleaned.get('principal')
        posting_on = cleaned.get('posting_on')
        cleaned['value_on'] = cleaned.get('value_on') or posting_on
        value_on = cleaned['value_on']
        earliest_on = self.term.matures_on
        selected_forecast = cleaned.get('forecast')
        if selected_forecast is not None:
            earliest_on = min(earliest_on, selected_forecast.payout_on)
        if (
            destination
            == DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
            and account is None
        ):
            self.add_error(
                'destination_account',
                _('Выберите собственный счёт для возврата вклада.'),
            )
        if (
            destination
            != (DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT)
            and account is not None
        ):
            self.add_error(
                'destination_account',
                _('Для внешнего возврата счёт не указывается.'),
            )
        if (
            principal is not None
            and principal != self.term.deposit.account.balance
        ):
            self.add_error(
                'principal',
                _('Возвращаемое тело должно совпадать с остатком вклада.'),
            )
        self._derive_net(cleaned)
        for field_name, actual_on in (
            ('posting_on', posting_on),
            ('value_on', value_on),
        ):
            if actual_on is not None and actual_on < earliest_on:
                self.add_error(
                    field_name,
                    _('Дата закрытия не может быть раньше окончания срока.'),
                )
        return cleaned

    def _derive_net(self, cleaned: dict[str, Any]) -> bool:
        gross = cleaned.get('gross')
        withholding = cleaned.get('withholding')
        if withholding is None:
            withholding = Decimal()
            cleaned['withholding'] = withholding
        if not isinstance(gross, Decimal) or not isinstance(
            withholding,
            Decimal,
        ):
            return False
        if withholding > gross:
            self.add_error(
                'withholding',
                _('Удержание не может быть больше полученных процентов.'),
            )
            return False
        cleaned['net'] = gross - withholding
        return True


class ForecastEarlyClosureForm(forms.Form):
    closure_on = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата досрочного закрытия'),
    )

    def __init__(
        self,
        *args: Any,
        term: DepositTerm,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.term = term
        self.initial.setdefault('closure_on', timezone.localdate())

    def clean_closure_on(self) -> date:
        closure_on = cast('date', self.cleaned_data['closure_on'])
        if not self.term.opened_on <= closure_on < self.term.matures_on:
            raise ValidationError(
                _('Дата досрочного закрытия должна попадать в срок вклада.'),
            )
        return closure_on


class CloseDepositEarlyForm(CloseMaturedDepositForm):
    prior_interest_adjustment = forms.DecimalField(
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        initial=Decimal(),
        label=_('Корректировка ранее выплаченных процентов'),
        help_text=_('Возврат банку указывается отрицательной суммой.'),
    )
    closure_reason = forms.CharField(
        max_length=constants.TWO_HUNDRED_FIFTY,
        widget=forms.Textarea(attrs={'rows': 2}),
        label=_('Причина досрочного закрытия'),
    )

    def __init__(
        self,
        *args: Any,
        term: DepositTerm,
        user: 'User',
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, term=term, user=user, **kwargs)
        self.fields.pop('forecast')

    def clean(self) -> dict[str, Any] | None:
        cleaned = forms.Form.clean(self)
        if cleaned is None:
            return cleaned
        destination = cleaned.get('destination')
        account = cleaned.get('destination_account')
        principal = cleaned.get('principal')
        posting_on = cleaned.get('posting_on')
        cleaned['value_on'] = cleaned.get('value_on') or posting_on
        value_on = cleaned['value_on']
        if (
            destination
            == DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
            and account is None
        ):
            self.add_error(
                'destination_account',
                _('Выберите собственный счёт для возврата вклада.'),
            )
        if (
            destination
            != DepositCapitalizationEvent.Destination.INTERNAL_ACCOUNT
            and account is not None
        ):
            self.add_error(
                'destination_account',
                _('Для внешнего возврата счёт не указывается.'),
            )
        if (
            principal is not None
            and principal != self.term.deposit.account.balance
        ):
            self.add_error(
                'principal',
                _('Возвращаемое тело должно совпадать с остатком вклада.'),
            )
        self._derive_net(cleaned)
        for field_name, actual_on in (
            ('posting_on', posting_on),
            ('value_on', value_on),
        ):
            if actual_on is not None and not (
                self.term.opened_on <= actual_on < self.term.matures_on
            ):
                self.add_error(
                    field_name,
                    _(
                        'Дата досрочного закрытия должна попадать '
                        'в срок вклада.',
                    ),
                )
        return cleaned


class CorrectForecastAmountForm(forms.Form):
    amount = forms.DecimalField(
        min_value=Decimal(),
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=_('Сумма ожидаемой выплаты'),
        help_text=_(
            'Укажите сумму, которую банк рассчитал сам, если она '
            'отличается от прогноза. Изменение сохранится в графике.',
        ),
    )


class CorrectPayoutScheduleForm(forms.Form):
    """Correct an already-existing term's payout schedule in place.

    Offers the same full set of choices as at deposit creation (see
    CreateDepositForm), without narrowing — including CUSTOM/EXTERNAL —
    so the correction can describe any real bank condition (ADR-0008).
    """

    payout_schedule_kind = forms.ChoiceField(
        choices=DepositTerm.PayoutScheduleKind.choices,
        label=_('Расписание выплат'),
    )
    interest_payout_destination = forms.ChoiceField(
        choices=DepositTerm.PayoutDestination.choices,
        label=_('Обычный способ выплаты процентов'),
    )
    interest_accrual_starts_on = forms.DateField(
        required=False,
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата начала начисления процентов'),
        help_text=_(
            'Укажите, если банк начал начислять проценты позже даты открытия. '
            'Если оставить пустым, используется дата открытия.',
        ),
    )

    def __init__(
        self,
        *args: Any,
        term: DepositTerm,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.term = term
        self.initial.setdefault(
            'payout_schedule_kind',
            term.payout_schedule_kind,
        )
        self.initial.setdefault(
            'interest_payout_destination',
            term.interest_payout_destination,
        )
        self.initial.setdefault(
            'interest_accrual_starts_on',
            term.interest_accrual_starts_on,
        )

    def clean_interest_accrual_starts_on(self) -> date | None:
        value = cast(
            'date | None',
            self.cleaned_data.get('interest_accrual_starts_on'),
        )
        if value is not None and not (
            self.term.opened_on <= value < self.term.matures_on
        ):
            raise ValidationError(
                _(
                    'Дата начала начисления процентов должна быть не раньше '
                    'даты открытия и раньше даты окончания вклада.',
                ),
            )
        return value


class AddFloatingRatePeriodForm(forms.Form):
    starts_on = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата начала действия ставки'),
    )
    annual_rate = forms.DecimalField(
        min_value=constants.MIN_ANNUAL_RATE,
        max_digits=6,
        decimal_places=2,
        label=_('Новая годовая ставка, %'),
    )
    note = forms.CharField(
        max_length=constants.TWO_HUNDRED_FIFTY,
        label=_('Пояснение к изменению ставки'),
        help_text=_(
            'Например: «по договору с банком» или «КС ЦБ РФ + 2%». '
            'Без привязки к конкретному внешнему источнику.',
        ),
    )

    def clean_note(self) -> str:
        note = str(self.cleaned_data['note']).strip()
        if not note:
            raise ValidationError(
                _('Укажите пояснение к изменению ставки.'),
            )
        return note


class WithdrawDepositForm(forms.Form):
    destination_account = forms.ModelChoiceField(
        queryset=Account.objects.none(),
        label=_('Счёт зачисления'),
        help_text=_('На какой ваш счёт банк переведёт деньги.'),
    )
    amount = forms.DecimalField(
        min_value=Decimal('0.01'),
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        label=_('Сумма снятия'),
        help_text=_('Часть тела вклада, которую вы снимаете.'),
    )
    effective_on = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        widget=_deposit_date_widget(),
        label=_('Дата перевода'),
        help_text=_(
            'Дата, когда банк списал деньги со вклада. С этого дня проценты '
            'на снятую сумму не начисляются.',
        ),
    )
    exception_reason = forms.CharField(
        required=False,
        max_length=constants.TWO_HUNDRED_FIFTY,
        widget=forms.Textarea(attrs={'rows': 2}),
        label=_('Причина фактического исключения'),
        help_text=_(
            'Заполняйте, только если снятие нарушает условия вклада, '
            'но банк его всё равно разрешил.',
        ),
    )

    def __init__(
        self,
        *args: Any,
        user: 'User',
        currency: str,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        field = cast(
            'forms.ModelChoiceField[Account]',
            self.fields['destination_account'],
        )
        field.queryset = (
            Account.objects.available_for_operations()
            .filter(user=user, currency=currency)
            .exclude(type_account=constants.ACCOUNT_TYPE_DEPOSIT)
        )

    def clean_exception_reason(self) -> str:
        return str(self.cleaned_data['exception_reason']).strip()

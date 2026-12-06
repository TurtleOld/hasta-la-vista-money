"""Loan forms module.

This module provides forms for loan management including loan creation
and payment forms.
"""

from datetime import date, datetime, time
from typing import Any, ClassVar

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import QuerySet
from django.forms import (
    ChoiceField,
    DateField,
    DateInput,
    DateTimeField,
    DateTimeInput,
    IntegerField,
    ModelChoiceField,
    ModelForm,
    NumberInput,
)
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.decimal_fields import DecimalField, DecimalInput
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.loan.models import Loan, PaymentMakeLoan
from hasta_la_vista_money.users.models import User


def _decimal_input_attrs(model_field: Any) -> dict[str, Any]:
    """Mirror model field limits as data attributes for the JS preview."""
    attrs: dict[str, Any] = {}
    if isinstance(model_field, models.DecimalField):
        attrs['data-max-digits'] = model_field.max_digits
        attrs['data-decimal-places'] = model_field.decimal_places
    for validator in model_field.validators:
        if isinstance(validator, MinValueValidator):
            attrs['data-min'] = validator.limit_value
        elif isinstance(validator, MaxValueValidator):
            attrs['data-max'] = validator.limit_value
    return attrs


class LoanForm(ModelForm[Loan]):
    date = DateField(
        label=_('Дата'),
        widget=DateInput(
            format=constants.HTML5_DATE_INPUT_FORMAT,
            attrs={
                'type': 'date',
                'class': 'loan-form-datetime',
                'data-flatpickr': 'true',
                'data-flatpickr-mode': 'date',
                'placeholder': _('ДД.ММ.ГГГГ'),
            },
        ),
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        help_text=_('Укажите дату начала кредита (без времени)'),
    )

    type_loan = ChoiceField(
        choices=Loan.TYPE_LOAN,
        label=_('Тип кредита'),
        help_text=_('Выберите тип кредита из доступных вариантов. '),
    )

    loan_amount = DecimalField(
        label=_('Сумма кредита'),
        help_text=_('Введите сумму кредита в рублях'),
    )

    annual_interest_rate = DecimalField(
        label=_('Годовая ставка в %'),
        help_text=_('Введите годовую процентную ставку по кредиту'),
    )

    period_loan = IntegerField(
        label=_('Срок кредита в месяцах'),
        help_text=_('Укажите срок кредита в месяцах'),
    )

    class Meta:
        model = Loan
        fields: ClassVar[list[str]] = [
            'date',
            'type_loan',
            'loan_amount',
            'annual_interest_rate',
            'period_loan',
        ]
        widgets: ClassVar[dict[str, Any]] = {}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize form fields.

        Args:
            *args: Positional arguments.
            **kwargs: Keyword arguments. 'user' is extracted and used
                to filter querysets.
        """
        self.request_user = kwargs.pop('user', None)
        super().__init__(*args, **kwargs)

        input_classes = 'loan-form-input'
        select_classes = 'loan-form-select'

        self.fields['type_loan'].widget.attrs.update(
            {'class': select_classes},
        )
        self.fields['loan_amount'].widget = DecimalInput(
            attrs={
                'class': input_classes,
                **_decimal_input_attrs(Loan._meta.get_field('loan_amount')),
            },
        )
        self.fields['annual_interest_rate'].widget = DecimalInput(
            attrs={
                'class': input_classes,
                **_decimal_input_attrs(
                    Loan._meta.get_field('annual_interest_rate'),
                ),
            },
        )
        self.fields['period_loan'].widget = NumberInput(
            attrs={'class': input_classes, 'step': '1'},
        )

    def save(self, commit: bool = True) -> Loan:
        cd = self.cleaned_data
        form = super().save(commit=False)
        loan_amount = cd.get('loan_amount')
        loan_date = cd.get('date')
        if loan_amount is None:
            raise ValueError('loan_amount is required')
        if loan_date is None:
            raise ValueError('date is required')

        if isinstance(loan_date, date):
            # The UI collects only a calendar date; persist midnight
            # in the current timezone for DateTimeField compatibility.
            form.date = timezone.make_aware(
                datetime.combine(loan_date, time.min),
            )
        form.user = self.request_user
        if commit:
            form.save()
        return form


class PaymentMakeLoanForm(ModelForm[PaymentMakeLoan]):
    date = DateTimeField(
        label=_('Дата платежа'),
        widget=DateTimeInput(
            format=constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            attrs={
                'type': 'datetime-local',
                'class': 'loan-form-datetime',
                'data-flatpickr': 'true',
                'data-flatpickr-mode': 'datetime',
            },
        ),
        input_formats=list(constants.HTML5_DATETIME_LOCAL_INPUT_FORMATS),
        help_text=_('Укажите дату платежа'),
    )

    account = ModelChoiceField(
        queryset=Account.objects.all(),
        required=False,
        empty_label=_('Внешний источник'),
        label=_('Счёт списания'),
        help_text=_('Выберите счёт для списания или внешний источник'),
    )

    loan = ModelChoiceField(
        queryset=Loan.objects.all(),
        label=_('Кредит'),
        help_text=_('Выберите кредит для погашения'),
    )

    amount = DecimalField(
        label=_('Сумма платежа'),
        help_text=_('Введите сумму платежа'),
    )

    def __init__(
        self,
        user: User,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        """
        Исключаем из выборки счетов все счета кредитов.

        :param user:
        """
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields['account'].queryset = self.get_account_queryset()  # type: ignore[attr-defined]
        self.fields['loan'].queryset = Loan.objects.filter(user=user)  # type: ignore[attr-defined]
        if not self.is_bound:
            self.fields['date'].initial = timezone.now()

        input_classes = 'loan-form-input'
        select_classes = 'loan-form-select'

        self.fields['account'].widget.attrs.update({'class': select_classes})
        self.fields['loan'].widget.attrs.update({'class': select_classes})
        self.fields['amount'].widget = DecimalInput(
            attrs={'class': input_classes},
        )

    def get_account_queryset(self) -> QuerySet[Account]:
        accounts = Account.objects.available_for_regular_operations().filter(
            user=self.user,
        )

        loan = Loan.objects.filter(user=self.user).values_list(
            'account',
            flat=True,
        )
        return accounts.exclude(id__in=loan)

    class Meta:
        model = PaymentMakeLoan
        fields: ClassVar[list[str]] = [
            'date',
            'account',
            'loan',
            'amount',
        ]
        widgets: ClassVar[dict[str, Any]] = {}

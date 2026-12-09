"""Forms of the recurring screen.

The category is chosen from two selects, one per operation type, and only
the matching one is used: a plain select cannot drop the categories of the
other type without scripts, and the wrong pick must still be rejected on
the server.
"""

from datetime import date
from typing import TYPE_CHECKING, Any, ClassVar, cast

from django import forms
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.decimal_fields import DecimalField
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.recurring.models import (
    FrequencyUnit,
    RecurringOperation,
    RollRule,
    StopRule,
)
from hasta_la_vista_money.transactions.models import Category, TransactionType

if TYPE_CHECKING:
    from hasta_la_vista_money.users.models import User

INPUT_CLASS = 'recurring-input'
TYPE_CHOICES = (
    (TransactionType.EXPENSE, _('Расход')),
    (TransactionType.INCOME, _('Доход')),
)


def _date_widget(label: str = 'ДД.ММ.ГГГГ') -> forms.DateInput:
    """Russian date entry, opened as a calendar by the shared bundle.

    ``data-flatpickr-disable-mobile`` keeps the дд.мм.гггг format on phones
    instead of falling back to the native, locale-dependent picker.
    """
    return forms.DateInput(
        format=constants.HTML5_DATE_INPUT_VALUE_FORMAT,
        attrs={
            'type': 'date',
            'lang': 'ru-RU',
            'data-flatpickr': 'true',
            'data-flatpickr-mode': 'date',
            'data-flatpickr-disable-mobile': 'true',
            'placeholder': label,
            'class': INPUT_CLASS,
        },
    )


def _category_field() -> forms.ModelChoiceField[Category]:
    return forms.ModelChoiceField(
        queryset=Category.objects.none(),
        required=False,
        label=_('Категория'),
        empty_label=_('Выберите категорию'),
        widget=forms.Select(attrs={'class': INPUT_CLASS}),
    )


def clean_stop_rule(
    form: forms.BaseForm,
    cleaned: dict[str, Any],
) -> dict[str, Any]:
    """Validate the stop rule and keep only the field it actually uses.

    Both the create form and the schedule preview run this, so the dates a
    preview shows and the dates a saved schedule plans follow one rule: a
    stop that cannot be honoured is an error, never a silently endless
    schedule.

    The field the chosen rule does not use is forgotten here — its value
    and any error the field itself raised. A user who types ``0`` into the
    repetitions and then switches back to a never-ending schedule changed
    his mind; a value he can no longer see must not decide whether the
    form is valid.

    The first date is read from the saved schedule when the form edits one
    instead of asking for it, so a stop date is still checked against the
    date the schedule really starts on.
    """
    stop_rule = cleaned.get('stop_rule')
    start_date = cleaned.get('start_date')
    if start_date is None:
        start_date = getattr(
            getattr(form, 'instance', None),
            'start_date',
            None,
        )
    if stop_rule != StopRule.UNTIL_DATE:
        form.errors.pop('stop_date', None)
        cleaned['stop_date'] = None
    if stop_rule != StopRule.AFTER_COUNT:
        form.errors.pop('repeat_count', None)
        cleaned['repeat_count'] = None
    if stop_rule == StopRule.UNTIL_DATE:
        stop_date = cleaned.get('stop_date')
        if stop_date is None:
            form.add_error('stop_date', _('Укажите дату остановки.'))
        elif start_date is not None and stop_date < start_date:
            form.add_error(
                'stop_date',
                _('Дата остановки раньше первой плановой даты.'),
            )
    elif (
        stop_rule == StopRule.AFTER_COUNT
        and cleaned.get('repeat_count') is None
    ):
        form.add_error('repeat_count', _('Укажите число повторений.'))
    return cleaned


class RecurringOperationForm(forms.ModelForm[RecurringOperation]):
    """One schedule, as the user describes it.

    The form never touches an account balance, and it refuses a category
    whose type does not match the operation's own.
    """

    CATEGORY_FIELDS: ClassVar[dict[str, str]] = {
        TransactionType.EXPENSE: constants.RECURRING_CATEGORY_EXPENSE_FIELD,
        TransactionType.INCOME: constants.RECURRING_CATEGORY_INCOME_FIELD,
    }

    type = forms.ChoiceField(
        choices=TYPE_CHOICES,
        initial=TransactionType.EXPENSE,
        label=_('Тип'),
        widget=forms.RadioSelect(attrs={'class': 'recurring-choice'}),
    )
    expense_category = _category_field()
    income_category = _category_field()
    category = forms.ModelChoiceField(
        queryset=Category.objects.none(),
        required=False,
        widget=forms.HiddenInput(),
    )
    amount = DecimalField(
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        min_value=constants.MIN_MONEY_AMOUNT,
        label=_('Примерная сумма'),
        help_text=_('Для ЖКХ и связи укажите примерную сумму'),
        widget=forms.TextInput(
            attrs={
                'class': INPUT_CLASS,
                'inputmode': 'decimal',
                'placeholder': '0,00',
            },
        ),
    )
    start_date = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        label=_('Дата первого списания или поступления'),
        widget=_date_widget(),
    )
    interval = forms.IntegerField(
        min_value=constants.RECURRING_INTERVAL_MIN,
        initial=constants.ONE,
        label=_('Шаг повторения'),
        widget=forms.NumberInput(
            attrs={'class': INPUT_CLASS, 'min': 1, 'step': 1},
        ),
    )
    frequency_unit = forms.ChoiceField(
        choices=FrequencyUnit.choices,
        initial=FrequencyUnit.MONTHS,
        label=_('Единица повторения'),
        widget=forms.Select(attrs={'class': INPUT_CLASS}),
    )
    roll_rule = forms.ChoiceField(
        choices=RollRule.choices,
        initial=RollRule.NONE,
        label=_('Если дата попадает на выходной или праздник'),
        widget=forms.RadioSelect(attrs={'class': 'recurring-choice'}),
    )
    stop_rule = forms.ChoiceField(
        choices=StopRule.choices,
        initial=StopRule.NEVER,
        label=_('Условие остановки'),
        widget=forms.RadioSelect(attrs={'class': 'recurring-choice'}),
    )
    stop_date = forms.DateField(
        required=False,
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        label=_('До даты'),
        widget=_date_widget(),
    )
    repeat_count = forms.IntegerField(
        required=False,
        min_value=constants.RECURRING_INTERVAL_MIN,
        label=_('Число повторений'),
        # A text widget, not a number one: Django copies ``min_value`` into
        # a number input's ``min`` attribute, and a hidden control the
        # browser considers invalid blocks the whole submit without being
        # focusable. The bound lives on the server, the keyboard hint in
        # ``inputmode``.
        widget=forms.TextInput(
            attrs={'class': INPUT_CLASS, 'inputmode': 'numeric'},
        ),
    )
    comment = forms.CharField(
        required=False,
        max_length=constants.TWO_HUNDRED_FIFTY,
        label=_('Комментарий'),
        widget=forms.Textarea(
            attrs={
                'class': INPUT_CLASS,
                'rows': 2,
                'placeholder': _('Необязательно'),
            },
        ),
    )

    class Meta:
        model = RecurringOperation
        fields: ClassVar[list[str]] = [
            'name',
            'type',
            'amount',
            'account',
            'category',
            'comment',
            'start_date',
            'interval',
            'frequency_unit',
            'roll_rule',
            'stop_rule',
            'stop_date',
            'repeat_count',
        ]
        widgets: ClassVar[dict[str, Any]] = {
            'name': forms.TextInput(
                attrs={
                    'class': INPUT_CLASS,
                    'placeholder': _('Например, Интернет'),
                },
            ),
            'account': forms.Select(attrs={'class': INPUT_CLASS}),
        }
        labels: ClassVar[dict[str, Any]] = {
            'name': _('Название'),
            'account': _('Счёт'),
        }

    def __init__(
        self,
        *args: Any,
        user: 'User',
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.user = user
        fields = cast('dict[str, Any]', self.fields)
        fields[
            'account'
        ].queryset = Account.objects.available_for_regular_operations().filter(
            user=user,
        )
        categories = Category.objects.filter(user=user).order_by('name')
        fields['expense_category'].queryset = categories.filter(
            type=TransactionType.EXPENSE,
        )
        fields['income_category'].queryset = categories.filter(
            type=TransactionType.INCOME,
        )
        if not self.is_bound:
            fields['start_date'].initial = timezone.localdate()

    def clean(self) -> dict[str, Any]:
        cleaned = clean_stop_rule(self, super().clean() or {})
        operation_type = cleaned.get('type') or self.instance.type
        field_name = self.CATEGORY_FIELDS.get(str(operation_type))
        if field_name is None:
            return cleaned
        category = cleaned.get(field_name)
        if category is None:
            self.add_error(
                field_name,
                _('Выберите категорию операции.'),
            )
            return cleaned
        if category.type != operation_type:
            self.add_error(
                field_name,
                _('Категория не соответствует типу операции.'),
            )
            return cleaned
        cleaned['category'] = category
        return cleaned

    def clean_account(self) -> Account:
        """Refuse an account the archive hides from new movements."""
        account = cast('Account', self.cleaned_data['account'])
        if account.is_archived:
            raise forms.ValidationError(
                constants.RECURRING_ARCHIVED_ACCOUNT_MESSAGE,
            )
        return account


class RecurringOperationEditForm(RecurringOperationForm):
    """The saved rule, with the terms that anchor it left untouched.

    The type and the first date are not edited here: the type decides what
    the schedule means, and the first date anchors both the day of the
    month and the repetition counter. A new first date is asked for on
    resume instead.
    """

    def __init__(self, *args: Any, user: 'User', **kwargs: Any) -> None:
        super().__init__(*args, user=user, **kwargs)
        fields = cast('dict[str, Any]', self.fields)
        fields.pop('type', None)
        fields.pop('start_date', None)
        self.archived_account = self._current_archived_account(fields)
        self._preselect_the_saved_category()

    def _preselect_the_saved_category(self) -> None:
        """Show the category the schedule already uses, not an empty select.

        The two selects follow the type, which is not edited here, so the
        one that belongs to the saved type is the one the user sees.
        """
        field_name = self.CATEGORY_FIELDS.get(self.instance.type)
        if field_name is None or self.is_bound:
            return
        self.initial[field_name] = self.instance.category_id

    def _current_archived_account(
        self,
        fields: dict[str, Any],
    ) -> 'Account | None':
        """Offer the saved account even when the archive hid it.

        Without it the select would silently show another account as the
        current one; the warning and the refusal belong to the user.
        """
        if not self.instance.pk:
            return None
        account = self.instance.account
        if not account.is_archived:
            return None
        fields['account'].queryset = (
            Account.objects.filter(pk=account.pk) | fields['account'].queryset
        )
        return account


class RecurringResumeForm(forms.Form):
    """The date a paused schedule continues from."""

    next_date = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        label=_('Дата следующего исполнения'),
        widget=_date_widget(),
    )

    def __init__(self, *args: Any, today: date, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.today = today
        if not self.is_bound:
            self.initial['next_date'] = today

    def clean_next_date(self) -> date:
        next_date = cast('date', self.cleaned_data['next_date'])
        if next_date < self.today:
            raise forms.ValidationError(
                _('Дата следующего исполнения не может быть в прошлом.'),
            )
        return next_date


class SchedulePreviewForm(forms.Form):
    """The schedule part of the create form, read on its own.

    It is filled from the same inputs the main form uses, so what the
    preview shows and what the saved schedule plans cannot drift apart.
    """

    start_date = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        label=_('Дата первого списания или поступления'),
        widget=_date_widget(),
    )
    interval = forms.IntegerField(
        min_value=constants.RECURRING_INTERVAL_MIN,
        initial=constants.ONE,
    )
    frequency_unit = forms.ChoiceField(
        choices=FrequencyUnit.choices,
        initial=FrequencyUnit.MONTHS,
    )
    roll_rule = forms.ChoiceField(
        choices=RollRule.choices,
        initial=RollRule.NONE,
    )
    stop_rule = forms.ChoiceField(
        choices=StopRule.choices,
        initial=StopRule.NEVER,
    )
    stop_date = forms.DateField(
        required=False,
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
    )
    repeat_count = forms.IntegerField(
        required=False,
        min_value=constants.RECURRING_INTERVAL_MIN,
    )

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        return clean_stop_rule(self, cleaned)


__all__ = [
    'RecurringOperationEditForm',
    'RecurringOperationForm',
    'RecurringResumeForm',
    'SchedulePreviewForm',
    'clean_stop_rule',
]

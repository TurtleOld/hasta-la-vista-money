"""Forms of the recurring screen.

The category is chosen from two selects, one per operation type, and only
the matching one is used: a plain select cannot drop the categories of the
other type without scripts, and the wrong pick must still be rejected on
the server.
"""

from datetime import date
from typing import TYPE_CHECKING, Any, ClassVar, cast

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.core.decimal_fields import DecimalField
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.recurring.models import (
    FrequencyUnit,
    PlannedOperation,
    RecurringOperation,
    RollRule,
    StopRule,
)
from hasta_la_vista_money.recurring.types import MovementCandidates
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)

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
        # Archived accounts stay in the queryset on purpose: dropping
        # them there answers a posted archived account with a generic
        # "not a valid choice" instead of saying it is archived.
        fields['account'].queryset = Account.objects.filter(
            user=user,
        ).exclude(type_account=constants.ACCOUNT_TYPE_DEPOSIT)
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
        self._refuse_income_on_a_credit_account(cleaned, operation_type)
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

    def _refuse_income_on_a_credit_account(
        self,
        cleaned: dict[str, Any],
        operation_type: object,
    ) -> None:
        """A credit account is paid down, never filled up by a schedule."""
        account = cleaned.get('account')
        if (
            operation_type == TransactionType.INCOME
            and account is not None
            and account.type_account in constants.CREDIT_ACCOUNT_TYPES
        ):
            self.add_error('account', constants.CREDIT_CARD_INCOME_BAN)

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


class PlannedOperationConfirmForm(forms.Form):
    """The compact confirmation of one planned date.

    Everything the movement will carry is prefilled from the schedule and
    stays editable: a fixed subscription is confirmed as it is, a utility
    bill is corrected on the spot. An archived account is refused by name,
    not silently dropped from the list, and so is an account in another
    currency: the date and its movement must stay in one currency for the
    link to mean anything.
    """

    amount = DecimalField(
        max_digits=constants.TWENTY,
        decimal_places=constants.TWO,
        min_value=constants.MIN_MONEY_AMOUNT,
        label=_('Сумма'),
        widget=forms.TextInput(
            attrs={
                'class': INPUT_CLASS,
                'inputmode': 'decimal',
                'placeholder': '0,00',
            },
        ),
    )
    date = forms.DateField(
        input_formats=list(constants.HTML5_DATE_INPUT_FORMATS),
        label=_('Дата'),
        widget=_date_widget(),
    )
    account = forms.ModelChoiceField(
        queryset=Account.objects.none(),
        label=_('Счёт'),
        empty_label=_('Выберите счёт'),
        widget=forms.Select(attrs={'class': INPUT_CLASS}),
    )
    category = forms.ModelChoiceField(
        queryset=Category.objects.none(),
        label=_('Категория'),
        empty_label=_('Выберите категорию'),
        widget=forms.Select(attrs={'class': INPUT_CLASS}),
    )
    description = forms.CharField(
        required=False,
        max_length=constants.TWO_HUNDRED_FIFTY,
        label=_('Описание'),
        widget=forms.TextInput(attrs={'class': INPUT_CLASS}),
    )

    def __init__(
        self,
        *args: Any,
        user: 'User',
        planned: PlannedOperation,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.user = user
        self.planned = planned
        recurring = planned.recurring
        fields = cast('dict[str, Any]', self.fields)
        # Archived accounts stay in the queryset on purpose: dropping
        # them there answers a posted archived account with a generic
        # "not a valid choice" instead of saying it is archived.
        fields['account'].queryset = Account.objects.filter(
            user=user,
        ).exclude(type_account=constants.ACCOUNT_TYPE_DEPOSIT)
        fields['category'].queryset = Category.objects.filter(
            user=user,
            type=recurring.type,
        ).order_by('name')
        if self.is_bound:
            return
        fields['amount'].initial = planned.amount
        fields['date'].initial = timezone.localdate()
        # The date holds what it was planned with: a schedule that moved to
        # another account or category since then must not rewrite it. An
        # account the confirmation would refuse — archived, or in another
        # currency — is never offered, not even as a prefill: the empty
        # choice says the user has to pick one.
        account = planned.usable_account
        fields['account'].initial = account.pk if account is not None else None
        fields['category'].initial = (
            planned.category_id or recurring.category_id
        )
        fields['description'].initial = recurring.name

    def clean_account(self) -> Account:
        account = cast('Account', self.cleaned_data['account'])
        if account.is_archived:
            raise ValidationError(
                _(
                    'Счёт в архиве. Выберите действующий счёт, '
                    'чтобы провести плановую операцию.',
                ),
                code='archived_account',
            )
        if account.currency != self.planned.snapshot_currency:
            raise ValidationError(
                _(
                    'Валюта счёта не совпадает с валютой плановой операции.',
                ),
                code='currency_mismatch',
            )
        return account

    def clean_category(self) -> Category:
        category = cast('Category', self.cleaned_data['category'])
        if category.type != self.planned.recurring.type:
            raise ValidationError(
                _('Категория не соответствует типу операции.'),
            )
        return category

    def as_action_values(self) -> dict[str, Any]:
        """The values the action service confirms the date with."""
        return {
            'amount': self.cleaned_data['amount'],
            'date': self.cleaned_data['date'],
            'account': self.cleaned_data['account'],
            'category': self.cleaned_data['category'],
            'description': self.cleaned_data.get('description') or '',
        }


MONEY_GROUP_SEPARATOR = '\u00a0'
MONEY_DECIMAL_SEPARATOR = ','
CANDIDATE_LABEL_SEPARATOR = ' \u00b7 '
EXPENSE_SIGN = '\u2212'


def movement_local_day(movement: Transaction) -> date:
    """The day a movement belongs to, in the timezone the user reads.

    A movement is stored in UTC, and the search matches its day the same
    way, so the label has to name that same day: otherwise a movement at
    22:30 UTC is labelled with one date and found by the next.
    """
    if timezone.is_naive(movement.date):
        return movement.date.date()
    return timezone.localdate(movement.date)


def candidate_label(movement: Transaction) -> str:
    """One movement as the linking dialog names it.

    Date, the amount that moved and in which currency, the account, the
    category and the description when it has one: enough for two movements
    of the same category to be told apart at a glance.
    """
    sign = '+' if movement.type == TransactionType.INCOME else EXPENSE_SIGN
    amount = f'{movement.amount:,.2f}'.replace(',', MONEY_GROUP_SEPARATOR)
    amount = amount.replace('.', MONEY_DECIMAL_SEPARATOR)
    slots = [
        movement_local_day(movement).strftime(constants.STATEMENT_DATE_FORMAT),
        f'{sign}{amount}{MONEY_GROUP_SEPARATOR}{movement.account.currency}',
        movement.account.name_account,
        movement.category.name,
    ]
    if movement.description:
        slots.append(movement.description)
    return CANDIDATE_LABEL_SEPARATOR.join(slots)


class TransactionCandidateField(forms.ModelChoiceField[Transaction]):
    """A choice of movements printed as :func:`candidate_label`."""

    def label_from_instance(self, obj: Transaction) -> str:
        return candidate_label(obj)


class PlannedOperationLinkForm(forms.Form):
    """Pick the movement that closes a waiting planned date.

    This form renders the dialog; the pick itself is judged by the action
    service under a lock, so a movement that never fitted into the visible
    page of the list may still be linked by its id.
    """

    transaction = TransactionCandidateField(
        queryset=Transaction.objects.none(),
        label=_('Операция'),
        empty_label=_('Выберите операцию'),
        widget=forms.Select(attrs={'class': INPUT_CLASS}),
    )

    def __init__(
        self,
        *args: Any,
        user: 'User',
        candidates: MovementCandidates,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.user = user
        self.candidates = candidates
        fields = cast('dict[str, Any]', self.fields)
        # The page arrives already filtered and paginated; the field holds
        # the members of that page by key, because a sliced queryset can no
        # longer be looked up by primary key.
        fields['transaction'].queryset = (
            Transaction.objects.filter(
                pk__in=[movement.pk for movement in candidates.movements],
            )
            .select_related('account', 'category')
            .order_by('-date', '-pk')
        )


__all__ = [
    'PlannedOperationConfirmForm',
    'PlannedOperationLinkForm',
    'RecurringOperationEditForm',
    'RecurringOperationForm',
    'RecurringResumeForm',
    'SchedulePreviewForm',
    'TransactionCandidateField',
    'candidate_label',
    'clean_stop_rule',
    'movement_local_day',
]

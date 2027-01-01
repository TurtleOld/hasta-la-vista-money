"""Forms for the unified transactions app."""

from datetime import datetime
from typing import Any, ClassVar, cast
from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.db.models import QuerySet
from django.forms import (
    CharField,
    DateTimeField,
    DateTimeInput,
    HiddenInput,
    ModelChoiceField,
    ModelForm,
)
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.services.category_tree import (
    category_parent_error_kind,
)
from hasta_la_vista_money.core.decimal_fields import DecimalField
from hasta_la_vista_money.core.ids import positive_int
from hasta_la_vista_money.custom_mixin import (
    CategoryChoicesConfigurerMixin,
    CategoryChoicesMixin,
    FormQuerysetsMixin,
    get_category_choices,
)
from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.transactions.models import (
    Category,
    Transaction,
    TransactionType,
)

FORM_CONTROL_CLASS = (
    'w-full rounded-xl border border-gray-300 bg-white px-3 py-2 text-sm '
    'text-gray-900 shadow-sm transition-colors duration-200 '
    'placeholder:text-gray-400 focus:border-green-500 focus:outline-none '
    'focus:ring-0 dark:border-gray-600 '
    'dark:bg-gray-700 dark:text-white dark:placeholder:text-gray-400'
)


class TransactionForm(
    CategoryChoicesConfigurerMixin,
    FormQuerysetsMixin,
    ModelForm[Transaction],
):
    """Unified form for creating and updating transactions.

    The ``type`` field is hidden by default; views set its initial value
    based on whether the user is adding an income or an expense. Form
    validation guarantees that the chosen category's type matches the
    transaction type, and rejects expenses that exceed the account balance.
    """

    type = CharField(widget=HiddenInput(), required=True)
    category = ModelChoiceField(
        queryset=Category.objects.none(),
        label=_('Категория'),
        help_text=_('Выберите категорию операции'),
    )
    account = ModelChoiceField(
        queryset=Account.objects.none(),
        label=_('Счёт'),
        help_text=_('Выберите счёт операции'),
    )
    date = DateTimeField(
        label=_('Дата и время'),
        widget=DateTimeInput(
            format=constants.HTML5_DATETIME_LOCAL_INPUT_FORMAT,
            attrs={
                'type': 'datetime-local',
                'class': FORM_CONTROL_CLASS,
                'data-flatpickr': 'true',
                'data-flatpickr-mode': 'datetime',
                'placeholder': _('ДД.ММ.ГГГГ ЧЧ:ММ'),
            },
        ),
        input_formats=list(constants.HTML5_DATETIME_LOCAL_INPUT_FORMATS),
        help_text=_('Укажите дату и время операции'),
    )
    amount = DecimalField(
        label=_('Сумма'),
        help_text=_('Введите сумму'),
    )

    field = 'category'

    def __init__(
        self,
        *args: Any,
        category_queryset: QuerySet[Category] | None = None,
        account_queryset: QuerySet[Account] | None = None,
        build_category_choices: bool = True,
        **kwargs: Any,
    ) -> None:
        if category_queryset is not None:
            # System categories are only used by dedicated scenarios.
            category_queryset = category_queryset.filter(system_kind='')
        super().__init__(
            *args,
            category_queryset=category_queryset,
            account_queryset=account_queryset,
            **kwargs,
        )
        if build_category_choices:
            category_field = cast(
                'ModelChoiceField[Category]',
                self.fields['category'],
            )
            choices: list[tuple[Any, str]] = [('', '---------')]
            if category_field.queryset is not None:
                choices.extend(
                    get_category_choices(
                        category_field.queryset,
                        max_level=3,
                    ),
                )
            self.configure_category_choices(choices)
        self.credit_card_transfer_url: str | None = None

    def clean_date(self) -> datetime:
        """Make naive ``date`` values timezone-aware."""
        date_value = self.cleaned_data.get('date')
        if not isinstance(date_value, datetime):
            raise ValidationError(_('Укажите корректную дату и время'))
        if timezone.is_naive(date_value):
            return timezone.make_aware(date_value)
        return date_value

    def clean(self) -> dict[str, Any]:
        """Enforce type/category consistency and balance check for expenses."""
        cleaned_data = super().clean()
        if not cleaned_data:
            return {}

        type_value = cleaned_data.get('type')
        category = cleaned_data.get('category')
        amount = cleaned_data.get('amount')
        account_form = cleaned_data.get('account')

        if category and type_value and category.type != type_value:
            raise ValidationError(
                {
                    'category': _(
                        'Тип категории не совпадает с типом операции',
                    ),
                },
            )

        if (
            type_value == TransactionType.INCOME
            and account_form is not None
            and account_form.type_account in constants.CREDIT_ACCOUNT_TYPES
        ):
            params: dict[str, Any] = {'to_account': account_form.pk}
            if amount:
                params['amount'] = str(amount)
            self.credit_card_transfer_url = (
                f'{reverse("finance_account:transfer_money")}?'
                f'{urlencode(params)}'
            )
            self.add_error('account', constants.CREDIT_CARD_INCOME_BAN)

        if (
            type_value == TransactionType.EXPENSE
            and account_form
            and amount
            and category
        ):
            account = get_object_or_404(Account, pk=account_form.pk)
            available_balance = account.balance
            if (
                self.instance.pk
                and self.instance.type == TransactionType.EXPENSE
                and self.instance.account_id == account.pk
            ):
                available_balance += self.instance.amount
            if amount > available_balance:
                self.add_error(
                    'account',
                    _(f'Недостаточно средств на счёте {account}'),
                )

        return cleaned_data

    class Meta:
        model = Transaction
        fields: ClassVar[list[str]] = [
            'type',
            'category',
            'account',
            'date',
            'amount',
        ]


def category_parent_error_message(error_kind: str) -> str:
    if error_kind == 'cycle':
        return str(
            _(
                'Категория не может быть родителем самой себе '
                'или своей подкатегории.',
            ),
        )
    if error_kind == 'depth':
        return str(
            _('Превышена максимальная глубина вложенности категорий.'),
        )
    if error_kind == 'system':
        return str(_('Системную категорию нельзя выбрать родительской.'))
    if error_kind == 'type':
        return str(_('Тип родительской категории не совпадает'))
    return str(_('Недопустимая родительская категория.'))


class CategoryForm(
    CategoryChoicesConfigurerMixin,
    CategoryChoicesMixin,
    ModelForm[Category],
):
    """Form for creating or updating a category of a fixed type.

    Views are expected to pre-populate the hidden ``type`` field so the
    user does not have to choose between income and expense categories in
    the UI.
    """

    type = CharField(widget=HiddenInput(), required=True)
    name = CharField(
        label=_('Название категории'),
        help_text=_('Введите название категории'),
    )
    parent_category = ModelChoiceField(
        queryset=Category.objects.none(),
        label=_('Родительская категория'),
        help_text=_('Выберите родительскую категорию'),
        empty_label=_('Нет родительской категории'),
        required=False,
    )

    field = 'parent_category'

    def __init__(
        self,
        *args: Any,
        category_queryset: QuerySet[Category] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, category_queryset=category_queryset, **kwargs)
        self._customize_invalid_choice()
        type_value: Any
        if self.instance.pk:
            type_value = self.instance.type
        else:
            type_value = (
                self.data.get('type')
                or self.initial.get('type')
                or getattr(self.instance, 'type', '')
            )
        if (
            type_value != TransactionType.EXPENSE
            or getattr(self.instance, 'system_kind', '') != ''
        ):
            self.fields.pop('is_mandatory', None)

    def _raw_parent_pk(self) -> int | None:
        if not self.is_bound or not self.data:
            return None
        raw_parent = self.data.get(self.add_prefix('parent_category'))
        if raw_parent is None:
            return None
        return positive_int(str(raw_parent))

    def _tree_scope(self) -> tuple[int, str] | None:
        instance = self.instance
        if instance.pk and instance.user_id is not None:
            return instance.user_id, instance.type
        raw_parent_pk = self._raw_parent_pk()
        if raw_parent_pk is None:
            return None
        parent = (
            Category.objects.filter(pk=raw_parent_pk)
            .values('user_id', 'type')
            .first()
        )
        if parent is None:
            return None
        return parent['user_id'], parent['type']

    def _parent_error_kind(self) -> str | None:
        scope = self._tree_scope()
        if scope is None:
            return None
        raw_parent_pk = self._raw_parent_pk()
        user_id, type_value = scope
        rows = list(
            Category.objects.filter(
                user_id=user_id,
                type=type_value,
            ).values_list('id', 'parent_category_id'),
        )
        if raw_parent_pk is not None and raw_parent_pk not in {
            category_id for category_id, _parent_id in rows
        }:
            return None
        return category_parent_error_kind(
            category_id=self.instance.pk,
            parent_id=raw_parent_pk,
            rows=rows,
            max_depth=constants.CATEGORY_TREE_MAX_DEPTH,
        )

    def _customize_invalid_choice(self) -> None:
        if self._raw_parent_pk() is None:
            return
        error_kind = self._parent_error_kind()
        if error_kind is None:
            return
        parent_field = self.fields['parent_category']
        parent_field.error_messages = {
            **parent_field.error_messages,
            'invalid_choice': category_parent_error_message(error_kind),
        }

    def clean(self) -> dict[str, Any]:
        """Validate parent type, protection, cycles and tree depth."""
        cleaned_data = super().clean() or {}
        parent = cleaned_data.get('parent_category')
        if parent is not None:
            if parent.system_kind:
                raise ValidationError(
                    {
                        'parent_category': category_parent_error_message(
                            'system',
                        ),
                    },
                )
            type_value = cleaned_data.get('type')
            if type_value and parent.type != type_value:
                raise ValidationError(
                    {
                        'parent_category': category_parent_error_message(
                            'type',
                        ),
                    },
                )
        error_kind = self._parent_error_kind()
        if error_kind is not None and (
            parent is not None or self._raw_parent_pk() is None
        ):
            raise ValidationError(
                {
                    'parent_category': category_parent_error_message(
                        error_kind,
                    ),
                },
            )
        return cleaned_data

    class Meta:
        model = Category
        fields: ClassVar[list[str]] = [
            'type',
            'name',
            'parent_category',
            'is_mandatory',
        ]

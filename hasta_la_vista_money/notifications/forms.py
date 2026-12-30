from typing import Any, ClassVar, Final

from django import forms
from django.utils.translation import gettext_lazy as _
from django_stubs_ext import StrOrPromise

from hasta_la_vista_money.finance_account.models import Account
from hasta_la_vista_money.notifications.models import (
    CASHFLOW_HORIZON_DAYS_MAX,
    CASHFLOW_HORIZON_DAYS_MIN,
    HOURS_IN_DAY_MAX,
    REMIND_DAYS_MAX,
    NotificationPreference,
    TelegramConnection,
)
from hasta_la_vista_money.users.models import User

WEEKDAY_CHOICES: Final[tuple[tuple[int, StrOrPromise], ...]] = (
    (0, _('Понедельник')),
    (1, _('Вторник')),
    (2, _('Среда')),
    (3, _('Четверг')),
    (4, _('Пятница')),
    (5, _('Суббота')),
    (6, _('Воскресенье')),
)

PREFERENCE_SECTIONS: Final[tuple[tuple[StrOrPromise, tuple[str, ...]], ...]] = (
    (
        _('Каналы доставки'),
        ('in_app_enabled', 'email_enabled', 'telegram_enabled'),
    ),
    (
        _('Расписание'),
        (
            'daily_digest_enabled',
            'daily_digest_hour',
            'quiet_hours_enabled',
            'quiet_hours_start',
            'quiet_hours_end',
        ),
    ),
    (
        _('Еженедельная сводка'),
        (
            'weekly_summary_enabled',
            'weekly_summary_weekday',
            'weekly_summary_hour',
        ),
    ),
    (
        _('Группы правил'),
        (
            'notify_credit_cards',
            'notify_loans',
            'notify_deposits',
            'notify_recurring',
            'notify_cashflow_gap',
            'notify_budget',
            'notify_anomalies',
            'notify_statements',
            'notify_low_balance',
            'notify_receipts',
        ),
    ),
    (
        _('Сроки напоминаний'),
        (
            'grace_remind_days',
            'loan_remind_days',
            'deposit_remind_days',
            'recurring_remind_days',
            'cashflow_horizon_days',
        ),
    ),
    (
        _('Семья и приватность'),
        ('include_family_critical', 'hide_amounts_external'),
    ),
)


class NotificationPreferencesForm(forms.ModelForm[NotificationPreference]):
    weekly_summary_weekday = forms.TypedChoiceField(
        choices=WEEKDAY_CHOICES,
        coerce=int,
        label=_('День недели сводки'),
    )

    class Meta:
        model = NotificationPreference
        fields: ClassVar[list[str]] = [
            'in_app_enabled',
            'email_enabled',
            'telegram_enabled',
            'daily_digest_enabled',
            'daily_digest_hour',
            'quiet_hours_enabled',
            'quiet_hours_start',
            'quiet_hours_end',
            'weekly_summary_enabled',
            'weekly_summary_weekday',
            'weekly_summary_hour',
            'notify_credit_cards',
            'notify_loans',
            'notify_deposits',
            'notify_recurring',
            'notify_cashflow_gap',
            'notify_budget',
            'notify_anomalies',
            'notify_statements',
            'notify_low_balance',
            'notify_receipts',
            'grace_remind_days',
            'loan_remind_days',
            'deposit_remind_days',
            'recurring_remind_days',
            'cashflow_horizon_days',
            'include_family_critical',
            'hide_amounts_external',
        ]
        help_texts: ClassVar[dict[str, StrOrPromise]] = {
            'email_enabled': _(
                'Письма отправляются, если почтовый сервер настроен.',
            ),
            'telegram_enabled': _(
                'Сообщения отправляются, если Telegram-бот настроен и '
                'аккаунт привязан.',
            ),
            'daily_digest_hour': _('Час в вашем часовом поясе.'),
            'quiet_hours_start': _('Час в вашем часовом поясе.'),
            'quiet_hours_end': _('Час в вашем часовом поясе.'),
            'weekly_summary_hour': _('Час в вашем часовом поясе.'),
            'cashflow_horizon_days': _(
                'На сколько дней вперёд проверять кассовые разрывы.',
            ),
            'include_family_critical': _(
                'Критичные напоминания других участников семейного доступа.',
            ),
            'hide_amounts_external': _(
                'В Email и Telegram суммы заменяются текстом без чисел.',
            ),
        }
        widgets: ClassVar[dict[str, forms.Widget]] = {
            'daily_digest_hour': forms.NumberInput(
                attrs={'min': 0, 'max': HOURS_IN_DAY_MAX, 'step': 1},
            ),
            'quiet_hours_start': forms.NumberInput(
                attrs={'min': 0, 'max': HOURS_IN_DAY_MAX, 'step': 1},
            ),
            'quiet_hours_end': forms.NumberInput(
                attrs={'min': 0, 'max': HOURS_IN_DAY_MAX, 'step': 1},
            ),
            'weekly_summary_hour': forms.NumberInput(
                attrs={'min': 0, 'max': HOURS_IN_DAY_MAX, 'step': 1},
            ),
            'grace_remind_days': forms.NumberInput(
                attrs={'min': 0, 'max': REMIND_DAYS_MAX, 'step': 1},
            ),
            'loan_remind_days': forms.NumberInput(
                attrs={'min': 0, 'max': REMIND_DAYS_MAX, 'step': 1},
            ),
            'deposit_remind_days': forms.NumberInput(
                attrs={'min': 0, 'max': REMIND_DAYS_MAX, 'step': 1},
            ),
            'recurring_remind_days': forms.NumberInput(
                attrs={'min': 0, 'max': REMIND_DAYS_MAX, 'step': 1},
            ),
            'cashflow_horizon_days': forms.NumberInput(
                attrs={
                    'min': CASHFLOW_HORIZON_DAYS_MIN,
                    'max': CASHFLOW_HORIZON_DAYS_MAX,
                    'step': 1,
                },
            ),
        }
        labels: ClassVar[dict[str, StrOrPromise]] = {
            'weekly_summary_weekday': _('День недели сводки'),
        }

    @property
    def sections(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for title, field_names in PREFERENCE_SECTIONS:
            fields = [self[name] for name in field_names]
            input_types = {
                getattr(field.field.widget, 'input_type', None)
                for field in fields
            }
            has_mixed_controls = (
                'checkbox' in input_types and len(input_types) > 1
            )
            result.append(
                {
                    'title': str(title),
                    'fields': fields,
                    'has_mixed_controls': has_mixed_controls,
                },
            )
        return result


FAMILY_TELEGRAM_TOGGLE_FIELDS: Final = (
    'send_family_alerts',
    'send_new_login_alerts',
)


class FamilyTelegramAlertsToggleForm(forms.Form):
    send_family_alerts = forms.ChoiceField(
        choices=(('0', '0'), ('1', '1')),
        required=False,
    )
    send_new_login_alerts = forms.ChoiceField(
        choices=(('0', '0'), ('1', '1')),
        required=False,
    )

    def clean(self) -> dict[str, Any]:
        cleaned_data = super().clean() or {}
        present = [
            field
            for field in FAMILY_TELEGRAM_TOGGLE_FIELDS
            if field in self.data
        ]
        if not present:
            raise forms.ValidationError(
                _('Не переданы настройки семейного чата.'),
            )
        for field in present:
            if cleaned_data.get(field) not in ('0', '1'):
                self.add_error(
                    field,
                    _('Некорректное значение настройки семейного чата.'),
                )
        return cleaned_data


class TelegramDefaultAccountForm(forms.ModelForm[TelegramConnection]):
    default_account = forms.ModelChoiceField(
        queryset=Account.objects.none(),
        required=False,
        empty_label=_('Авто (последний использованный счёт)'),
        label=_('Счёт по умолчанию для Telegram'),
        help_text=_(
            'Используется для быстрого ввода операций текстом, если счёт не '
            'указан в сообщении.',
        ),
        widget=forms.Select(attrs={'class': 'select select-bordered w-full'}),
    )

    class Meta:
        model = TelegramConnection
        fields: ClassVar[list[str]] = ['default_account']

    def __init__(
        self,
        *args: Any,
        user: User,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        field = self.fields['default_account']
        if isinstance(field, forms.ModelChoiceField):
            field.queryset = (
                Account.objects.by_user(user)
                .available_for_regular_operations()
                .order_by('name_account', 'pk')
            )

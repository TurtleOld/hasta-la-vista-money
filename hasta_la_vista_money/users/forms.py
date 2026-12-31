from typing import Any, ClassVar

from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import Group
from django.db.models import Q, QuerySet
from django.forms import CharField, ModelForm, PasswordInput
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from django_stubs_ext.db.models import TypedModelMeta

from hasta_la_vista_money import constants
from hasta_la_vista_money.users.models import FamilyGroupMembership, User
from hasta_la_vista_money.users.services.groups import (
    group_name_max_length,
    owned_group_ids,
    remove_user_from_group,
)
from hasta_la_vista_money.users.timezones import get_available_timezones

FORM_CONTROL_CLASS = (
    'w-full rounded-xl border border-gray-300 bg-white px-3 py-2 text-sm '
    'text-gray-900 shadow-sm transition-colors duration-200 '
    'placeholder:text-gray-400 focus:border-green-500 focus:outline-none '
    'focus:ring-2 focus:ring-green-500/30 disabled:cursor-not-allowed '
    'disabled:bg-gray-100 disabled:text-gray-500 dark:border-gray-600 '
    'dark:bg-gray-700 dark:text-white dark:placeholder:text-gray-400 '
    'dark:focus:border-green-400 dark:focus:ring-green-400/30 '
    'dark:disabled:bg-gray-800'
)


class UserLoginForm(AuthenticationForm):
    """Form for user authentication using username or email."""

    username = CharField(
        max_length=constants.TWO_HUNDRED_FIFTY,
        label=_('Имя пользователя или Email'),
        widget=forms.TextInput(
            attrs={
                'class': FORM_CONTROL_CLASS,
            },
        ),
        error_messages={
            'required': _('Пожалуйста, введите имя пользователя или email.'),
        },
    )
    password = CharField(
        label=_('Пароль'),
        strip=False,
        widget=PasswordInput(
            attrs={
                'class': FORM_CONTROL_CLASS,
            },
        ),
        error_messages={
            'required': _('Пожалуйста, введите пароль.'),
        },
    )


class PasswordResetRequestForm(forms.Form):
    """Form for requesting a password reset link by email or username."""

    email = forms.CharField(
        max_length=constants.TWO_HUNDRED_FIFTY,
        label=_('Email или имя пользователя'),
        widget=forms.TextInput(
            attrs={
                'class': FORM_CONTROL_CLASS,
                'autocomplete': 'username',
                'placeholder': _('name@example.com или логин'),
            },
        ),
        error_messages={
            'required': _('Пожалуйста, введите email или имя пользователя.'),
        },
    )


class RegisterUserForm(UserCreationForm[User]):
    """Form for creating new user accounts."""

    class Meta(TypedModelMeta):
        model: ClassVar[type[User]] = User
        fields: ClassVar[list[str]] = [
            'username',
            'email',
            'password1',
            'password2',
        ]
        widgets: ClassVar[dict[str, Any]] = {
            'username': forms.TextInput(
                attrs={
                    'placeholder': _('Имя пользователя'),
                    'class': FORM_CONTROL_CLASS,
                },
            ),
            'email': forms.EmailInput(
                attrs={
                    'placeholder': _('Email'),
                    'class': FORM_CONTROL_CLASS,
                },
            ),
        }
        help_texts: ClassVar[dict[str, Any]] = {
            'username': _('Только буквы, цифры и @/./+/-/_'),
            'email': _('Укажите действующий email.'),
        }
        error_messages: ClassVar[dict[str, dict[str, Any]]] = {
            'username': {
                'required': _('Пожалуйста, введите имя пользователя.'),
            },
            'email': {
                'required': _('Пожалуйста, введите email.'),
            },
        }


class RegisterByInviteForm(UserCreationForm[User]):
    """Registration form used when joining via an invite token."""

    class Meta(TypedModelMeta):
        model: ClassVar[type[User]] = User
        fields: ClassVar[list[str]] = [
            'username',
            'email',
            'password1',
            'password2',
        ]
        widgets: ClassVar[dict[str, Any]] = {
            'username': forms.TextInput(
                attrs={
                    'placeholder': _('Имя пользователя'),
                    'class': FORM_CONTROL_CLASS,
                },
            ),
            'email': forms.EmailInput(
                attrs={
                    'placeholder': _('Email'),
                    'class': FORM_CONTROL_CLASS,
                },
            ),
        }
        help_texts: ClassVar[dict[str, Any]] = {
            'username': _('Только буквы, цифры и @/./+/-/_'),
        }
        error_messages: ClassVar[dict[str, dict[str, Any]]] = {
            'username': {
                'required': _('Пожалуйста, введите имя пользователя.'),
            },
        }


class UpdateUserForm(ModelForm[User]):
    """Form for updating user profile information."""

    statement_retention_days = forms.IntegerField(
        required=False,
        min_value=constants.STATEMENT_RETENTION_DAYS_MIN,
        max_value=constants.STATEMENT_RETENTION_DAYS_MAX,
        label=_('Хранить банковские данные, дней'),
        help_text=_(
            'Срок фиксируется при каждой новой загрузке выписки. '
            'Изменение не переписывает уже назначенные сроки.',
        ),
        widget=forms.NumberInput(
            attrs={
                'class': FORM_CONTROL_CLASS,
                'min': constants.STATEMENT_RETENTION_DAYS_MIN,
                'max': constants.STATEMENT_RETENTION_DAYS_MAX,
                'step': 1,
            },
        ),
    )

    def clean_timezone_name(self) -> str:
        """Reject any value outside the canonical IANA timezone list."""
        timezone_name = str(self.cleaned_data.get('timezone_name', ''))
        if timezone_name not in get_available_timezones():
            raise forms.ValidationError(
                _('Выберите часовой пояс из списка.'),
            )
        return timezone_name

    def clean_statement_retention_days(self) -> int:
        """Keep the fixed term when an older client omits the field."""
        value = self.cleaned_data.get('statement_retention_days')
        if value is None:
            return self.instance.statement_retention_days
        return int(value)

    class Meta:
        model: ClassVar[type[User]] = User
        fields: ClassVar[list[str]] = [
            'username',
            'email',
            'first_name',
            'last_name',
            'timezone_name',
            'statement_retention_days',
        ]
        labels: ClassVar[dict[str, Any]] = {
            'username': _('Имя пользователя'),
            'email': _('Email'),
            'first_name': _('Имя'),
            'last_name': _('Фамилия'),
            'timezone_name': _('Часовой пояс'),
        }
        widgets: ClassVar[dict[str, Any]] = {
            'username': forms.TextInput(
                attrs={
                    'class': FORM_CONTROL_CLASS,
                    'placeholder': _('Имя пользователя'),
                },
            ),
            'email': forms.EmailInput(
                attrs={
                    'class': FORM_CONTROL_CLASS,
                    'placeholder': _('Email'),
                },
            ),
            'first_name': forms.TextInput(
                attrs={
                    'class': FORM_CONTROL_CLASS,
                    'placeholder': _('Имя'),
                },
            ),
            'last_name': forms.TextInput(
                attrs={
                    'class': FORM_CONTROL_CLASS,
                    'placeholder': _('Фамилия'),
                },
            ),
            'timezone_name': forms.TextInput(
                attrs={
                    'class': FORM_CONTROL_CLASS,
                    'placeholder': constants.DEFAULT_TIMEZONE_NAME,
                    'list': 'timezone-list',
                    'autocomplete': 'off',
                },
            ),
        }
        help_texts: ClassVar[dict[str, Any]] = {
            'username': _('Только буквы, цифры и @/./+/-/_'),
            'email': _('Укажите действующий email.'),
            'first_name': _('Ваше имя.'),
            'last_name': _('Ваша фамилия.'),
            'timezone_name': _(
                'Определяет календарный день, группировку и фильтрацию '
                'в вашей финансовой ленте.',
            ),
        }
        error_messages: ClassVar[dict[str, dict[str, Any]]] = {
            'username': {
                'required': _('Пожалуйста, введите имя пользователя.'),
            },
            'email': {
                'required': _('Пожалуйста, введите email.'),
            },
            'timezone_name': {
                'required': _('Пожалуйста, укажите часовой пояс.'),
            },
        }


class GroupCreateForm(ModelForm[Group]):
    """Form for creating new user groups."""

    current_user: User | None = None

    class Meta:
        model: ClassVar[type[Group]] = Group
        fields: ClassVar[list[str]] = ['name']
        labels: ClassVar[dict[str, Any]] = {'name': _('Название группы')}
        widgets: ClassVar[dict[str, Any]] = {
            'name': forms.TextInput(
                attrs={
                    'class': FORM_CONTROL_CLASS,
                    'placeholder': _('Название группы'),
                },
            ),
        }
        help_texts: ClassVar[dict[str, Any]] = {
            'name': _('Введите уникальное название группы.'),
        }
        error_messages: ClassVar[dict[str, dict[str, Any]]] = {
            'name': {
                'required': _('Пожалуйста, введите название группы.'),
            },
        }


class GroupRenameForm(forms.Form):
    """Form for renaming family groups owned by the user."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        current_user = kwargs.pop('current_user', None)
        super().__init__(*args, **kwargs)
        if isinstance(current_user, User):
            group_field = self.fields['group']
            if isinstance(group_field, forms.ModelChoiceField):
                group_field.queryset = Group.objects.filter(
                    id__in=owned_group_ids(current_user),
                ).order_by('name')

    group = forms.ModelChoiceField(
        queryset=Group.objects.none(),
        label=_('Группа'),
        widget=forms.Select(attrs={'class': FORM_CONTROL_CLASS}),
        help_text=_('Выберите группу для переименования.'),
        error_messages={
            'required': _('Пожалуйста, выберите группу.'),
        },
    )
    name = forms.CharField(
        max_length=group_name_max_length(),
        label=_('Новое название группы'),
        widget=forms.TextInput(
            attrs={
                'class': FORM_CONTROL_CLASS,
                'placeholder': _('Новое название группы'),
            },
        ),
        help_text=_('Введите новое уникальное название группы.'),
        error_messages={
            'required': _('Пожалуйста, введите название группы.'),
        },
    )

    def clean_name(self) -> str:
        name = str(self.cleaned_data['name']).strip()
        if not name:
            raise forms.ValidationError(
                _('Пожалуйста, введите название группы.'),
            )
        duplicates = Group.objects.filter(name=name)
        group = self.cleaned_data.get('group')
        if isinstance(group, Group):
            duplicates = duplicates.exclude(pk=group.pk)
        if duplicates.exists():
            raise forms.ValidationError(
                _('Группа с таким названием уже существует.'),
            )
        return name


class GroupDeleteForm(forms.Form):
    """Form for deleting user groups."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        current_user = kwargs.pop('current_user', None)
        super().__init__(*args, **kwargs)
        if isinstance(current_user, User):
            group_field = self.fields['group']
            if not isinstance(group_field, forms.ModelChoiceField):
                return
            other_owner_group_ids = (
                FamilyGroupMembership.objects.filter(
                    role=FamilyGroupMembership.Role.OWNER,
                )
                .exclude(user=current_user)
                .values_list('group_id', flat=True)
            )
            group_field.queryset = Group.objects.filter(
                id__in=owned_group_ids(current_user),
            ).exclude(id__in=other_owner_group_ids)

    group = forms.ModelChoiceField(
        queryset=Group.objects.all(),
        label=_('Группа для удаления'),
        widget=forms.Select(attrs={'class': FORM_CONTROL_CLASS}),
        help_text=_('Выберите группу для удаления.'),
        error_messages={
            'required': _('Пожалуйста, выберите группу.'),
        },
    )


class UserGroupBaseForm(forms.Form):
    """Base form for user-group operations."""

    user_instance: User | None = None
    current_user: User | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.current_user = kwargs.pop('current_user', None)
        super().__init__(*args, **kwargs)
        self.user_instance = self._get_user_instance()
        co_members = User.objects.none()
        if isinstance(self.current_user, User):
            co_members = User.objects.filter(
                groups__in=self.current_user.groups.all(),
            ).distinct()
        self.fields['user'].queryset = co_members  # type: ignore[attr-defined]

    def _get_user_instance(self) -> User | None:
        """Extract User instance from form data or initial data."""
        user_id = self.data.get('user')
        if user_id:
            try:
                return User.objects.get(pk=user_id)
            except User.DoesNotExist:
                pass
        initial_user = self.initial.get('user')
        if initial_user:
            try:
                return User.objects.get(pk=initial_user)
            except User.DoesNotExist:
                pass
        return None

    def _limit_to_manageable_groups(
        self,
        queryset: QuerySet[Group],
    ) -> QuerySet[Group]:
        """Limit groups to the owned ones, or own groups when leaving."""
        current_user = self.current_user
        if not isinstance(current_user, User):
            return queryset.none()
        allowed = Q(id__in=owned_group_ids(current_user))
        if self.user_instance == current_user:
            allowed |= Q(id__in=current_user.groups.values('id'))
        return queryset.filter(allowed)

    user = forms.ModelChoiceField(
        queryset=User.objects.all(),
        label=_('Пользователь'),
        widget=forms.Select(attrs={'class': FORM_CONTROL_CLASS}),
        help_text=_('Выберите пользователя.'),
        error_messages={
            'required': _('Пожалуйста, выберите пользователя.'),
        },
    )
    group = forms.ModelChoiceField(
        queryset=Group.objects.none(),
        label=_('Группа'),
        widget=forms.Select(attrs={'class': FORM_CONTROL_CLASS}),
        help_text=_('Выберите группу.'),
        error_messages={
            'required': _('Пожалуйста, выберите группу.'),
        },
    )


class DeleteUserFromGroupForm(UserGroupBaseForm):
    """Form for removing users from groups."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        queryset = (
            self.user_instance.groups.all()
            if self.user_instance
            else Group.objects.all()
        )
        self.fields['group'].queryset = self._limit_to_manageable_groups(  # type: ignore[attr-defined]
            queryset,
        )

    def save(self, request: HttpRequest) -> None:
        """Remove user from selected group."""
        remove_user_from_group(
            request,
            self.cleaned_data['user'],
            self.cleaned_data['group'],
        )

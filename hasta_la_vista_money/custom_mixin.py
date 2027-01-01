from collections import defaultdict
from typing import TYPE_CHECKING, Any, Protocol, cast

from django.contrib import messages
from django.db.models import ProtectedError, QuerySet
from django.http import HttpResponseRedirect
from django.shortcuts import redirect
from django.urls import reverse_lazy

from hasta_la_vista_money.system.models import AuditOperationKind
from hasta_la_vista_money.system.services.audit_context import audit_operation

if TYPE_CHECKING:
    from django.forms import BaseForm, ModelForm
    from django.http import HttpRequest, HttpResponse


CATEGORY_CHOICE_INDENT = '\u00a0\u00a0\u00a0'


def format_category_choice_label(name: str, level: int) -> str:
    """Format a category label with a non-breaking tree indent."""
    if level <= 0:
        return name
    return f'{CATEGORY_CHOICE_INDENT * level}\u21b3 {name}'


def _category_tree_index(
    categories: list[Any],
) -> tuple[list[Any], dict[Any, list[Any]]]:
    by_id = {category.pk: category for category in categories}
    children: dict[Any, list[Any]] = defaultdict(list)
    roots: list[Any] = []
    for category in categories:
        parent_id = category.parent_category_id
        if (
            parent_id is None
            or parent_id not in by_id
            or parent_id == category.pk
        ):
            roots.append(category)
        else:
            children[parent_id].append(category)
    return roots, children


def _category_tree_nodes(
    categories: list[Any],
    max_level: int,
) -> list[tuple[Any, int]]:
    roots, children = _category_tree_index(categories)
    nodes: list[tuple[Any, int]] = []
    visited: set[Any] = set()

    def walk(start: Any) -> None:
        stack: list[tuple[Any, int]] = [(start, 0)]
        while stack:
            category, level = stack.pop()
            if category.pk in visited:
                continue
            visited.add(category.pk)
            nodes.append((category, min(level, max_level)))
            stack.extend(
                (child, level + 1)
                for child in reversed(children.get(category.pk, []))
            )

    for root in roots:
        walk(root)
    for category in categories:
        if category.pk not in visited:
            walk(category)
    return nodes


def get_category_choices(
    queryset: QuerySet[Any],
    max_level: int = 3,
) -> list[tuple[Any, str]]:
    """Build hierarchical category choices in one database query."""
    categories = list(queryset.order_by('name'))
    return [
        (
            category.pk,
            format_category_choice_label(str(category.name), level),
        )
        for category, level in _category_tree_nodes(categories, max_level)
    ]


def get_category_display_list(
    queryset: QuerySet[Any],
    max_level: int = 3,
) -> list[Any]:
    """Return categories in tree order with a display label attached."""
    categories = list(queryset.order_by('name'))
    result: list[Any] = []
    for category, level in _category_tree_nodes(categories, max_level):
        category.display_name = format_category_choice_label(
            str(category.name),
            level,
        )
        category.display_level = level
        result.append(category)
    return result


class DeleteObjectMixin:
    """Mixin for handling object deletion with custom error handling."""

    success_message: str = ''
    error_message: str = ''
    audit_kind: AuditOperationKind | None = None

    def form_valid(self, form: 'BaseForm') -> 'HttpResponse':
        """Override form_valid to handle ProtectedError.

        Deletes ``self.object`` (already set by ``BaseDeleteView.post``)
        directly instead of delegating to the base ``form_valid``, which
        would fetch and delete the object a second time and double the
        audit trail for one user action.
        """
        try:
            obj = self.object  # type: ignore[attr-defined]
            with audit_operation(kind=self.audit_kind):
                obj.delete()
            messages.success(
                self.request,  # type: ignore[attr-defined]
                self.success_message,
            )
            success_url = self.get_success_url()  # type: ignore[attr-defined]
            return HttpResponseRedirect(success_url)
        except ProtectedError:
            messages.error(
                self.request,  # type: ignore[attr-defined]
                self.error_message,
            )
            url = self.get_success_url()  # type: ignore[attr-defined]
            return redirect(url)


class CustomSuccessURLUserMixin:
    def __init__(self) -> None:
        """Initialize class with kwargs argument."""
        self.kwargs: dict[str, Any] | None = None

    def get_success_url(self) -> str:
        """Get success URL with user pk from kwargs."""
        if self.kwargs is None:
            msg = 'kwargs must be set before calling get_success_url'
            raise ValueError(msg)
        user = self.kwargs['pk']
        return str(reverse_lazy('users:profile', kwargs={'pk': user}))


class FormWithExtraArgs(Protocol):
    """Protocol for forms that accept extra arguments."""

    def __init__(
        self,
        instance: Any | None = None,
        user: Any = None,
        depth: int | None = None,
        **kwargs: Any,
    ) -> None: ...


class UpdateViewMixin:
    depth_limit: int = 3

    def __init__(self) -> None:
        """Initialize class with class arguments."""
        self.template_name: str | None = None
        self.request: HttpRequest | None = None

    def get_update_form(
        self,
        form_class: type[FormWithExtraArgs] | None = None,
        form_name: str | None = None,
        user: Any = None,
        depth: int | None = None,
    ) -> dict[str, 'ModelForm[Any]']:
        """Get update form for the view."""
        if form_class is None:
            msg = 'form_class must be provided'
            raise ValueError(msg)
        if form_name is None:
            msg = 'form_name must be provided'
            raise ValueError(msg)
        model = self.get_object()  # type: ignore[attr-defined]
        form = form_class(instance=model, user=user, depth=depth)
        return {form_name: form}  # type: ignore[dict-item]


class FormWithFields(Protocol):
    """Protocol for forms with fields attribute."""

    fields: dict[str, Any]


class CategoryChoicesMixin:
    field: str

    def __init__(
        self,
        *args: Any,
        category_queryset: QuerySet[Any] | None = None,
        depth: int | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialize choices for hierarchical categories.

        Args:
            category_queryset: QuerySet of categories or None.
            depth: Category hierarchy depth.
        """
        super().__init__(*args, **kwargs)
        if not hasattr(self, 'fields'):
            return

        form_self = cast('FormWithFields', self)
        field_obj = form_self.fields.get(self.field)
        queryset_to_use = category_queryset or (
            field_obj.queryset
            if field_obj is not None and self.field in form_self.fields
            else None
        )
        if queryset_to_use is not None:
            if self.field in form_self.fields:
                form_self.fields[self.field].queryset = queryset_to_use
            category_choices = get_category_choices(
                queryset=queryset_to_use,
                max_level=depth or 3,
            )
            empty_label = getattr(field_obj, 'empty_label', None)
            category_choices.insert(0, ('', empty_label or '----------'))
            form_self.fields[self.field].choices = category_choices


class CategoryChoicesConfigurerMixin:
    field: str

    def configure_category_choices(
        self,
        category_choices: list[tuple[Any, str]],
    ) -> None:
        """Set choices for category field.

        Args:
            category_choices: Sequence of (value, label) pairs.
        """
        if not hasattr(self, 'fields'):
            return
        form_self = cast('FormWithFields', self)
        if self.field in form_self.fields:
            form_self.fields[self.field].choices = category_choices


class FormQuerysetsMixin:
    """Initialize form field querysets from kwargs.

    Supports 'category_queryset' and 'account_queryset' parameters.
    Category field name is taken from form's 'field' attribute, or
    from 'category_field_name', or defaults to 'category'.
    Account field name is set by 'account_field_name' attribute
    (defaults to 'account').
    """

    category_field_name: str | None = None
    account_field_name: str = 'account'

    def __init__(
        self,
        *args: Any,
        category_queryset: QuerySet[Any] | None = None,
        account_queryset: QuerySet[Any] | None = None,
        **kwargs: Any,
    ) -> None:
        if 'category_queryset' in kwargs:
            category_queryset = kwargs.pop('category_queryset')
        if 'account_queryset' in kwargs:
            account_queryset = kwargs.pop('account_queryset')
        super().__init__(*args, **kwargs)

        category_field = (
            getattr(self, 'field', None)
            or getattr(self, 'category_field_name', None)
            or 'category'
        )

        if not hasattr(self, 'fields'):
            return

        form_self = cast('FormWithFields', self)
        if category_queryset is not None and category_field in form_self.fields:
            form_self.fields[category_field].queryset = category_queryset

        account_field = getattr(self, 'account_field_name', 'account')
        if account_queryset is not None and account_field in form_self.fields:
            form_self.fields[account_field].queryset = account_queryset

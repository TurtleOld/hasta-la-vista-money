"""Business logic for unified Category operations."""

from typing import TYPE_CHECKING, Any

from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _

from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.services.category_tree import (
    category_parent_error_kind,
)
from hasta_la_vista_money.services.views import (
    build_category_tree_list,
    get_cached_category_tree,
)
from hasta_la_vista_money.transactions.forms import (
    CategoryForm,
    category_parent_error_message,
)
from hasta_la_vista_money.transactions.models import (
    Category,
    SystemCategoryKind,
    TransactionType,
)
from hasta_la_vista_money.users.models import User

if TYPE_CHECKING:
    from hasta_la_vista_money.transactions.repositories.category_repository import (  # noqa: E501
        CategoryRepository,
    )


CATEGORY_TREE_CACHE_DEPTHS = range(1, 6)


class CategoryService:
    """Service for creating and updating user categories."""

    def __init__(
        self,
        category_repository: 'CategoryRepository',
    ) -> None:
        self.category_repository = category_repository

    @staticmethod
    def _invalidate_tree_cache(user: User, type_value: str) -> None:
        def invalidate() -> None:
            for depth in CATEGORY_TREE_CACHE_DEPTHS:
                cache.delete(f'category_tree_{type_value}_{user.pk}_{depth}')

        transaction.on_commit(invalidate)

    @staticmethod
    def _expense_mandatory_value(
        type_value: str,
        system_kind: str,
        cleaned_data: dict[str, Any],
    ) -> bool:
        if type_value != TransactionType.EXPENSE or system_kind:
            return False
        return bool(cleaned_data.get('is_mandatory'))

    def get_available_parents(self, category: Category) -> QuerySet[Category]:
        """Return categories that may be chosen as the parent."""
        return self.category_repository.get_available_parents(category)

    def get_category_tree(
        self,
        user: User,
        type_value: str,
        *,
        depth: int = 3,
        use_cache: bool = True,
    ) -> list[dict[str, Any]]:
        """Build the category tree, optionally bypassing the cache."""
        categories = self.category_repository.get_tree_categories(
            user,
            type_value,
        )
        if not use_cache:
            return build_category_tree_list(categories, depth=depth)
        return get_cached_category_tree(
            user_id=user.pk,
            category_type=type_value,
            categories=categories,
            depth=depth,
        )

    def ensure_system_categories(self, user: User) -> None:
        """Create the income and expense balance adjustment categories."""
        for type_value in TransactionType.values:
            self.category_repository.ensure_system_category(
                user=user,
                kind=SystemCategoryKind.BALANCE_ADJUSTMENT,
                type_value=type_value,
                name=constants.BALANCE_ADJUSTMENT_CATEGORY_NAME,
            )

    def _validate_parent(
        self,
        *,
        user: User,
        category_id: int | None,
        type_value: str,
        parent_id: int | None,
        locked_categories: list[Category],
    ) -> Category | None:
        locked_by_id = {category.pk: category for category in locked_categories}
        parent_category: Category | None = None
        if parent_id is not None:
            parent_category = locked_by_id.get(parent_id)
            if (
                parent_category is None
                or parent_category.user_id != user.pk
                or parent_category.type != type_value
            ):
                raise ValidationError(
                    {
                        'parent_category': category_parent_error_message(
                            'invalid',
                        ),
                    },
                )
            if parent_category.system_kind:
                raise ValidationError(
                    {
                        'parent_category': category_parent_error_message(
                            'system',
                        ),
                    },
                )
        rows = [
            (category.pk, category.parent_category_id)
            for category in locked_categories
            if category.type == type_value
        ]
        error_kind = category_parent_error_kind(
            category_id=category_id,
            parent_id=parent_id,
            rows=rows,
            max_depth=constants.CATEGORY_TREE_MAX_DEPTH,
        )
        if error_kind is not None:
            raise ValidationError(
                {
                    'parent_category': category_parent_error_message(
                        error_kind,
                    ),
                },
            )
        return parent_category

    def create_category(self, user: User, form: CategoryForm) -> Category:
        """Create a category under a serialized category tree lock."""
        parent = form.cleaned_data.get('parent_category')
        parent_id = parent.pk if parent is not None else None
        type_value = form.cleaned_data['type']
        with transaction.atomic():
            locked_categories = self.category_repository.lock_for_user(user)
            parent_category = self._validate_parent(
                user=user,
                category_id=None,
                type_value=type_value,
                parent_id=parent_id,
                locked_categories=locked_categories,
            )
            new_category = self.category_repository.create_category(
                user=user,
                name=form.cleaned_data['name'],
                type=type_value,
                parent_category=parent_category,
                is_mandatory=self._expense_mandatory_value(
                    type_value,
                    '',
                    form.cleaned_data,
                ),
            )
            self._invalidate_tree_cache(user, new_category.type)
            return new_category

    def update_category(
        self,
        user: User,
        category: Category,
        form: CategoryForm,
    ) -> Category:
        """Update a category after revalidating its parent under lock."""
        parent = form.cleaned_data.get('parent_category')
        parent_id = parent.pk if parent is not None else None
        with transaction.atomic():
            locked_categories = self.category_repository.lock_for_user(user)
            locked_by_id = {locked.pk: locked for locked in locked_categories}
            locked_category = locked_by_id.get(category.pk)
            if locked_category is None:
                raise Category.DoesNotExist
            parent_category = self._validate_parent(
                user=user,
                category_id=locked_category.pk,
                type_value=locked_category.type,
                parent_id=parent_id,
                locked_categories=locked_categories,
            )
            locked_category.name = form.cleaned_data['name']
            locked_category.parent_category = parent_category
            if 'is_mandatory' in form.cleaned_data:
                locked_category.is_mandatory = self._expense_mandatory_value(
                    locked_category.type,
                    locked_category.system_kind,
                    form.cleaned_data,
                )
            locked_category.save()
            self._invalidate_tree_cache(user, locked_category.type)
            return locked_category

    def toggle_mandatory(self, user: User, category: Category) -> Category:
        """Flip the mandatory flag of an expense category atomically."""
        if category.user_id != user.pk:
            raise PermissionDenied(_('Нельзя менять чужую категорию.'))
        with transaction.atomic():
            locked = self.category_repository.lock_for_update(
                category.pk,
                user,
            )
            if locked is None:
                raise Category.DoesNotExist
            if locked.type != TransactionType.EXPENSE:
                raise ValidationError(
                    _(
                        'Признак обязательности доступен только '
                        'для расходных категорий.',
                    ),
                )
            if locked.system_kind != '':
                raise ValidationError(
                    _('Нельзя изменить системную категорию.'),
                )
            updated = self.category_repository.set_mandatory(
                locked,
                not locked.is_mandatory,
            )
            self._invalidate_tree_cache(user, locked.type)
            return updated

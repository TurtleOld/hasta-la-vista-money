"""Django repository for the unified Category model."""

from typing import Any

from django.db.models import F, QuerySet

from hasta_la_vista_money import constants
from hasta_la_vista_money.budget.services.category_tree import (
    available_parent_ids,
)
from hasta_la_vista_money.transactions.models import Category
from hasta_la_vista_money.users.models import User


class CategoryRepository:
    """Repository for Category model operations."""

    def get_by_id(self, category_id: int) -> Category:
        """Return the category with the given primary key."""
        return Category.objects.get(pk=category_id)

    def get_by_user(
        self,
        user: User,
        type_value: str | None = None,
    ) -> QuerySet[Category]:
        """Return categories for a user, optionally filtered by type."""
        qs = user.categories.select_related('user').all()
        if type_value is not None:
            qs = qs.filter(type=type_value)
        return qs

    def get_by_user_with_related(
        self,
        user: User,
        type_value: str | None = None,
    ) -> QuerySet[Category]:
        """Return categories for a user with ``parent_category`` preloaded."""
        qs = user.categories.select_related('user', 'parent_category').all()
        if type_value is not None:
            qs = qs.filter(type=type_value)
        return qs

    def get_by_user_ordered(
        self,
        user: User,
        type_value: str | None = None,
    ) -> QuerySet[Category]:
        """Return categories ordered for form rendering."""
        qs = (
            user.categories.select_related('user', 'parent_category')
            .order_by(
                F('parent_category__name').asc(nulls_first=True),
                'name',
            )
            .all()
        )
        if type_value is not None:
            qs = qs.filter(type=type_value)
        return qs

    def lock_for_user(self, user: User) -> list[Category]:
        """Lock the user row, then read the user's categories by pk."""
        User.objects.select_for_update().filter(pk=user.pk).exists()
        return list(
            Category.objects.filter(user=user).order_by('pk'),
        )

    def get_type_rows(
        self,
        user_id: int,
        type_value: str,
    ) -> list[tuple[int, int | None, str]]:
        """Return raw tree rows for a user's categories of one type."""
        return list(
            Category.objects.filter(user_id=user_id, type=type_value)
            .order_by('pk')
            .values_list('id', 'parent_category_id', 'system_kind'),
        )

    def get_available_parents(self, category: Category) -> QuerySet[Category]:
        """Return selectable parents respecting cycles and tree depth."""
        allowed_ids = available_parent_ids(
            category_id=category.pk,
            rows=self.get_type_rows(category.user_id, category.type),
            max_depth=constants.CATEGORY_TREE_MAX_DEPTH,
        )
        return self.filter(
            user_id=category.user_id,
            type=category.type,
            system_kind='',
            pk__in=allowed_ids,
        )

    def get_tree_categories(
        self,
        user: User,
        type_value: str,
    ) -> list[dict[str, Any]]:
        """Return category rows shaped for the category tree renderer."""
        rows = (
            self.filter(user=user, type=type_value)
            .order_by('parent_category_id')
            .values(
                'id',
                'name',
                'parent_category',
                'parent_category__name',
            )
        )
        return [dict(row) for row in rows]

    def create_category(self, **kwargs: object) -> Category:
        """Create a category."""
        return Category.objects.create(**kwargs)

    def lock_for_update(
        self,
        category_id: int,
        user: User,
    ) -> Category | None:
        """Lock a single category row owned by the user."""
        return (
            Category.objects.select_for_update(of=('self',))
            .order_by('pk')
            .filter(pk=category_id, user=user)
            .first()
        )

    def set_mandatory(
        self,
        category: Category,
        is_mandatory: bool,
    ) -> Category:
        """Persist the mandatory flag of a category."""
        category.is_mandatory = is_mandatory
        category.save(update_fields=['is_mandatory'])
        return category

    def ensure_system_category(
        self,
        user: User,
        kind: str,
        type_value: str,
        name: str,
    ) -> Category:
        """Return the user's system category, creating it if missing."""
        category, _ = Category.objects.get_or_create(
            user=user,
            system_kind=kind,
            type=type_value,
            defaults={'name': name},
        )
        return category

    def filter(self, **kwargs: object) -> QuerySet[Category]:
        """Filter categories by arbitrary criteria."""
        return Category.objects.filter(**kwargs)

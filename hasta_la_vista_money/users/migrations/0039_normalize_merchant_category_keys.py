"""Normalize stored merchant keys and merge the rules they collide into."""

from typing import Any

from django.db import migrations

REMEMBER = 'remember'
ALWAYS_ASK = 'always_ask'


def _merged_policy(rules: list[Any]) -> tuple[str, int | None]:
    """Return the policy that rules colliding into one key collapse into.

    The newest rule cannot represent the others: a category the user chose
    for one key is not the category they chose for another, so only an
    agreement of every rule of the group may become a remembered category.
    """
    modes = {rule.mode for rule in rules}
    category_ids = {rule.category_id for rule in rules}
    if modes == {REMEMBER} and len(category_ids) == 1:
        return REMEMBER, category_ids.pop()
    return ALWAYS_ASK, None


def normalize_keys(apps, _schema_editor):
    """Rewrite every rule key through the shared merchant key function.

    Keys that no longer identify a merchant are dropped. Rules whose keys
    collapse into one normalized key keep one rule: a group of rules
    pointing at one category remembers it, a group of different categories
    asks for a choice instead. A normalized key may be the stored key of a
    rule that is renamed further, so every renamed rule steps aside under a
    temporary key before any of them takes its final key.
    """
    from hasta_la_vista_money.users.services.merchant_key import (  # noqa: PLC0415
        merchant_key,
    )

    MerchantCategory = apps.get_model('users', 'MerchantCategory')
    groups: dict[tuple[int, str, str], list[Any]] = {}
    for row in list(MerchantCategory.objects.order_by('pk')):
        key = merchant_key(row.merchant_key)
        if not key:
            MerchantCategory.objects.filter(pk=row.pk).delete()
            continue
        group = (row.user_id, row.transaction_type, key)
        groups.setdefault(group, []).append(row)
    renames: list[tuple[int, str]] = []
    policies: dict[int, tuple[str, int | None]] = {}
    for (_user_id, _type, key), rules in groups.items():
        survivor, *duplicates = rules
        if duplicates:
            MerchantCategory.objects.filter(
                pk__in=[duplicate.pk for duplicate in duplicates],
            ).delete()
            policies[survivor.pk] = _merged_policy(rules)
        if key != survivor.merchant_key:
            renames.append((survivor.pk, key))
    for pk, _key in renames:
        MerchantCategory.objects.filter(pk=pk).update(
            merchant_key=f'~normalizing-{pk}',
        )
    for pk, key in renames:
        MerchantCategory.objects.filter(pk=pk).update(merchant_key=key)
    for pk, (mode, category_id) in policies.items():
        MerchantCategory.objects.filter(pk=pk).update(
            mode=mode,
            category_id=category_id,
        )


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0038_merchant_category_mode_and_trgm'),
    ]

    operations = [
        migrations.RunPython(normalize_keys, migrations.RunPython.noop),
    ]

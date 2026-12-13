"""Normalize stored merchant keys and merge the rules they collide into."""

from django.db import migrations


def normalize_keys(apps, _schema_editor):
    """Rewrite every rule key through the shared merchant key function.

    Keys that no longer identify a merchant are dropped. Rules whose keys
    collapse into one normalized key compete for the unique
    ``(user, merchant_key, transaction_type)`` tuple; the most recently
    changed rule wins and the rest are removed. Changed keys pass through a
    temporary value so a rule never blocks another rule's target key.
    """
    from hasta_la_vista_money.users.services.merchant_key import (  # noqa: PLC0415
        merchant_key,
    )

    MerchantCategory = apps.get_model('users', 'MerchantCategory')
    kept: set[tuple[int, str, str]] = set()
    updates: list[tuple[int, str]] = []
    rows = MerchantCategory.objects.order_by(
        'user_id',
        'transaction_type',
        '-updated_at',
        '-pk',
    )
    for row in list(rows):
        key = merchant_key(row.merchant_key)
        if not key:
            row.delete()
            continue
        group = (row.user_id, row.transaction_type, key)
        if group in kept:
            row.delete()
            continue
        kept.add(group)
        if key != row.merchant_key:
            updates.append((row.pk, key))
    for pk, _ in updates:
        MerchantCategory.objects.filter(pk=pk).update(
            merchant_key=f'~normalizing-{pk}',
        )
    for pk, key in updates:
        MerchantCategory.objects.filter(pk=pk).update(merchant_key=key)


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0038_merchant_category_mode_and_trgm'),
    ]

    operations = [
        migrations.RunPython(normalize_keys, migrations.RunPython.noop),
    ]

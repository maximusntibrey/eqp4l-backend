"""CR1 (B11.3), step 1 of 2: copy every item's key_specs into dynamic_attributes before 0009 drops the column.

For each category this creates one optional (not required) attribute definition per key found in its items'
key_specs, unless the category already has that key. The type is inferred from the stored values: all booleans
-> boolean, all whole numbers -> number, anything else -> text (the old choice and decimal specs were stored as
text; an admin can add options or change the type later through the category manager). Display names are the
key with underscores as spaces. For every item the values are copied into dynamic_attributes; an existing
dynamic key is never overwritten. Only the items table and the attributes table are written: stock balances,
ledger and audit rows are never touched.

Reverse: does nothing. The copied values stay in dynamic_attributes and the column that 0009 re-adds on the
way back is empty (the old validation lists no longer exist anywhere, so there is nothing to restore it from).
"""

from django.db import migrations

KEY_MAX = 50


def _kind(values: list[object]) -> str:
    if values and all(isinstance(v, bool) for v in values):
        return "boolean"
    if values and all(isinstance(v, int) and not isinstance(v, bool) for v in values):
        return "number"
    return "text"


def forwards(apps, schema_editor):
    Attribute = apps.get_model("inventory", "Attribute")
    Item = apps.get_model("inventory", "Item")
    seen: dict[tuple[int, str], list[object]] = {}
    for category_id, specs in Item.objects.values_list("category_id", "key_specs").iterator():
        for key, value in (specs or {}).items():
            if value not in (None, ""):
                seen.setdefault((category_id, key[:KEY_MAX]), []).append(value)
    kinds: dict[tuple[int, str], str] = {}
    for (category_id, key), values in sorted(seen.items()):
        kind = _kind(values)
        kinds[(category_id, key)] = kind
        if Attribute.objects.filter(category_id=category_id, internal_key=key).exists():
            continue
        last = (
            Attribute.objects.filter(category_id=category_id)
            .order_by("-display_order")
            .values_list("display_order", flat=True)
            .first()
        )
        Attribute.objects.create(
            category_id=category_id,
            internal_key=key,
            name=key.replace("_", " ").capitalize()[:100],
            data_type=kind,
            options=[],
            required=False,
            is_active=True,
            display_order=(last or 0) + 1,
        )
    for item in Item.objects.exclude(key_specs={}).iterator():
        current = dict(item.dynamic_attributes or {})
        attrs = dict(current)
        for key, value in (item.key_specs or {}).items():
            if value in (None, "") or key[:KEY_MAX] in attrs:
                continue
            kind = kinds.get((item.category_id, key[:KEY_MAX]), "text")
            attrs[key[:KEY_MAX]] = str(value) if kind == "text" and not isinstance(value, str) else value
        if attrs != current:
            # queryset update: writes only this column (no auto_now touch, no other table)
            Item.objects.filter(pk=item.pk).update(dynamic_attributes=attrs)


class Migration(migrations.Migration):
    dependencies = [("inventory", "0007_cr1_drop_legacy_item_fields")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]

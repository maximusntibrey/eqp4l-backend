"""CR18 (B18.1), step 2 of 2: Name and Brand become attributes of EVERY category. DATA MIGRATION: OWNER
APPROVAL (the owner approved CR18 on 2026-12-08 for local use; it must not run on staging or production
before the owner approves the release and a backup has been taken, tasks.md B18.1).

Forward, for every category (active or not):
- an attribute already keyed `name` or `brand` that is text or select is ADOPTED: made text, required, active,
  searchable and locked, labelled Name or Brand (stored values are strings, so they keep working);
- an attribute under that key of another type (number, boolean, ...) is renamed `<key>_old` and the values in
  the items of that category move to the new key, so the key is free;
- a missing attribute is created (text, required, active, searchable, shown in lists, locked) and placed first;
- every item of the category that has no typed Name gets its present item name as `dynamic_attributes.name`,
  so existing items keep their names. A Brand is never invented: items with no brand value stay without one
  (they can be sold and shown, but an edit that sends attribute values must add the brand).
Only the categories' attributes and the items' `dynamic_attributes` are written. `Item.name`, stock, ledger and
audit rows are never touched (a queryset update, no auto_now).

Reverse: removes nothing (values in `dynamic_attributes` stay; the locked flag is dropped by 0023's reverse).
"""

from django.db import migrations

KEYS = (("name", "Name"), ("brand", "Brand"))
TEXTLIKE = ("text", "select")


def forwards(apps, schema_editor):
    Category = apps.get_model("inventory", "Category")
    Attribute = apps.get_model("inventory", "Attribute")
    Item = apps.get_model("inventory", "Item")
    for category in Category.objects.all().order_by("pk"):
        attributes = Attribute.objects.filter(category=category)
        first = attributes.order_by("display_order").values_list("display_order", flat=True).first() or 1
        for index, (key, label) in enumerate(KEYS):
            order = first - len(KEYS) + index
            if attributes.filter(locked_role=key).exists():
                continue
            clash = attributes.filter(internal_key=key).first()
            if clash is not None and clash.data_type in TEXTLIKE:
                clash.name, clash.data_type, clash.options = label, "text", []
                clash.required = clash.is_active = clash.is_searchable = True
                clash.locked_role, clash.display_order = key, order
                clash.save()
                continue
            if clash is not None:
                moved = f"{key}_old"
                while attributes.filter(internal_key=moved).exists():
                    moved += "_"
                clash.internal_key = moved
                clash.save(update_fields=["internal_key"])
                for item in Item.objects.filter(category=category, dynamic_attributes__has_key=key):
                    values = dict(item.dynamic_attributes)
                    values[moved] = values.pop(key)
                    Item.objects.filter(pk=item.pk).update(dynamic_attributes=values)
            Attribute.objects.create(
                category=category,
                internal_key=key,
                name=label,
                data_type="text",
                options=[],
                required=True,
                is_active=True,
                display_order=order,
                is_searchable=True,
                show_in_list=True,
                locked_role=key,
            )
        for item in Item.objects.filter(category=category).iterator():
            values = dict(item.dynamic_attributes or {})
            if not str(values.get("name") or "").strip():
                values["name"] = item.name
                # queryset update: writes only this column (no auto_now touch, no other table)
                Item.objects.filter(pk=item.pk).update(dynamic_attributes=values)


class Migration(migrations.Migration):
    dependencies = [("inventory", "0023_cr18_locked_attributes")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]

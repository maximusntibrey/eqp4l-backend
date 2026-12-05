"""CR1 (B14.3), step 1 of 2: brand becomes an ordinary attribute. DATA MIGRATION: OWNER APPROVAL (B11.5).

Do not run on staging or production before the owner signs the dry-run report (tasks.md B11.5, B11.6). It has
only been run on the local dev and test databases.

Forward: `Item.brand` becomes optional, then for every category that has an item with a real brand (the
placeholder "Unbranded" is not a brand) one optional, searchable text attribute with the key `brand` is made
(an existing attribute `brand` is reused; if it is not text, select or multiselect the key `brand_name` is
used), and every such item gets the brand NAME in `dynamic_attributes`. A value already stored under that key
is never overwritten; a select attribute gets the name added to its options. Only the items and attributes
tables are written: stock, ledger and audit rows are never touched. The column and the Brand table are dropped
by 0019, which can be released separately after the counts are verified.

Reverse: every item gets a Brand row again from its `brand` value (or "Unbranded" when it has none), because
the old column was required. The attribute and the values in `dynamic_attributes` are left in place.
"""

import django.db.models.deletion
from django.db import migrations, models

PLACEHOLDER = "Unbranded"
KEY = "brand"
FALLBACK_KEY = "brand_name"
TEXTLIKE = ("text", "select", "multiselect")


def _attribute_for(Attribute, category_id):
    existing = Attribute.objects.filter(category_id=category_id, internal_key=KEY).first()
    if existing is not None and existing.data_type in TEXTLIKE:
        return existing
    key = KEY if existing is None else FALLBACK_KEY
    found = Attribute.objects.filter(category_id=category_id, internal_key=key).first()
    if found is not None:
        return found
    last = (
        Attribute.objects.filter(category_id=category_id)
        .order_by("-display_order")
        .values_list("display_order", flat=True)
        .first()
    )
    return Attribute.objects.create(
        category_id=category_id,
        internal_key=key,
        name="Brand",
        data_type="text",
        options=[],
        required=False,
        is_active=True,
        display_order=(last or 0) + 1,
        is_searchable=True,
        show_in_list=True,
    )


def forwards(apps, schema_editor):
    Attribute = apps.get_model("inventory", "Attribute")
    Item = apps.get_model("inventory", "Item")
    attributes: dict[int, object] = {}
    for item in Item.objects.select_related("brand").exclude(brand__name=PLACEHOLDER).exclude(brand=None).iterator():
        attribute = attributes.get(item.category_id)
        if attribute is None:
            attribute = attributes[item.category_id] = _attribute_for(Attribute, item.category_id)
        current = dict(item.dynamic_attributes or {})
        if attribute.internal_key in current:
            continue
        name = item.brand.name
        current[attribute.internal_key] = [name] if attribute.data_type == "multiselect" else name
        if attribute.data_type in ("select", "multiselect") and name not in attribute.options:
            attribute.options = [*attribute.options, name]
            attribute.save(update_fields=["options"])
        # queryset update: writes only this column (no auto_now touch, no other table)
        Item.objects.filter(pk=item.pk).update(dynamic_attributes=current)


def backwards(apps, schema_editor):
    Brand = apps.get_model("inventory", "Brand")
    Item = apps.get_model("inventory", "Item")
    Attribute = apps.get_model("inventory", "Attribute")
    keys: dict[int, str] = {}
    # `brand` is written last so it wins over the fallback key when a category has both
    for key in (FALLBACK_KEY, KEY):
        for a in Attribute.objects.filter(internal_key=key, data_type__in=TEXTLIKE):
            keys[a.category_id] = key
    cache: dict[str, object] = {}
    for item in Item.objects.filter(brand=None).iterator():
        value = (item.dynamic_attributes or {}).get(keys.get(item.category_id, KEY))
        if isinstance(value, list):
            value = value[0] if value else None
        name = (str(value).strip() if value else "")[:80] or PLACEHOLDER
        brand = cache.get(name) or Brand.objects.get_or_create(name=name)[0]
        cache[name] = brand
        Item.objects.filter(pk=item.pk).update(brand=brand)


class Migration(migrations.Migration):
    dependencies = [("inventory", "0017_cr8_min_price_nullable")]

    operations = [
        migrations.AlterField(
            model_name="item",
            name="brand",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="items",
                to="inventory.brand",
            ),
        ),
        migrations.RunPython(forwards, backwards),
    ]

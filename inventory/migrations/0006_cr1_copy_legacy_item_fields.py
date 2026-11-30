"""CR1 (B11.1), step 4 of 5: copy the legacy item fields into dynamic attributes before 0007 drops them.

For every category this creates AttributeDefinitions for subtype (select, options = that category's sub-type
names), model_name, mpn (text), condition (select) and grade (select), all optional. For every item it copies
the non-empty values into Item.dynamic_attributes (existing keys are never overwritten). Only the items table
and the attributes table are written: stock balances, ledger and audit rows are never touched.

Reverse: recreates Subtype rows from the subtype options and copies the values back into the legacy columns.
"""

from django.db import migrations

CONDITIONS = ["new", "refurbished", "used"]
GRADES = ["A", "B", "C"]


def forwards(apps, schema_editor):
    Category = apps.get_model("inventory", "Category")
    Attribute = apps.get_model("inventory", "Attribute")
    Subtype = apps.get_model("inventory", "Subtype")
    Item = apps.get_model("inventory", "Item")
    for category in Category.objects.all():
        subtype_names = list(
            Subtype.objects.filter(category=category).order_by("name").values_list("name", flat=True)
        )
        definitions = [
            ("subtype", "Sub-type", "select", subtype_names),
            ("model_name", "Model name", "text", []),
            ("mpn", "Manufacturer part number", "text", []),
            ("condition", "Condition", "select", CONDITIONS),
            ("grade", "Grade", "select", GRADES),
        ]
        for order, (key, name, data_type, options) in enumerate(definitions, start=1):
            Attribute.objects.get_or_create(
                category=category,
                internal_key=key,
                defaults={
                    "name": name,
                    "data_type": data_type,
                    "options": options,
                    "required": False,
                    "is_active": True,
                    "display_order": order,
                },
            )
    subtype_names_by_id = dict(Subtype.objects.values_list("id", "name"))
    for item in Item.objects.all().iterator():
        values = {
            "subtype": subtype_names_by_id.get(item.subtype_id),
            "model_name": item.model_name,
            "mpn": item.mpn,
            "condition": item.condition,
            "grade": item.grade,
        }
        current = dict(item.dynamic_attributes or {})
        attrs = dict(current)
        for key, value in values.items():
            if value not in (None, "") and key not in attrs:
                attrs[key] = value
        if attrs != current:
            # queryset update: writes only this column (no auto_now touch, no other table)
            Item.objects.filter(pk=item.pk).update(dynamic_attributes=attrs)


def backwards(apps, schema_editor):
    Attribute = apps.get_model("inventory", "Attribute")
    Subtype = apps.get_model("inventory", "Subtype")
    Item = apps.get_model("inventory", "Item")
    for attribute in Attribute.objects.filter(internal_key="subtype"):
        for name in attribute.options or []:
            Subtype.objects.get_or_create(category_id=attribute.category_id, name=name)
    ids = {(s.category_id, s.name): s.pk for s in Subtype.objects.all()}
    for item in Item.objects.all().iterator():
        attrs = item.dynamic_attributes or {}
        Item.objects.filter(pk=item.pk).update(
            subtype_id=ids.get((item.category_id, attrs.get("subtype"))),
            model_name=attrs.get("model_name") or "",
            mpn=attrs.get("mpn") or "",
            condition=attrs.get("condition") or "new",
            grade=attrs.get("grade") or None,
        )


class Migration(migrations.Migration):
    dependencies = [("inventory", "0005_cr1_category_key_unique")]

    operations = [migrations.RunPython(forwards, backwards)]

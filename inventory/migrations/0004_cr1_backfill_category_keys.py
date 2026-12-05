"""CR1 (B11.1), step 2 of 5: give every existing category a unique slug internal_key and a display order."""

from django.db import migrations
from django.utils.text import slugify


def backfill(apps, schema_editor):
    Category = apps.get_model("inventory", "Category")
    used: set[str] = set()
    for order, category in enumerate(Category.objects.order_by("id"), start=1):
        base = slugify(category.name)[:44] or "category"
        key, n = base, 2
        while key in used:
            key, n = f"{base}-{n}", n + 1
        used.add(key)
        category.internal_key = key
        category.display_order = order
        category.save(update_fields=["internal_key", "display_order"])


class Migration(migrations.Migration):
    dependencies = [("inventory", "0003_cr1_categories_attributes")]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]

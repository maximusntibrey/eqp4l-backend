"""BST6.1: give every item already online its readable address (data only; the columns are in 0004)."""

from django.db import migrations


def backfill_slugs(apps, schema_editor):
    """Every item already online gets its readable address (BST6.1), in id order so the result is repeatable."""
    from shop.slugs import candidate, slug_base

    Item = apps.get_model("inventory", "Item")
    ItemOnline = apps.get_model("shop", "ItemOnline")
    used = set(ItemOnline.objects.exclude(slug="").values_list("slug", flat=True))
    for item in Item.objects.filter(show_on_website=True).order_by("pk"):
        online, _ = ItemOnline.objects.get_or_create(item=item)
        if online.slug:
            continue
        brand = (getattr(item, "dynamic_attributes", None) or {}).get("brand")
        base = slug_base(item.name, brand if isinstance(brand, str) else None)
        n = 1
        while candidate(base, n) in used:
            n += 1
        online.slug = candidate(base, n)
        used.add(online.slug)
        online.save(update_fields=["slug"])


class Migration(migrations.Migration):
    dependencies = [("shop", "0004_bst6_1_store_design_fields")]

    operations = [migrations.RunPython(backfill_slugs, migrations.RunPython.noop)]

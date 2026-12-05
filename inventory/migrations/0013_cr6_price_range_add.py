"""B12.8 step 1: add the range columns beside `selling_price` and copy: existing price -> min = max.

Reversible (the maximum goes back into `selling_price`) and safe: a price that cannot become a range
(zero or less, 0 < min is the rule) stops the migration, naming the items, before anything is changed.
"""

from django.db import migrations, models
from django.db.models import F


def copy_forward(apps, schema_editor):
    price = apps.get_model("inventory", "ItemPrice")
    bad = list(price.objects.filter(selling_price__lte=0).order_by("item__sku").values_list("item__sku", flat=True))
    if bad:
        raise RuntimeError(
            "Cannot turn a price into a range when it is not above 0 (the rule is 0 < min <= max). "
            f"Items with such a price: {', '.join(bad)}. Set a real price or remove the price row, then migrate again."
        )
    price.objects.update(min_price=F("selling_price"), max_price=F("selling_price"))


def copy_back(apps, schema_editor):
    apps.get_model("inventory", "ItemPrice").objects.update(selling_price=F("max_price"))


class Migration(migrations.Migration):
    dependencies = [("inventory", "0012_cr1_items_attributes_gin")]

    operations = [
        migrations.AddField(
            model_name="itemprice",
            name="min_price",
            field=models.DecimalField(decimal_places=2, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name="itemprice",
            name="max_price",
            field=models.DecimalField(decimal_places=2, max_digits=12, null=True),
        ),
        migrations.AlterField(
            model_name="itemprice",
            name="selling_price",
            field=models.DecimalField(decimal_places=2, max_digits=12, null=True),
        ),
        migrations.RunPython(copy_forward, copy_back),
    ]

"""B13.17 (owner OQ-54, 2026-12-01): the minimum becomes optional and existing prices keep only a maximum.

Step 0013 copied every single price into min = max. The owner decided that an existing price must NOT silently
become a floor: the price is the maximum and the minimum stays empty until Super Admin or Warehouse Admin enter
it, and an item with no minimum cannot be sold (B13.7). Forward: allow NULL, then empty the minimum of every row
where it equals the maximum (these are the migrated rows). Reverse: copy the maximum back into every empty
minimum and require it again. A range that a person saved with min = max after 0013 is also emptied by the
forward step; none exists in production (0013 to 0016 have not run there), and a person re-enters it.
"""

from django.db import migrations, models
from django.db.models import F


def empty_migrated_minimums(apps, schema_editor):
    apps.get_model("inventory", "ItemPrice").objects.filter(min_price=F("max_price")).update(min_price=None)


def restore_minimums(apps, schema_editor):
    apps.get_model("inventory", "ItemPrice").objects.filter(min_price__isnull=True).update(min_price=F("max_price"))


class Migration(migrations.Migration):
    dependencies = [("inventory", "0016_cr6_branch_prices")]

    operations = [
        migrations.AlterField(
            model_name="itemprice",
            name="min_price",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True),
        ),
        migrations.RunPython(empty_migrated_minimums, restore_minimums),
    ]

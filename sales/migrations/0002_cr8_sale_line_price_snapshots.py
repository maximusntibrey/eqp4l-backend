"""B13.8 (CR8): each sale line keeps the maximum, the minimum, the actual price and the discount.

Existing lines were sold at one price with no range, so they are backfilled with min = max = the price charged
and a discount of 0 (owner decision CR8). Reverse drops the columns. The data copy runs before the columns become
required and checked, in separate operations.
"""

from django.db import migrations, models
from django.db.models import F


def backfill(apps, schema_editor):
    apps.get_model("sales", "SaleLine").objects.update(
        max_price_snapshot=F("unit_price"), min_price_snapshot=F("unit_price"), discount=0
    )


class Migration(migrations.Migration):
    dependencies = [("sales", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="saleline",
            name="max_price_snapshot",
            field=models.DecimalField(decimal_places=2, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name="saleline",
            name="min_price_snapshot",
            field=models.DecimalField(decimal_places=2, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name="saleline",
            name="discount",
            field=models.DecimalField(decimal_places=2, max_digits=12, null=True),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]

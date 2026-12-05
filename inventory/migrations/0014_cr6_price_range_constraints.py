"""B12.8 step 2 (its own transaction, after the data copy): the range columns become required and checked."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("inventory", "0013_cr6_price_range_add")]

    operations = [
        migrations.AlterField(
            model_name="itemprice",
            name="min_price",
            field=models.DecimalField(decimal_places=2, max_digits=12),
        ),
        migrations.AlterField(
            model_name="itemprice",
            name="max_price",
            field=models.DecimalField(decimal_places=2, max_digits=12),
        ),
        migrations.RemoveConstraint(model_name="itemprice", name="item_prices_non_negative"),
        migrations.AddConstraint(
            model_name="itemprice",
            constraint=models.CheckConstraint(condition=models.Q(("min_price__gt", 0)), name="item_prices_min_positive"),
        ),
        migrations.AddConstraint(
            model_name="itemprice",
            constraint=models.CheckConstraint(
                condition=models.Q(("max_price__gte", models.F("min_price"))), name="item_prices_min_le_max"
            ),
        ),
    ]

"""B13.8 step 2 (its own transaction, after the backfill): the snapshot columns become required and checked."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sales", "0002_cr8_sale_line_price_snapshots")]

    operations = [
        migrations.AlterField(
            model_name="saleline",
            name="max_price_snapshot",
            field=models.DecimalField(decimal_places=2, max_digits=12),
        ),
        migrations.AlterField(
            model_name="saleline",
            name="min_price_snapshot",
            field=models.DecimalField(decimal_places=2, max_digits=12),
        ),
        migrations.AlterField(
            model_name="saleline",
            name="discount",
            field=models.DecimalField(decimal_places=2, max_digits=12),
        ),
        migrations.AddConstraint(
            model_name="saleline",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("unit_price__gte", models.F("min_price_snapshot")),
                    ("unit_price__lte", models.F("max_price_snapshot")),
                ),
                name="sale_lines_price_within_snapshot",
            ),
        ),
        migrations.AddConstraint(
            model_name="saleline",
            constraint=models.CheckConstraint(
                condition=models.Q(("discount", models.F("max_price_snapshot") - models.F("unit_price"))),
                name="sale_lines_discount_is_max_minus_actual",
            ),
        ),
    ]

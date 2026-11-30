"""CR1 (B11.1), step 3 of 5: internal_key becomes required and unique; the display name is no longer unique."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("inventory", "0004_cr1_backfill_category_keys")]

    operations = [
        migrations.AlterField(
            model_name="category", name="internal_key", field=models.CharField(max_length=50, unique=True)
        ),
        migrations.AlterField(model_name="category", name="name", field=models.CharField(max_length=50)),
    ]

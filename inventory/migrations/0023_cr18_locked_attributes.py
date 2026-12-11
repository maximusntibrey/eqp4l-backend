"""CR18 (B18.1), step 1 of 2: the schema for the built-in Name and Brand attributes.

`Attribute.locked_role` is "name" or "brand" for the two locked attributes every category carries, else "".
One locked role per category (partial unique constraint). Nothing is backfilled here: 0024 does that.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("inventory", "0022_b15_7_price_requests")]

    operations = [
        migrations.AddField(
            model_name="attribute",
            name="locked_role",
            field=models.CharField(blank=True, default="", max_length=10),
        ),
        migrations.AddConstraint(
            model_name="attribute",
            constraint=models.UniqueConstraint(
                condition=models.Q(("locked_role", ""), _negated=True),
                fields=("category", "locked_role"),
                name="attributes_one_locked_role_per_category",
            ),
        ),
        migrations.AddConstraint(
            model_name="attribute",
            constraint=models.CheckConstraint(
                condition=models.Q(("locked_role__in", ["", "name", "brand"])),
                name="attributes_locked_role_valid",
            ),
        ),
    ]

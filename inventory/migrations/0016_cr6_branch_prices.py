"""B12.9: branch price overrides (one per item per branch, 0 < min <= max, reason required). New table only."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("branches", "0001_initial"),
        ("inventory", "0015_cr6_drop_selling_price"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="BranchPrice",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("min_price", models.DecimalField(decimal_places=2, max_digits=12)),
                ("max_price", models.DecimalField(decimal_places=2, max_digits=12)),
                ("reason", models.CharField(max_length=200)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "created_by",
                    models.ForeignKey(
                        blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, related_name="branch_prices", to="inventory.item"
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, related_name="+", to="branches.location"
                    ),
                ),
                (
                    "updated_by",
                    models.ForeignKey(
                        blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="branchprice",
            constraint=models.UniqueConstraint(fields=("item", "location"), name="branch_prices_one_per_item_branch"),
        ),
        migrations.AddConstraint(
            model_name="branchprice",
            constraint=models.CheckConstraint(condition=models.Q(("min_price__gt", 0)), name="branch_prices_min_positive"),
        ),
        migrations.AddConstraint(
            model_name="branchprice",
            constraint=models.CheckConstraint(
                condition=models.Q(("max_price__gte", models.F("min_price"))), name="branch_prices_min_le_max"
            ),
        ),
    ]

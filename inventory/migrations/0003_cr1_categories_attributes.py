"""CR1 (B11.1), step 1 of 5: additive schema only. Nothing is dropped here, so no data can be lost.

Adds Category.internal_key (nullable until 0004 backfills it), is_active, display_order, creates Attribute and
adds Item.dynamic_attributes. The legacy Subtype model and Item subtype, model_name, mpn, condition, grade stay
until 0007, after 0006 has copied their values into dynamic_attributes.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0002_import_batches_immutable"),
    ]

    operations = [
        migrations.AddField(
            model_name="category",
            name="internal_key",
            field=models.CharField(max_length=50, null=True),
        ),
        migrations.AddField(model_name="category", name="is_active", field=models.BooleanField(default=True)),
        migrations.AddField(model_name="category", name="display_order", field=models.IntegerField(default=0)),
        migrations.AlterModelOptions(
            name="category",
            options={"ordering": ["display_order", "name"], "verbose_name_plural": "categories"},
        ),
        migrations.CreateModel(
            name="Attribute",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("internal_key", models.CharField(max_length=50)),
                ("name", models.CharField(max_length=100)),
                (
                    "data_type",
                    models.CharField(
                        choices=[
                            ("text", "Text"),
                            ("number", "Number"),
                            ("decimal", "Decimal"),
                            ("boolean", "Boolean"),
                            ("select", "Select"),
                            ("multiselect", "Multiselect"),
                        ],
                        max_length=20,
                    ),
                ),
                ("options", models.JSONField(blank=True, default=list)),
                ("required", models.BooleanField(default=False)),
                ("is_active", models.BooleanField(default=True)),
                ("display_order", models.IntegerField(default=0)),
                (
                    "category",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="attributes",
                        to="inventory.category",
                    ),
                ),
            ],
            options={
                "ordering": ["display_order", "name"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("category", "internal_key"), name="attributes_unique_key_per_category"
                    )
                ],
            },
        ),
        migrations.AddField(
            model_name="item",
            name="dynamic_attributes",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]

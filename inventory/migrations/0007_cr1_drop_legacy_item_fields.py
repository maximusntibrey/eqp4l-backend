"""CR1 (B11.1), step 5 of 5: drop the Subtype model and Item subtype, model_name, mpn, condition, grade.

Runs only after 0006 has copied their values into Item.dynamic_attributes.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("inventory", "0006_cr1_copy_legacy_item_fields")]

    operations = [
        migrations.RemoveConstraint(model_name="item", name="items_condition_valid"),
        migrations.RemoveConstraint(model_name="item", name="items_grade_valid"),
        migrations.RemoveField(model_name="item", name="subtype"),
        migrations.RemoveField(model_name="item", name="model_name"),
        migrations.RemoveField(model_name="item", name="mpn"),
        migrations.RemoveField(model_name="item", name="condition"),
        migrations.RemoveField(model_name="item", name="grade"),
        migrations.RemoveConstraint(model_name="subtype", name="subtypes_unique_name"),
        migrations.DeleteModel(name="Subtype"),
    ]

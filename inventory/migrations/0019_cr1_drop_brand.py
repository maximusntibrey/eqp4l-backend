"""CR1 (B14.3, B13.4), step 2 of 2: drop `Item.brand` and the Brand table. Needs 0018 verified first.

Release separately after the counts of 0018 are checked against the dry-run report (OWNER APPROVAL, B11.5).
Reverse: re-creates the Brand table and the (optional) column; 0018's reverse then fills them.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("inventory", "0018_cr1_brand_to_attribute")]

    operations = [
        migrations.RemoveField(model_name="item", name="brand"),
        migrations.DeleteModel(name="Brand"),
    ]

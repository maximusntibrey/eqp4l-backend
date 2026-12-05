"""B12.8 step 3: `selling_price` leaves the table; the model keeps a read-only property alias of the maximum.

Reverse re-adds the nullable column; 0013's reverse fills it from `max_price`.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("inventory", "0014_cr6_price_range_constraints")]

    operations = [migrations.RemoveField(model_name="itemprice", name="selling_price")]

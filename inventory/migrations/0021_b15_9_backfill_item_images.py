"""B15.9: every item's single image becomes its first ItemImage row (reversible: the rows are dropped)."""

from django.db import migrations


def forwards(apps, schema_editor):
    Item = apps.get_model("inventory", "Item")
    ItemImage = apps.get_model("inventory", "ItemImage")
    rows = [ItemImage(item_id=i.pk, path=i.image, position=0) for i in Item.objects.exclude(image="").iterator()]
    ItemImage.objects.bulk_create(rows, batch_size=500)


def backwards(apps, schema_editor):
    apps.get_model("inventory", "ItemImage").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("inventory", "0020_b15_8_price_windows_b15_9_images")]
    operations = [migrations.RunPython(forwards, backwards)]

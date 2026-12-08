from django.db import migrations


def add_role(apps, schema_editor):
    """CR17 (BST1.1). Idempotent: post_migrate (config/reference_data.py) would also create the row."""
    apps.get_model("roles", "Role").objects.get_or_create(
        code="website_admin", defaults={"name": "Website Admin"}
    )


def remove_role(apps, schema_editor):
    """Reverse: refuse while any user holds the role, else drop the unused row."""
    Role = apps.get_model("roles", "Role")
    role = Role.objects.filter(code="website_admin").first()
    if role is None:
        return
    held = role.user_roles.count()
    if held:
        raise RuntimeError(f"Cannot reverse: {held} user(s) hold the website_admin role. Reassign them first.")
    role.delete()


class Migration(migrations.Migration):
    dependencies = [("roles", "0002_central_warehouse_role")]

    operations = [migrations.RunPython(add_role, remove_role)]

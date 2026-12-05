"""B14.1: store where the acting user belongs, so the log is scoped by actor. Nullable; reversible; no row touched.

Rows written before this migration keep a null actor_location; the query falls back to the actor's current
place for them (audit.queries), so the append-only table is never updated.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0003_audit_location_occurred_index"),
        ("branches", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="auditevent",
            name="actor_location",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+",
                to="branches.location",
            ),
        ),
        migrations.AddIndex(
            model_name="auditevent",
            index=models.Index(fields=["actor_location", "occurred_at"], name="audit_actor_loc_idx"),
        ),
    ]

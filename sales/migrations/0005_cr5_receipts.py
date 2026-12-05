"""B14.11: receipt numbers and frozen receipt snapshots. The receipts table is append-only (trigger)."""

import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sales", "0004_cr5_customers")]

    operations = [
        migrations.CreateModel(
            name="ReceiptCounter",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("series", models.CharField(max_length=20, unique=True)),
                ("last_number", models.BigIntegerField(default=0)),
            ],
        ),
        migrations.CreateModel(
            name="Receipt",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("number", models.CharField(max_length=20, unique=True)),
                ("sequence", models.BigIntegerField()),
                (
                    "kind",
                    models.CharField(
                        choices=[("receipt", "Receipt"), ("credit_note", "Credit Note")],
                        default="receipt",
                        max_length=20,
                    ),
                ),
                ("snapshot", models.JSONField()),
                ("issued_at", models.DateTimeField(default=django.utils.timezone.now)),
                (
                    "sale",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, related_name="receipts", to="sales.sale"
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="receipt",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind__in", ["receipt", "credit_note"])), name="receipts_kind_valid"
            ),
        ),
        migrations.AddConstraint(
            model_name="receipt",
            constraint=models.UniqueConstraint(fields=("kind", "sequence"), name="receipts_unique_sequence_per_kind"),
        ),
        migrations.AddConstraint(
            model_name="receipt",
            constraint=models.UniqueConstraint(fields=("sale", "kind"), name="receipts_one_per_sale_and_kind"),
        ),
        migrations.RunSQL(
            sql=[
                """CREATE OR REPLACE FUNCTION forbid_modification() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'table % is append-only: % is not allowed', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;""",
                "CREATE TRIGGER sales_receipt_append_only_rows BEFORE UPDATE OR DELETE ON sales_receipt "
                "FOR EACH ROW EXECUTE FUNCTION forbid_modification();",
                "CREATE TRIGGER sales_receipt_append_only_truncate BEFORE TRUNCATE ON sales_receipt "
                "FOR EACH STATEMENT EXECUTE FUNCTION forbid_modification();",
            ],
            reverse_sql=[
                "DROP TRIGGER sales_receipt_append_only_rows ON sales_receipt;",
                "DROP TRIGGER sales_receipt_append_only_truncate ON sales_receipt;",
            ],
        ),
    ]

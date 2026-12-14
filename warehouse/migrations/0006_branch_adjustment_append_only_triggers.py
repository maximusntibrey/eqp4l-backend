"""Layer 2 of the append-only rule (ERD s4) for the branch adjustment request, its lines and its decision (B16.1): the
database rejects UPDATE, DELETE and TRUNCATE on them."""

from django.db import migrations

FUNCTION = """CREATE OR REPLACE FUNCTION forbid_modification() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'table % is append-only: % is not allowed', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;"""

TABLES = ["warehouse_adjustmentrequest", "warehouse_adjustmentrequestline", "warehouse_adjustmentdecision"]


def forward() -> list[str]:
    sql = [FUNCTION]
    for t in TABLES:
        sql.append(
            f"CREATE TRIGGER {t}_append_only_rows BEFORE UPDATE OR DELETE ON {t} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_modification();"
        )
        sql.append(
            f"CREATE TRIGGER {t}_append_only_truncate BEFORE TRUNCATE ON {t} "
            "FOR EACH STATEMENT EXECUTE FUNCTION forbid_modification();"
        )
    return sql


def backward() -> list[str]:
    sql = []
    for t in TABLES:
        sql.append(f"DROP TRIGGER {t}_append_only_rows ON {t};")
        sql.append(f"DROP TRIGGER {t}_append_only_truncate ON {t};")
    return sql


class Migration(migrations.Migration):
    dependencies = [("warehouse", "0005_b16_branch_adjustments")]
    operations = [migrations.RunSQL(sql=forward(), reverse_sql=backward())]

"""CR13 (B17.4), data half: existing Warehouse Admins and Branch Admins get WA-#### and BA-#### login IDs.

Owner decision 2026-12-08: RENAME existing users. Take a database backup first (scripts/backup.sh); the
rename is approved for deploy WITH the release and must not run on staging or production before that.

What it does, per user holding a USR- ID and the Warehouse Admin or Branch Admin role (Super Admin keeps
SA-; a user holding both Super Admin and another role is a Super Admin):
- takes the next number of the WA or BA counter (oldest account first, so the order is stable);
- stores the old ID in `accounts_retiredloginid` (unique and append-only: never issued again, still resolves
  to the person for old receipts and audit rows);
- writes the new ID, with the immutability trigger switched off for that one UPDATE only through
  `app.login_id_rename` (transaction-local, reset right after);
- writes one `login_id_changed` audit event with before and after.
Passwords, sessions, roles, locations and every foreign key (they point at the user's primary key) are
untouched. Audit rows and frozen receipts keep the old ID text on purpose: they are history.
Reverse: puts the retired IDs back. The WA and BA counters stay where they are (they never go down) and the
retired rows stay (append-only). Applying again reuses each existing retired row and its new ID.
"""

from django.db import migrations
from django.utils import timezone

PRIORITY = [("super_admin", "SA"), ("warehouse_admin", "WA"), ("branch_admin", "BA")]


def _switch(schema_editor, state: str) -> None:
    schema_editor.execute("SELECT set_config('app.login_id_rename', %s, true)", [state])


def forward(apps, schema_editor) -> None:
    User = apps.get_model("accounts", "User")
    Sequence = apps.get_model("accounts", "LoginIdSequence")
    Retired = apps.get_model("accounts", "RetiredLoginId")
    UserRole = apps.get_model("roles", "UserRole")
    Audit = apps.get_model("audit", "AuditEvent")
    codes: dict[int, set[str]] = {}
    for user_id, code in UserRole.objects.values_list("user_id", "role__code"):
        codes.setdefault(user_id, set()).add(code)
    for user in User.objects.filter(login_id__startswith="USR-").order_by("pk"):
        held = codes.get(user.pk, set())
        prefix = next((p for code, p in PRIORITY if code in held), "USR")
        if prefix in ("USR", "SA"):
            continue  # SA IDs were already issued to Super Admins; nothing else to rename
        old = user.login_id
        # re-applied after a reverse: the retired row (append-only) is still there, so reuse its new ID
        existing = Retired.objects.filter(login_id=old, user=user).first()
        if existing is not None:
            new = existing.replaced_by
        else:
            seq, _ = Sequence.objects.get_or_create(prefix=prefix)
            seq.last_number += 1
            seq.save(update_fields=["last_number"])
            new = f"{prefix}-{seq.last_number:04d}"
            Retired.objects.create(login_id=old, user=user, replaced_by=new)
        _switch(schema_editor, "on")
        User.objects.filter(pk=user.pk).update(login_id=new)
        _switch(schema_editor, "off")
        Audit.objects.create(
            occurred_at=timezone.now(),
            actor_login_id="system",
            action="login_id_changed",
            target_type="user",
            target_ref=new,
            before_values={"login_id": old, "reason": "CR13 rename"},
            after_values={"login_id": new},
        )


def backward(apps, schema_editor) -> None:
    User = apps.get_model("accounts", "User")
    Retired = apps.get_model("accounts", "RetiredLoginId")
    for row in Retired.objects.order_by("pk"):
        _switch(schema_editor, "on")
        User.objects.filter(pk=row.user_id, login_id=row.replaced_by).update(login_id=row.login_id)
        _switch(schema_editor, "off")


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0006_b17_4_wa_ba_login_ids"),
        ("roles", "0001_initial"),
        ("audit", "0004_audit_actor_location"),
    ]
    operations = [migrations.RunPython(forward, backward)]

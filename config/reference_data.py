"""Fixed reference rows, created after every migrate (and every test flush): roles, ID counters and
payment methods. Idempotent get_or_create. Categories, attributes, items and users are business data: a fresh
database has none (CR1, B12.2); admins create categories through the API and dev data comes from seed_dev.
"""

from typing import Any

from django.apps import apps


def ensure_reference_data(using: str = "default", **kwargs: Any) -> None:
    from accounts.models import LoginIdSequence
    from roles.constants import ROLE_NAMES
    from roles.models import Role
    from sales.models import PaymentMethod

    if not apps.is_installed("accounts"):
        return
    for code, name in ROLE_NAMES.items():
        Role.objects.using(using).get_or_create(code=code, defaults={"name": name})
    for prefix in ("SA", "WA", "BA", "USR"):
        LoginIdSequence.objects.using(using).get_or_create(prefix=prefix)
    for code, name in (("cash", "Cash"), ("mobile_money", "Mobile money"), ("card", "Card")):
        PaymentMethod.objects.using(using).get_or_create(code=code, defaults={"name": name})
    ensure_service_types(using)


DEFAULT_SERVICE_TYPES = (
    ("Repair", "Fix a fault on a customer's device.", 30),
    ("Installation", "Install an operating system, software or hardware.", 0),
    ("Diagnostics", "Find out what is wrong with a device.", 0),
    ("Data transfer", "Move files to a new or repaired device.", 0),
    ("Upgrade", "Add or replace parts to make a device faster.", 30),
    ("Cleaning", "Clean the inside and outside of a device.", 0),
    ("Other", "Any other service.", 0),
)


def ensure_service_types(using: str = "default") -> None:
    """The starting service catalogue (plan 3.2). Created once by name; later edits are never overwritten."""
    from django.db.models.functions import Lower

    from services.models import ServiceType

    if not apps.is_installed("services"):
        return
    from django.db import connections

    if ServiceType._meta.db_table not in connections[using].introspection.table_names():
        return  # a migration test rolled the schema back to before the services tables
    qs = ServiceType.objects.using(using)
    if qs.exists():
        return  # an admin owns the catalogue from the first row on (no resurrecting a deleted default)
    for name, description, warranty in DEFAULT_SERVICE_TYPES:
        if not qs.annotate(n=Lower("name")).filter(n=name.lower()).exists():
            qs.create(name=name, description=description, default_warranty_days=warranty)

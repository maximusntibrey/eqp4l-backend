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

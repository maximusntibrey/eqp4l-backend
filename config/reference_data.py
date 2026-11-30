"""Fixed reference rows, created after every migrate (and every test flush): roles, ID counters,
categories and payment methods. Idempotent get_or_create; business data (items, users) is not seeded here.
"""

from typing import Any

from django.apps import apps


def ensure_reference_data(using: str = "default", **kwargs: Any) -> None:
    from accounts.models import LoginIdSequence
    from inventory.models import Category
    from roles.constants import ROLE_NAMES
    from roles.models import Role
    from sales.models import PaymentMethod

    if not apps.is_installed("accounts"):
        return
    for code, name in ROLE_NAMES.items():
        Role.objects.using(using).get_or_create(code=code, defaults={"name": name})
    for prefix in ("SA", "USR"):
        LoginIdSequence.objects.using(using).get_or_create(prefix=prefix)
    categories = [
        ("laptop", "Laptop", 1),
        ("laptop-part", "Laptop Part", 2),
        ("accessory", "Accessory", 3),
    ]
    for internal_key, name, display_order in categories:
        Category.objects.using(using).get_or_create(
            internal_key=internal_key,
            defaults={"name": name, "display_order": display_order, "is_active": True},
        )
    for code, name in (("cash", "Cash"), ("mobile_money", "Mobile money"), ("card", "Card")):
        PaymentMethod.objects.using(using).get_or_create(code=code, defaults={"name": name})

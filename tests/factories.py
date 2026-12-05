"""Shared test data builders (B12.2). A fresh database has no categories, so tests make their own.

`category("Laptop")` is get-or-create by name, so several fixtures in one test share the row.
"""

from typing import Any

from django.utils.text import slugify

from inventory.models import Attribute, Category

# (internal_key, data_type, required, options): a laptop-like schema for tests that need required attributes
SAMPLE_ATTRIBUTES: list[tuple[str, str, bool, list[str]]] = [
    ("processor", "text", True, []),
    ("ram_gb", "number", True, []),
    ("storage_gb", "number", True, []),
    ("storage_type", "select", True, ["NVMe SSD", "SATA SSD", "HDD", "eMMC"]),
    ("screen_size_in", "decimal", False, []),
    ("touchscreen", "boolean", False, []),
    ("os", "text", False, []),
    ("colour", "text", False, []),
]


def category(name: str = "Laptop", **extra: Any) -> Category:
    found = Category.objects.filter(name__iexact=name).first()
    if found is not None:
        return found
    values = {"display_order": Category.objects.count() + 1, **extra}
    return Category.objects.create(internal_key=slugify(name), name=name, **values)


def attribute(cat: Category, key: str, kind: str = "text", **over: Any) -> Attribute:
    existing = Attribute.objects.filter(category=cat, internal_key=key).first()
    if existing is not None:
        return existing
    values: dict[str, Any] = {
        "name": key.replace("_", " ").title(),
        "data_type": kind,
        "display_order": cat.attributes.count() + 1,
        **over,
    }
    return Attribute.objects.create(category=cat, internal_key=key, **values)


def laptop() -> Category:
    """The category "Laptop" with the sample attributes (some required to activate an item)."""
    cat = category("Laptop")
    for key, kind, required, options in SAMPLE_ATTRIBUTES:
        attribute(cat, key, kind, required=required, options=options)
    return cat

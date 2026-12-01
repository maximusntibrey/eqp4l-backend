"""B12.4 (CR1): a GIN index on items.dynamic_attributes serves attribute filters (storage decision D1).

10,000 items are loaded in bulk; the planner must use the index for an equality / contains filter on an
attribute value, and the answer must be right.
"""

from typing import Any

import pytest
from django.db import connection

from inventory.models import Brand, Item
from tests import factories

INDEX = "items_dynamic_attrs_gin"
COUNT = 10_000
RARE_EVERY = 1000  # one item in 1000 has the rare colour: selective enough for the planner
COLOURS = ["red", "blue", "green", "black", "white", "silver", "gold", "pink", "grey", "teal"]


@pytest.fixture
def many_items(db: None) -> dict[str, Any]:
    category = factories.category("Bulk")
    brand = Brand.objects.create(name="Bulk brand")
    Item.objects.bulk_create(
        Item(
            sku=f"BULK-{n:05d}",
            name=f"Bulk item {n}",
            category=category,
            brand=brand,
            dynamic_attributes={
                "colour": COLOURS[n % len(COLOURS)] if n % RARE_EVERY else "rare",
                "ram_gb": 4 * (1 + n % 8),
                "ports": ["usb-a", "hdmi"] if n % 2 else ["usb-c"],
            },
        )
        for n in range(COUNT)
    )
    with connection.cursor() as cursor:
        # a bulk load sits in the GIN pending list, which inflates the planner's cost until it is merged
        # (autovacuum does this in production); merge it so the plan reflects the steady state
        cursor.execute("SELECT gin_clean_pending_list(%s::regclass)", [INDEX])
        cursor.execute("ANALYZE inventory_item")
    return {"category": category}


def plan(queryset: Any) -> str:
    return str(queryset.explain())


def test_the_index_exists_on_the_jsonb_column_with_the_containment_operator_class(db: None) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT indexdef FROM pg_indexes WHERE indexname = %s", [INDEX])
        rows = cursor.fetchall()
    assert len(rows) == 1
    definition = rows[0][0].lower()
    assert "using gin" in definition and "dynamic_attributes" in definition and "jsonb_path_ops" in definition


def test_an_equality_filter_on_a_rare_value_uses_the_index_on_10k_items(many_items: dict[str, Any]) -> None:
    queryset = Item.objects.filter(dynamic_attributes__contains={"colour": "rare"})
    text = plan(queryset)
    assert INDEX in text, text
    assert queryset.count() == COUNT // RARE_EVERY


def test_a_multi_select_contains_filter_uses_the_index_when_selective(many_items: dict[str, Any]) -> None:
    queryset = Item.objects.filter(dynamic_attributes__contains={"colour": "rare", "ports": ["usb-c"]})
    assert INDEX in plan(queryset)
    assert queryset.count() == COUNT // RARE_EVERY  # rare items are even-numbered, so they have usb-c
    nothing = Item.objects.filter(dynamic_attributes__contains={"colour": "rare", "ports": ["hdmi"]})
    assert nothing.count() == 0


def test_filters_answer_correctly_for_every_value_kind(many_items: dict[str, Any]) -> None:
    assert Item.objects.filter(dynamic_attributes__contains={"ram_gb": 8}).count() == len(
        [n for n in range(COUNT) if 4 * (1 + n % 8) == 8]
    )
    assert Item.objects.filter(dynamic_attributes__contains={"ports": ["hdmi"]}).count() == COUNT // 2
    assert Item.objects.filter(dynamic_attributes__contains={"colour": "nope"}).count() == 0


def test_writes_stay_correct_with_the_index_in_place(db: None) -> None:
    brand = Brand.objects.create(name="B")
    item = Item.objects.create(
        sku="IDX-1", name="I", category=factories.category("Idx"), brand=brand, dynamic_attributes={"a": 1}
    )
    Item.objects.filter(pk=item.pk).update(dynamic_attributes={"a": 2, "b": ["x", "y"]})
    item.refresh_from_db()
    assert item.dynamic_attributes == {"a": 2, "b": ["x", "y"]}
    assert Item.objects.filter(dynamic_attributes__contains={"b": ["y"]}).count() == 1

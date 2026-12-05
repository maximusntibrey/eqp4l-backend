"""B13.13 (CR1): item search and attribute filters, and the show_in_list columns of the item list.

Every data type, role, bad input, the SQL the filters produce (the GIN index is used) and the columns.
"""

from typing import Any

import pytest
from django.db import connection

from inventory.item_search import apply_attribute_filters
from inventory.models import Category, Item
from tests import factories
from tests.api import client_as

ITEMS = "/api/v1/items/"
ROLES = ["sa", "wa", "ba", "fs", "cw"]


@pytest.fixture
def shop(db: None) -> dict[str, Any]:
    cat = factories.category("Phone")
    for key, kind, extra in (
        ("brand", "text", {"is_searchable": True, "show_in_list": True}),
        ("ram_gb", "number", {"is_searchable": True, "show_in_list": True, "unit": "GB"}),
        ("screen_in", "decimal", {"is_searchable": True}),
        ("five_g", "boolean", {"is_searchable": True}),
        ("colour", "select", {"is_searchable": True, "options": ["Black", "Blue", "Red"]}),
        ("ports", "multiselect", {"is_searchable": True, "options": ["usb-c", "jack", "sd"]}),
        ("released", "date", {"is_searchable": True}),
        ("notes", "text", {}),  # NOT searchable
    ):
        factories.attribute(cat, key, kind, **extra)
    rows = {
        "a": {"brand": "Samsung", "ram_gb": 8, "screen_in": "6.1", "five_g": True, "colour": "Black"},
        "b": {"brand": "Apple", "ram_gb": 4, "screen_in": "6.7", "five_g": False, "colour": "Blue"},
        "c": {"brand": "samsung", "ram_gb": 16, "screen_in": "5.5", "colour": "Red", "notes": "secret"},
    }
    rows["a"].update(ports=["usb-c", "jack"], released="2024-03-01")
    rows["b"].update(ports=["usb-c"], released="2023-12-31")
    rows["c"].update(ports=["usb-c", "jack", "sd"], released="2025-01-15")
    items = {
        k: Item.objects.create(sku=f"P-{k.upper()}", name=f"Phone {k}", category=cat, dynamic_attributes=v)
        for k, v in rows.items()
    }
    return {"cat": cat, "items": items}


def skus(client: Any, **params: Any) -> list[str]:
    response = client.get(ITEMS, params)
    assert response.status_code == 200, response.content
    return sorted(r["sku"] for r in response.json()["results"])


def refused(client: Any, **params: Any) -> Any:
    response = client.get(ITEMS, params)
    assert response.status_code == 400, response.content
    assert response.json()["code"] == "validation_error"
    return response.json()


# ---- equals, ranges and contains for every data type ----------------------------------------------------


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"attr[brand]": "samsung"}, ["P-A", "P-C"]),  # text: equals in any letter case
        ({"attr[brand]": "sams"}, []),  # not a contains
        ({"attr[ram_gb]": "8"}, ["P-A"]),  # number equals
        ({"attr[ram_gb][min]": "8"}, ["P-A", "P-C"]),  # inclusive
        ({"attr[ram_gb][max]": "8"}, ["P-A", "P-B"]),
        ({"attr[ram_gb][min]": "5", "attr[ram_gb][max]": "15"}, ["P-A"]),
        ({"attr[screen_in]": "6.1"}, ["P-A"]),  # decimal equals (exact)
        ({"attr[screen_in][min]": "6"}, ["P-A", "P-B"]),
        ({"attr[screen_in][max]": "5.5"}, ["P-C"]),
        ({"attr[five_g]": "true"}, ["P-A"]),
        ({"attr[five_g]": "false"}, ["P-B"]),
        ({"attr[colour]": "Blue"}, ["P-B"]),  # select: one of
        ({"attr[colour]": ["Blue", "Red"]}, ["P-B", "P-C"]),
        ({"attr[ports]": "jack"}, ["P-A", "P-C"]),  # multiselect: holds every value given
        ({"attr[ports]": ["jack", "sd"]}, ["P-C"]),
        ({"attr[released]": "2024-03-01"}, ["P-A"]),  # date
        ({"attr[released][min]": "2024-01-01"}, ["P-A", "P-C"]),
        ({"attr[released][max]": "2024-03-01"}, ["P-A", "P-B"]),
        ({"attr[brand]": "samsung", "attr[ram_gb][min]": "10"}, ["P-C"]),  # filters combine (and)
        ({"attr[brand]": "samsung", "q": "Phone a"}, ["P-A"]),
    ],
)
def test_every_data_type_filters_correctly(
    params: dict[str, Any], expected: list[str], shop: Any, users: Any
) -> None:
    assert skus(client_as(users["ba"]), **params) == expected


def test_category_status_and_text_search_still_work_with_filters(shop: Any, users: Any) -> None:
    other = factories.category("Cable")
    Item.objects.create(sku="C-1", name="Cable", category=other, dynamic_attributes={"brand": "Samsung"})
    sa = client_as(users["sa"])
    assert skus(sa, category_id=shop["cat"].pk, **{"attr[brand]": "samsung"}) == ["P-A", "P-C"]
    assert skus(sa, q="apple") == ["P-B"]  # a searchable attribute value
    assert skus(sa, q="secret") == []  # a value of an attribute that is not searchable
    assert skus(sa, q="P-B") == ["P-B"] and skus(sa, status="active") == []


def test_a_key_in_two_categories_with_different_types_needs_the_category(shop: Any, users: Any) -> None:
    other = factories.category("Cable")
    factories.attribute(other, "ram_gb", "text", is_searchable=True)
    sa = client_as(users["sa"])
    body = refused(sa, **{"attr[ram_gb]": "8"})
    assert body["errors"][0]["field"] == "attr[ram_gb]" and "category_id" in body["errors"][0]["message"]
    assert skus(sa, category_id=shop["cat"].pk, **{"attr[ram_gb]": "8"}) == ["P-A"]


def test_the_same_type_in_two_categories_filters_across_both(shop: Any, users: Any) -> None:
    other = factories.category("Tablet")
    factories.attribute(other, "ram_gb", "number", is_searchable=True)
    Item.objects.create(sku="T-1", name="Tab", category=other, dynamic_attributes={"ram_gb": 8})
    assert skus(client_as(users["sa"]), **{"attr[ram_gb]": "8"}) == ["P-A", "T-1"]


# ---- bad input -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"attr[nope]": "x"}, "attr[nope]"),  # unknown key
        ({"attr[notes]": "secret"}, "attr[notes]"),  # known but not searchable
        ({"attr[ram_gb]": "lots"}, "attr[ram_gb]"),
        ({"attr[ram_gb][min]": "x"}, "attr[ram_gb][min]"),
        ({"attr[screen_in][max]": "1e999"}, "attr[screen_in][max]"),
        ({"attr[five_g]": "maybe"}, "attr[five_g]"),
        ({"attr[five_g]": ["true", "false"]}, "attr[five_g]"),
        ({"attr[released]": "31/12/2024"}, "attr[released]"),
        ({"attr[released][min]": "2024-02-30"}, "attr[released][min]"),
        ({"attr[brand][min]": "a"}, "attr[brand][min]"),  # a range needs number, decimal or date
        ({"attr[colour][max]": "a"}, "attr[colour][max]"),
        ({"attr[ram_gb][avg]": "1"}, "attr[ram_gb][avg]"),  # not min or max
        ({"attr": "x"}, "attr"),
        ({"attr[ram gb]": "1"}, "attr[ram gb]"),
    ],
)
def test_bad_filter_input_is_the_standard_error_naming_the_parameter(
    params: dict[str, Any], field: str, shop: Any, users: Any
) -> None:
    body = refused(client_as(users["sa"]), **params)
    assert field in [e["field"] for e in body["errors"]]


def test_too_many_filters_are_refused(shop: Any, users: Any) -> None:
    body = refused(client_as(users["sa"]), **{f"attr[k{i}]": "1" for i in range(11)})
    assert body["errors"][0]["field"] == "attr" and "At most" in body["errors"][0]["message"]


def test_an_injection_like_key_or_value_is_only_data(shop: Any, users: Any) -> None:
    sa = client_as(users["sa"])
    refused(sa, **{"attr[brand'; DROP TABLE inventory_item;--]": "x"})
    assert skus(sa, **{"attr[brand]": "x' OR '1'='1"}) == []
    assert skus(sa, q="'; DROP TABLE inventory_item;--") == []
    assert Item.objects.count() == 3


def test_a_stored_non_numeric_text_never_breaks_a_numeric_range(shop: Any, users: Any) -> None:
    other = factories.category("Odd")
    factories.attribute(other, "ram_gb", "number", is_searchable=True)
    Item.objects.create(sku="ODD-1", name="o", category=other, dynamic_attributes={"ram_gb": "n/a"})
    assert skus(client_as(users["sa"]), **{"attr[ram_gb][min]": "5"}) == ["P-A", "P-C"]


# ---- every role may search and filter ---------------------------------------------------------------------


@pytest.mark.parametrize("role", ROLES)
def test_every_role_can_filter(role: str, shop: Any, users: Any, locations: Any) -> None:
    client = client_as(users[role])
    if role == "fs":
        client.put("/api/v1/working-branch/", {"branch_id": locations["a"].pk}, format="json",
                   HTTP_IDEMPOTENCY_KEY="22222222-2222-4222-8222-222222222222")  # fmt: skip
    assert skus(client, **{"attr[brand]": "apple"}) == ["P-B"]
    costed = client.get("/api/v1/costed-items/", {"attr[brand]": "apple"})
    assert costed.status_code == (200 if role in ("sa", "wa") else 403)
    if role in ("sa", "wa"):
        assert [r["sku"] for r in costed.json()["results"]] == ["P-B"]


# ---- list columns (show_in_list) ---------------------------------------------------------------------------


def test_the_list_returns_the_show_in_list_columns_of_each_category(shop: Any, users: Any) -> None:
    other = factories.category("Cable")
    factories.attribute(other, "length_m", "decimal", show_in_list=True)
    Item.objects.create(sku="C-1", name="Cable", category=other, dynamic_attributes={"length_m": "1.5"})
    rows = {r["sku"]: r for r in client_as(users["fs"]).get(ITEMS).json()["results"]}
    assert rows["P-A"]["list_columns"] == [
        {"key": "brand", "name": "Brand", "data_type": "text", "unit": "", "value": "Samsung"},
        {"key": "ram_gb", "name": "Ram Gb", "data_type": "number", "unit": "GB", "value": 8},
    ]
    assert [c["key"] for c in rows["C-1"]["list_columns"]] == ["length_m"]
    assert rows["C-1"]["list_columns"][0]["value"] == "1.5"
    # only attributes marked show_in_list, and a missing value is null
    Item.objects.create(sku="P-D", name="d", category=shop["cat"], dynamic_attributes={})
    fresh = {r["sku"]: r for r in client_as(users["sa"]).get(ITEMS).json()["results"]}
    assert [c["value"] for c in fresh["P-D"]["list_columns"]] == [None, None]


def test_a_deactivated_or_unflagged_attribute_is_not_a_column(shop: Any, users: Any) -> None:
    from inventory.models import Attribute

    Attribute.objects.filter(category=shop["cat"], internal_key="ram_gb").update(is_active=False)
    Attribute.objects.filter(category=shop["cat"], internal_key="brand").update(show_in_list=False)
    row = client_as(users["sa"]).get(ITEMS).json()["results"][0]
    assert row["list_columns"] == []
    detail = client_as(users["sa"]).get(f"{ITEMS}{row['id']}/").json()
    assert detail["list_columns"] == []


def test_the_item_list_makes_a_constant_number_of_queries_for_the_columns(shop: Any, users: Any) -> None:
    from django.test.utils import CaptureQueriesContext

    sa = client_as(users["sa"])
    with CaptureQueriesContext(connection) as few:
        sa.get(ITEMS)
    for n in range(20):
        Item.objects.create(sku=f"M-{n}", name="m", category=shop["cat"], dynamic_attributes={"brand": "X"})
    with CaptureQueriesContext(connection) as many:
        sa.get(ITEMS, {"page_size": 100})
    assert len(many) <= len(few) + 1


# ---- the SQL: the GIN index serves equals, select and multiselect ------------------------------------------


def test_the_filters_use_containment_so_the_gin_index_can_serve_them(shop: Any) -> None:
    cat: Category = shop["cat"]
    for params in (
        {"attr[ram_gb]": "8"},
        {"attr[colour]": ["Blue", "Red"]},
        {"attr[ports]": ["jack", "sd"]},
        {"attr[five_g]": "true"},
        {"attr[released]": "2024-03-01"},
    ):
        sql = str(apply_attribute_filters(Item.objects.all(), params, cat.pk).query)
        assert "@>" in sql, (params, sql)


def test_an_equals_filter_uses_the_index_on_10k_items(db: None) -> None:
    cat = factories.category("Bulk")
    factories.attribute(cat, "colour", "select", is_searchable=True, options=["rare", "red", "blue"])
    Item.objects.bulk_create(
        Item(
            sku=f"BULK-{n:05d}",
            name=f"b{n}",
            category=cat,
            dynamic_attributes={"colour": "rare" if n % 1000 == 0 else ("red", "blue")[n % 2]},
        )
        for n in range(10_000)
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT gin_clean_pending_list('items_dynamic_attrs_gin'::regclass)")
        cursor.execute("ANALYZE inventory_item")
    qs = apply_attribute_filters(Item.objects.all(), {"attr[colour]": "rare"}, cat.pk)
    assert "items_dynamic_attrs_gin" in str(qs.explain())
    assert qs.count() == 10

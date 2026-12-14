"""BST1.2 CI no-leak suite (CR17): no minimum, cost, exact quantity or unpublished item in any public reply.

Every public route is read with and without an API key, with every filter, and on error paths. The data holds
sentinel values that can only appear in a response through a leak: a minimum price, a cost, exact stock and
reserved counts, a reorder level, and an unpublished (and a draft, and an unpriced) item with its own name,
SKU, attribute value and category.
"""

import json
from decimal import Decimal
from typing import Any

import pytest
from django.core.cache import cache
from rest_framework.test import APIClient

from inventory.models import Attribute, BranchPrice, Category, Item, ItemCost, ItemPrice, StockBalance
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

pytestmark = pytest.mark.django_db
MIN_PRICE, COST, QTY, RESERVED, LEVEL = "7777.77", "4242.4242", 1377, 211, 9191
SECRET_WORDS = ("7777", "4242", "1377", "9191", "unpub-secret", "UNPUB", "draft-secret", "noprice-secret")
FORBIDDEN_KEYS = {
    "min_price",
    "minimum",
    "cost",
    "average_cost",
    "unit_cost",
    "on_hand",
    "reserved",
    "quarantined",
    "quantity",
    "reorder_level",
    "available",
    "show_on_website",
    "created_by",
    "updated_by",
    "published_by",
}


@pytest.fixture
def world(locations: dict[str, Any], users: dict[str, Any]) -> dict[str, Any]:
    cat = factories.category("Laptop")
    Attribute.objects.create(
        category=cat, internal_key="ram", name="RAM", data_type="text", is_searchable=True
    )
    hidden_cat = Category.objects.create(internal_key="secretcat", name="Secret Category")
    live = Item.objects.create(
        sku="LIVE-1",
        name="Live Laptop",
        category=cat,
        status="active",
        show_on_website=True,
        dynamic_attributes={"ram": "16"},
        search_keywords="zzkeyword",
    )
    ItemPrice.objects.create(item=live, min_price=Decimal(MIN_PRICE), max_price=Decimal("8888.00"))
    BranchPrice.objects.create(
        item=live,
        location=locations["b"],
        min_price=Decimal(MIN_PRICE),
        max_price=Decimal("8000.00"),
        reason="x",
        created_by=users["sa"],
    )
    stock(locations["a"], live, QTY, COST)
    StockBalance.objects.filter(item=live, location=locations["a"]).update(
        reserved=RESERVED, reorder_level=LEVEL
    )
    unpub = Item.objects.create(
        sku="UNPUB-1",
        name="unpub-secret laptop",
        category=hidden_cat,
        status="active",
        dynamic_attributes={"ram": "UNPUB"},
        search_keywords="unpubkeyword",
    )
    ItemPrice.objects.create(item=unpub, min_price=Decimal("1.00"), max_price=Decimal("2.00"))
    ItemCost.objects.create(item=unpub, average_cost=Decimal("3.0000"))
    Item.objects.create(
        sku="DRAFT-1",
        name="draft-secret",
        category=hidden_cat,
        status="draft",
        show_on_website=True,
    )
    noprice = Item.objects.create(
        sku="NOPRICE-1", name="noprice-secret", category=hidden_cat, status="active", show_on_website=True
    )
    cache.clear()
    return {
        "live": live,
        "unpub": unpub,
        "noprice": noprice,
        "cat": cat,
        "hidden_cat": hidden_cat,
        **locations,
    }


def routes(w: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    live, a, b = w["live"].pk, w["a"].pk, w["b"].pk
    return [
        ("/api/v1/public/items/", {}),
        ("/api/v1/public/items/", {"branch_id": a}),
        ("/api/v1/public/items/", {"branch_id": b}),
        ("/api/v1/public/items/", {"q": "Live"}),
        ("/api/v1/public/items/", {"q": "UNPUB"}),
        ("/api/v1/public/items/", {"q": "zzkeyword"}),
        ("/api/v1/public/items/", {"q": "draft-secret"}),
        ("/api/v1/public/items/", {"q": "noprice-secret"}),
        ("/api/v1/public/items/", {"category_id": w["hidden_cat"].pk}),
        ("/api/v1/public/items/", {"category_id": w["cat"].pk, "attr[ram]": "16"}),
        ("/api/v1/public/items/", {"attr[ram]": "UNPUB"}),
        ("/api/v1/public/items/", {"in_stock": "true"}),
        ("/api/v1/public/items/", {"in_stock": "false"}),
        ("/api/v1/public/items/", {"featured": "true"}),
        ("/api/v1/public/items/", {"page_size": 100}),
        ("/api/v1/public/items/", {"page": 99}),
        ("/api/v1/public/items/", {"q": "%' OR 1=1 --"}),
        (f"/api/v1/public/items/{live}/", {}),
        (f"/api/v1/public/items/{w['unpub'].pk}/", {}),
        (f"/api/v1/public/items/{w['noprice'].pk}/", {}),
        ("/api/v1/public/items/999999/", {}),
        ("/api/v1/public/categories/", {}),
        ("/api/v1/public/branches/", {}),
    ]


def walk(node: Any, path: str = "") -> list[str]:
    """Every key name in a JSON document."""
    out: list[str] = []
    if isinstance(node, dict):
        for k, v in node.items():
            out.append(k)
            out += walk(v)
    elif isinstance(node, list):
        for v in node:
            out += walk(v)
    return out


def clients(users: dict[str, Any]) -> list[APIClient]:
    raw = call(client_as(users["sa"]), "post", "/api/v1/api-keys/", {"name": "leak"}).json()["key"]
    keyed = APIClient()
    keyed.credentials(HTTP_X_API_KEY=raw)
    return [APIClient(), keyed]


def test_no_public_response_carries_a_forbidden_key_or_a_secret_value(
    world: dict[str, Any], users: dict[str, Any]
) -> None:
    for client in clients(users):
        for url, params in routes(world):
            cache.clear()
            r = client.get(url, params)
            assert r.status_code in (200, 400, 404), (url, params, r.status_code)
            text = r.content.decode()
            for word in SECRET_WORDS:
                assert word not in text, (url, params, word)
            if r.status_code == 200:
                keys = set(walk(json.loads(text)))
                assert not keys & FORBIDDEN_KEYS, (url, params, keys & FORBIDDEN_KEYS)


def test_headers_and_etags_never_carry_the_data(world: dict[str, Any]) -> None:
    for url, params in routes(world):
        r = APIClient().get(url, params)
        blob = " ".join(f"{k}:{v}" for k, v in r.items() if k != "ETag")  # a hash can hold any digits
        for word in SECRET_WORDS:
            assert word not in blob, (url, word)


def test_only_the_published_item_is_ever_listed_or_counted(world: dict[str, Any]) -> None:
    anon = APIClient()
    skus = {r["sku"] for r in anon.get("/api/v1/public/items/", {"page_size": 100}).json()["results"]}
    assert skus == {"LIVE-1"}
    cats = anon.get("/api/v1/public/categories/").json()
    assert [c["name"] for c in cats] == ["Laptop"] and cats[0]["item_count"] == 1


def test_search_cannot_reach_an_unpublished_item_by_name_sku_keyword_or_attribute(
    world: dict[str, Any],
) -> None:
    anon = APIClient()
    for q in ("unpub-secret", "UNPUB-1", "unpubkeyword", "draft-secret", "DRAFT-1", "noprice-secret"):
        assert anon.get("/api/v1/public/items/", {"q": q}).json()["results"] == [], q
    assert anon.get("/api/v1/public/items/", {"attr[ram]": "UNPUB"}).json()["results"] == []


def test_unpublishing_removes_the_item_from_every_route(world: dict[str, Any], users: dict[str, Any]) -> None:
    call(client_as(users["sa"]), "patch", f"/api/v1/online-items/{world['live'].pk}/", {"published": False})
    cache.clear()
    anon = APIClient()
    assert anon.get("/api/v1/public/items/").json()["results"] == []
    assert anon.get(f"/api/v1/public/items/{world['live'].pk}/").status_code == 404
    assert anon.get("/api/v1/public/categories/").json() == []


def test_the_branch_price_is_the_maximum_and_the_quantity_is_a_state(
    world: dict[str, Any],
) -> None:
    body = APIClient().get(f"/api/v1/public/items/{world['live'].pk}/").json()
    by = {b["branch_name"]: b for b in body["branches"]}
    # 1377 on hand minus 211 reserved is far below the reorder level 9191, so "few": a state, never a count
    assert by["Branch A"]["availability"] == "few"
    assert by["Branch B"]["max_price"] == "8000.00" and by["Branch B"]["availability"] == "out_of_stock"
    assert set(by["Branch A"]) == {"branch_id", "branch_name", "availability", "max_price"}


def test_the_staff_catalogue_endpoint_does_not_leak_cost_or_stock_either(
    world: dict[str, Any], users: dict[str, Any], make_user: Any
) -> None:
    wsa = client_as(make_user("website_admin"))
    for client in (wsa, client_as(users["sa"])):
        text = client.get("/api/v1/online-items/").content.decode()
        for word in ("7777", "4242", "1377", "9191"):
            assert word not in text
        assert not set(walk(json.loads(text))) & (FORBIDDEN_KEYS - {"show_on_website"})


def test_the_public_openapi_schemas_declare_no_forbidden_field() -> None:
    from pathlib import Path

    import yaml

    spec = yaml.safe_load(
        (Path(__file__).resolve().parent.parent / "docs/api/openapi.yaml").read_text(encoding="utf-8")
    )
    schemas = spec["components"]["schemas"]
    names = [n for n in schemas if n.startswith("Public") or n.startswith("PaginatedPublic")]
    assert len(names) >= 5
    for name in names:
        props = set(schemas[name].get("properties", {}))
        assert not props & FORBIDDEN_KEYS, (name, props & FORBIDDEN_KEYS)

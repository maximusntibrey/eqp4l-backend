"""B14.17 (CR1, CR6, CR8): the public catalogue shows only Active items that have a price (no website
flag: B13.20), the branch maximum price and in-stock, never the minimum, the cost or quantities; it needs no
login and is throttled."""

import json
from decimal import Decimal
from typing import Any

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from inventory.models import Attribute, BranchPrice, Item, ItemCost, ItemPrice
from tests import factories
from tests.test_b6_sales import stock

URL = "/api/v1/public/items/"


@pytest.fixture
def shop(locations: dict[str, Any], users: dict[str, Any]) -> dict[str, Item]:
    category = factories.category("Laptop")
    Attribute.objects.create(
        category=category,
        internal_key="ram",
        name="RAM",
        data_type="select",
        options=["8", "16"],
        is_searchable=True,
    )
    Attribute.objects.create(
        category=category, internal_key="old", name="Old", data_type="text", is_active=False
    )
    made: dict[str, Item] = {}
    for sku, status, web, attrs in (
        ("PUB-1", "active", True, {"ram": "16", "old": "x"}),
        ("PUB-2", "active", True, {"ram": "8"}),
        ("HID-1", "active", False, {"ram": "16"}),
        ("DRAFT", "draft", True, {"ram": "16"}),
    ):
        item = Item.objects.create(
            sku=sku,
            name=f"Laptop {sku}",
            category=category,
            status=status,
            show_on_website=web,
            dynamic_attributes=attrs,
        )
        ItemPrice.objects.create(item=item, min_price=Decimal("700.00"), max_price=Decimal("1000.00"))
        ItemCost.objects.update_or_create(item=item, defaults={"average_cost": Decimal("555.1234")})
        made[sku] = item
    stock(locations["a"], made["PUB-1"], 3)
    BranchPrice.objects.create(
        item=made["PUB-1"],
        location=locations["b"],
        min_price=Decimal("650.00"),
        max_price=Decimal("900.00"),
        reason="Promo",
        created_by=users["sa"],
    )
    return made


def skus(response: Any) -> list[str]:
    assert response.status_code == 200, response.content
    return [r["sku"] for r in response.json()["results"]]


def test_needs_no_login_and_lists_only_active_items(shop: dict[str, Item]) -> None:
    assert skus(APIClient().get(URL)) == ["PUB-1", "PUB-2"]


def test_shows_the_maximum_only_and_never_the_minimum_cost_or_quantity(
    shop: dict[str, Item], locations: dict[str, Any]
) -> None:
    anon = APIClient()
    for params in ({}, {"branch_id": locations["a"].pk}, {"branch_id": locations["b"].pk}, {"q": "PUB"}):
        text = anon.get(URL, params).content.decode().lower()
        for word in (
            "min_price",
            "minimum",
            "cost",
            "700.00",
            "555",
            "quantity",
            "on_hand",
            "reserved",
            "reorder",
        ):
            assert word not in text, (params, word)
    row = anon.get(URL, {"q": "PUB-1"}).json()["results"][0]
    assert set(row) == {
        "id",
        "sku",
        "name",
        "category",
        "attributes",
        "image_url",
        "image_urls",
        "max_price",
        "in_stock",
        "availability",  # BST1.2
        "featured",  # BST1.2
        "best_seller",  # BST6.1
        "new_arrival",
        "slug",
    }
    assert row["max_price"] == "1000.00"


def test_the_price_is_the_branch_effective_maximum(shop: dict[str, Item], locations: dict[str, Any]) -> None:
    row = APIClient().get(URL, {"q": "PUB-1", "branch_id": locations["b"].pk}).json()["results"][0]
    assert row["max_price"] == "900.00"
    row = APIClient().get(URL, {"q": "PUB-1", "branch_id": locations["a"].pk}).json()["results"][0]
    assert row["max_price"] == "1000.00"


def test_availability_per_branch_and_filter(shop: dict[str, Item], locations: dict[str, Any]) -> None:
    anon = APIClient()
    by = {r["sku"]: r["in_stock"] for r in anon.get(URL).json()["results"]}
    assert by == {"PUB-1": True, "PUB-2": False}
    assert skus(anon.get(URL, {"in_stock": "true"})) == ["PUB-1"]
    assert skus(anon.get(URL, {"in_stock": "false"})) == ["PUB-2"]
    assert skus(anon.get(URL, {"in_stock": "true", "branch_id": locations["b"].pk})) == []


def test_search_and_attribute_filters_and_hidden_attributes(shop: dict[str, Item]) -> None:
    anon = APIClient()
    assert skus(anon.get(URL, {"q": "PUB-2"})) == ["PUB-2"]
    assert skus(anon.get(URL, {"attr[ram]": "8"})) == ["PUB-2"]
    assert skus(anon.get(URL, {"category_id": shop["PUB-1"].category_id})) == ["PUB-1", "PUB-2"]
    row = anon.get(URL, {"q": "PUB-1"}).json()["results"][0]
    assert row["attributes"] == {"ram": "16"}  # the retired attribute is not shown


def test_bad_input_is_a_standard_400(shop: dict[str, Item]) -> None:
    anon = APIClient()
    assert anon.get(URL, {"branch_id": "x"}).status_code == 400
    assert anon.get(URL, {"branch_id": 999999}).status_code == 400
    assert anon.get(URL, {"attr[nope]": "1"}).status_code == 400
    assert anon.get(URL, {"in_stock": "maybe"}).status_code == 400
    assert anon.get(URL, {"branch_id": shop["PUB-1"].pk}).json()["code"]


def test_a_warehouse_is_not_a_branch_for_the_price(shop: dict[str, Item], locations: dict[str, Any]) -> None:
    assert APIClient().get(URL, {"branch_id": locations["wh"].pk}).status_code == 400


def test_reads_only(shop: dict[str, Item]) -> None:
    assert APIClient().post(URL, {}, format="json").status_code in (403, 405)


def test_the_public_route_is_throttled(shop: dict[str, Item]) -> None:
    from django.core.cache import cache

    cache.clear()
    with override_settings(THROTTLE_RATES={"auth": "20/min", "writes": "240/min", "public": "3/min"}):
        anon = APIClient()
        codes = [anon.get(URL).status_code for _ in range(5)]
    cache.clear()
    assert codes[:3] == [200, 200, 200] and codes[3:] == [429, 429]
    assert json.loads(APIClient().get(URL).content)  # and it recovers after the cache is cleared

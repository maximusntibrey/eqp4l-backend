"""B14.20 (CR8): bulk set-minimum (SA, WA) and the report of items without a minimum."""

import uuid
from decimal import Decimal
from typing import Any

import pytest

from audit.models import AuditEvent
from inventory.models import Item, ItemPrice
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

BULK = "/api/v1/items/bulk-minimum/"
MISSING = "/api/v1/items/missing-minimum/"
ALLOWED = ["sa", "wa"]
REFUSED = ["ba", "fs", "cw"]


def make(sku: str, low: str | None, high: str | None, status: str = "active", cat: str = "Laptop") -> Item:
    item = Item.objects.create(sku=sku, name=sku, category=factories.category(cat), status=status)
    if high is not None:
        ItemPrice.objects.create(item=item, min_price=Decimal(low) if low else None, max_price=Decimal(high))
    return item


@pytest.fixture
def world(db: None) -> dict[str, Item]:
    return {
        "nomin": make("S-NOMIN", None, "100.00"),
        "nomin2": make("S-NOMIN2", None, "50.00", cat="Phone"),
        "noprice": make("S-NOPRICE", None, None, status="draft"),
        "ok": make("S-OK", "80.00", "100.00"),
        "gone": make("S-GONE", None, "10.00", status="discontinued"),
    }


def skus(client: Any, **params: Any) -> list[str]:
    response = client.get(MISSING, params)
    assert response.status_code == 200, response.content
    return [r["sku"] for r in response.json()["results"]]


# ---- the report -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ALLOWED)
def test_the_report_lists_every_item_without_a_minimum(role: str, users: dict[str, Any], world: Any) -> None:
    client = client_as(users[role])
    assert skus(client) == ["S-NOMIN", "S-NOMIN2", "S-NOPRICE"]  # not the complete or the discontinued one
    rows = {r["sku"]: r for r in client.get(MISSING).json()["results"]}
    assert rows["S-NOMIN"]["problem"] == "no_minimum" and rows["S-NOMIN"]["max_price"] == "100.00"
    assert rows["S-NOPRICE"]["problem"] == "no_price" and rows["S-NOPRICE"]["max_price"] is None
    assert not {"min_price", "average_cost", "cost"} & set(rows["S-NOMIN"])  # nothing sensitive


def test_the_report_filters_and_pages(users: dict[str, Any], world: Any) -> None:
    sa = client_as(users["sa"])
    assert skus(sa, category_id=world["nomin2"].category_id) == ["S-NOMIN2"]
    assert skus(sa, q="NOPRICE") == ["S-NOPRICE"]
    page = sa.get(MISSING, {"page_size": 2}).json()
    assert page["count"] == 3 and len(page["results"]) == 2 and page["next"]
    assert sa.get(MISSING, {"category_id": "x"}).status_code == 400


@pytest.mark.parametrize("role", REFUSED)
def test_other_roles_cannot_read_the_report_or_set_minimums(
    role: str, users: dict[str, Any], world: Any
) -> None:
    client = client_as(users[role])
    assert client.get(MISSING).status_code == 403
    body = {"lines": [{"item_id": world["nomin"].pk, "min_price": "50.00"}]}
    assert call(client, "POST", BULK, body).status_code == 403
    assert ItemPrice.objects.get(item=world["nomin"]).min_price is None


def test_the_report_needs_a_login(api: Any, world: Any) -> None:
    assert api.get(MISSING).status_code == 401
    assert call(api, "POST", BULK, {"lines": []}).status_code in (401, 403)


# ---- the bulk set ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ALLOWED)
def test_bulk_set_saves_every_line_audits_each_and_empties_the_report(
    role: str, users: dict[str, Any], world: Any
) -> None:
    client = client_as(users[role])
    body = {
        "lines": [
            {"item_id": world["nomin"].pk, "min_price": "70.00"},
            {"item_id": world["nomin2"].pk, "min_price": "50.00"},  # equal to the maximum is allowed
            {"item_id": world["ok"].pk, "min_price": "80.00"},  # unchanged: no change, no event
        ],
        "reason": "Go-live checklist",
    }
    response = call(client, "POST", BULK, body)
    assert response.status_code == 200, response.content
    out = response.json()
    assert (out["requested"], out["changed"]) == (3, 2)
    assert {(i["sku"], i["old_min_price"], i["min_price"]) for i in out["items"]} == {
        ("S-NOMIN", None, "70.00"),
        ("S-NOMIN2", None, "50.00"),
    }
    assert ItemPrice.objects.get(item=world["nomin"]).min_price == Decimal("70.00")
    assert ItemPrice.objects.get(item=world["nomin"]).updated_by_id == users[role].pk
    changes = AuditEvent.objects.filter(action="price_range_changed").order_by("id")
    assert [(e.target_ref, e.actor_id) for e in changes] == [
        ("S-NOMIN", users[role].pk),
        ("S-NOMIN2", users[role].pk),
    ]
    assert changes[0].before_values == {"scope": "base", "min_price": None, "max_price": "100.00"}
    assert changes[0].after_values == {"scope": "base", "min_price": "70.00", "max_price": "100.00"}
    summary = AuditEvent.objects.get(action="price_minimums_bulk_set")
    assert summary.after_values == {"lines": 3, "changed": 2, "reason": "Go-live checklist"}
    assert skus(client) == ["S-NOPRICE"]  # the report shrinks to what is left


def test_a_bulk_set_item_can_be_sold_at_once(
    users: dict[str, Any], locations: dict[str, Any], world: Any
) -> None:
    stock(locations["a"], world["nomin"], 5)
    ba = client_as(users["ba"])
    sale = {
        "payment_method": "cash",
        "customer": {"name": "Ama Mensah", "phone": "0244123456"},
        "lines": [{"item_id": world["nomin"].pk, "quantity": 1, "unit_price": "75.00"}],
    }
    assert call(ba, "POST", "/api/v1/sales/", sale).status_code == 400  # no minimum yet
    sa = client_as(users["sa"])
    assert (
        call(sa, "POST", BULK, {"lines": [{"item_id": world["nomin"].pk, "min_price": "70.00"}]}).status_code
        == 200
    )
    assert call(ba, "POST", "/api/v1/sales/", sale).status_code == 201


@pytest.mark.parametrize(
    ("lines", "field"),
    [
        ([{"item_id": 0, "min_price": "5.00"}], "lines.1.item_id"),
        ([{"item_id": 999999, "min_price": "5.00"}], "lines[1].item_id"),  # no such item
        ([{"item_id": "nomin", "min_price": "0.00"}], "lines[1].min_price"),  # not above 0
        ([{"item_id": "nomin", "min_price": "100.01"}], "lines[1].min_price"),  # above the maximum
        ([{"item_id": "nomin", "min_price": "5.005"}], "lines.1.min_price"),
        ([{"item_id": "noprice", "min_price": "5.00"}], "lines[1].min_price"),  # no maximum yet
        ([{"item_id": "gone", "min_price": "5.00"}], "lines[1].min_price"),  # discontinued
        (
            [{"item_id": "nomin", "min_price": "5.00"}, {"item_id": "nomin", "min_price": "6.00"}],
            "lines[2].item_id",
        ),
    ],
)
def test_a_bad_line_refuses_everything_naming_the_line(
    lines: list[dict[str, Any]], field: str, users: dict[str, Any], world: Any
) -> None:
    resolved = [
        {**ln, "item_id": world[ln["item_id"]].pk if isinstance(ln["item_id"], str) else ln["item_id"]}
        for ln in lines
    ]
    good = {
        "item_id": world["nomin2"].pk,
        "min_price": "10.00",
    }  # first on purpose: a later failure rolls it back
    response = call(client_as(users["sa"]), "POST", BULK, {"lines": [good, *resolved]})
    assert response.status_code == 400, response.content
    assert response.json()["code"] == "validation_error"
    assert field in [e["field"] for e in response.json()["errors"]], response.json()
    assert ItemPrice.objects.get(item=world["nomin2"]).min_price is None  # nothing was saved
    assert not AuditEvent.objects.filter(
        action__in=["price_range_changed", "price_minimums_bulk_set"]
    ).exists()


def test_an_empty_list_is_refused(users: dict[str, Any], world: Any) -> None:
    refused = call(client_as(users["sa"]), "POST", BULK, {"lines": []})
    assert refused.status_code == 400 and refused.json()["errors"][0]["field"] == "lines"


def test_more_than_500_lines_are_refused(users: dict[str, Any], world: Any) -> None:
    lines = [{"item_id": world["nomin"].pk, "min_price": "1.00"}] * 501
    assert call(client_as(users["sa"]), "POST", BULK, {"lines": lines}).status_code == 400


def test_the_same_key_replays_and_changes_once(users: dict[str, Any], world: Any) -> None:
    sa, key = client_as(users["sa"]), uuid.uuid4()
    body = {"lines": [{"item_id": world["nomin"].pk, "min_price": "70.00"}]}
    first = call(sa, "POST", BULK, body, key=key)
    again = call(sa, "POST", BULK, body, key=key)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert AuditEvent.objects.filter(action="price_range_changed").count() == 1
    assert call(sa, "POST", BULK, body, key=False).status_code == 400  # the key is required


def test_a_changed_minimum_can_be_set_again_in_bulk(users: dict[str, Any], world: Any) -> None:
    sa = client_as(users["sa"])
    line = {"item_id": world["ok"].pk, "min_price": "60.00"}
    assert call(sa, "POST", BULK, {"lines": [line]}).json()["items"][0]["old_min_price"] == "80.00"
    last = AuditEvent.objects.filter(action="price_range_changed").latest("id")
    assert last.before_values["min_price"] == "80.00" and last.after_values["min_price"] == "60.00"  # type: ignore[index]

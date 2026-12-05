"""B13.14 (CR7): the warehouse summary per item: total, unassigned, in transit, assigned, with search,
attribute filters and the low and zero flags. Reconciled against the ledger, scoped for every role."""

from decimal import Decimal
from typing import Any

import pytest
from django.db import connection
from django.db.models import Sum
from django.test.utils import CaptureQueriesContext

from branches.models import Location, LocationKind
from inventory.models import Item, ItemPrice, StockBalance
from stock_ledger.models import StockMovement
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

URL = "/api/v1/warehouse/summary/"


def make(sku: str, cat: Any, **attrs: Any) -> Item:
    item = Item.objects.create(sku=sku, name=sku, category=cat, status="active", dynamic_attributes=attrs)
    ItemPrice.objects.create(item=item, min_price=Decimal("5.00"), max_price=Decimal("9.00"))
    return item


def receive(client: Any, dispatch: dict[str, Any], decision: str, **extra: Any) -> Any:
    done = call(
        client, "POST", f"/api/v1/dispatches/{dispatch['id']}/receive/", {"decision": decision, **extra}
    )
    assert done.status_code == 200, done.content
    return done


@pytest.fixture
def world(users: dict[str, Any], locations: dict[str, Any], make_user: Any) -> dict[str, Any]:
    cat = factories.category("Laptop")
    factories.attribute(cat, "brand", "text", is_searchable=True, show_in_list=True)
    factories.attribute(cat, "ram_gb", "number", is_searchable=True)
    other = factories.category("Mouse")
    x = make("SKU-X", cat, brand="HP", ram_gb=8)
    y = make("SKU-Y", cat, brand="Dell", ram_gb=16)
    z = make("SKU-Z", other)
    wh, a, b = locations["wh"], locations["a"], locations["b"]
    stock(wh, x, 50)
    stock(wh, y, 3)
    stock(wh, z, 20)
    ba_b = make_user("branch_admin", "b")
    sa, ba_a, ba_b_client = client_as(users["sa"]), client_as(users["ba"]), client_as(ba_b)

    def assign(branch: Any, item: Item, qty: int) -> dict[str, Any]:
        body = {"branches": [{"destination_id": branch.pk, "lines": [{"item_id": item.pk, "quantity": qty}]}]}
        made = call(sa, "POST", "/api/v1/assignments/", body)
        assert made.status_code == 201, made.content
        return dict(made.json()[0])

    full = assign(a, x, 10)  # approved in full: 10 at A
    receive(
        ba_a,
        full,
        "approve_all",
        lines=[{"line_id": full["lines"][0]["id"], "qty_received": 10, "qty_accepted": 10}],
    )
    assign(b, x, 5)  # still pending
    short = assign(b, x, 3)  # received 3, accepted 2: one stays reserved as a shortfall
    receive(
        ba_b_client,
        short,
        "approve_partial",
        note="One damaged",
        lines=[{"line_id": short["lines"][0]["id"], "qty_received": 3, "qty_accepted": 2}],
    )
    assign(a, y, 3)  # everything of Y is on the way
    rejected = assign(b, z, 4)
    receive(ba_b_client, rejected, "reject", reason="Wrong item")  # back to unassigned
    sale = call(
        ba_a,
        "POST",
        "/api/v1/sales/",
        {
            "payment_method": "cash",
            "customer": {"name": "Ama Mensah", "phone": "0244123456"},
            "lines": [{"item_id": x.pk, "quantity": 1}],
        },
    )
    assert sale.status_code == 201, sale.content
    return {"x": x, "y": y, "z": z, "ba_b": ba_b, "cat": cat, "other": other}


def rows(client: Any, **params: Any) -> dict[str, dict[str, Any]]:
    response = client.get(URL, params)
    assert response.status_code == 200, response.content
    return {r["sku"]: r for r in response.json()["results"]}


# ---- the numbers and the ledger ------------------------------------------------------------------


def test_the_four_numbers_for_each_item(users: dict[str, Any], world: dict[str, Any], locations: Any) -> None:
    found = rows(client_as(users["sa"]))
    x, y, z = found["SKU-X"], found["SKU-Y"], found["SKU-Z"]
    # X: 50 received, 10 + 2 accepted by branches (one sold), 5 on the way, 1 short and waiting to be resolved
    assert (x["unassigned"], x["in_transit"], x["on_hold"], x["assigned"], x["total"]) == (32, 5, 1, 11, 49)
    assert {a["branch_id"]: (a["quantity"], a["in_transit"]) for a in x["assignments"]} == {
        locations["a"].pk: (9, 0),
        locations["b"].pk: (2, 5),
    }
    assert (y["unassigned"], y["in_transit"], y["on_hold"], y["assigned"], y["total"]) == (0, 3, 0, 0, 3)
    assert (z["unassigned"], z["in_transit"], z["assigned"], z["total"]) == (20, 0, 0, 20)  # rejected: back
    for row in found.values():  # the identity that makes the four numbers one picture
        assert row["total"] == row["unassigned"] + row["in_transit"] + row["on_hold"] + row["assigned"]


def test_every_figure_reconciles_with_the_ledger(users: dict[str, Any], world: dict[str, Any]) -> None:
    found = rows(client_as(users["sa"]))
    for item in (world["x"], world["y"], world["z"]):

        def total(bucket: str, kind: str, item: Item = item) -> int:
            query = StockMovement.objects.filter(item=item, bucket=bucket, location__kind=kind)
            return query.aggregate(s=Sum("quantity_delta"))["s"] or 0

        warehouse_on_hand = total("on_hand", LocationKind.WAREHOUSE)
        warehouse_reserved = total("reserved", LocationKind.WAREHOUSE)
        branch_on_hand = total("on_hand", LocationKind.BRANCH)
        row = found[item.sku]
        assert row["unassigned"] == warehouse_on_hand - warehouse_reserved, item.sku
        assert row["assigned"] == branch_on_hand, item.sku
        assert row["total"] == warehouse_on_hand + branch_on_hand, item.sku
        assert row["in_transit"] + row["on_hold"] == warehouse_reserved, item.sku
        # and the ledger agrees with the balance rows the service keeps
        balance = StockBalance.objects.filter(item=item, location__kind=LocationKind.WAREHOUSE)
        assert balance.aggregate(s=Sum("on_hand"))["s"] == warehouse_on_hand


def test_the_summary_follows_new_assignments_and_receipts(
    users: dict[str, Any], world: dict[str, Any], locations: Any
) -> None:
    sa = client_as(users["sa"])
    assert rows(sa)["SKU-X"]["unassigned"] == 32
    body = {
        "branches": [
            {"destination_id": locations["a"].pk, "lines": [{"item_id": world["x"].pk, "quantity": 2}]}
        ]
    }
    assert call(sa, "POST", "/api/v1/assignments/", body).status_code == 201
    after = rows(sa)["SKU-X"]
    assert (after["unassigned"], after["in_transit"], after["total"]) == (
        30,
        7,
        49,
    )  # assigning moves no total


# ---- flags, search and filters -------------------------------------------------------------------


def test_zero_and_low_flags(users: dict[str, Any], world: dict[str, Any], locations: Any) -> None:
    sa = client_as(users["sa"])
    found = rows(sa)
    assert [found[s]["zero_stock"] for s in ("SKU-X", "SKU-Y", "SKU-Z")] == [False, True, False]
    assert [found[s]["low_stock"] for s in ("SKU-X", "SKU-Y", "SKU-Z")] == [False, False, False]
    StockBalance.objects.filter(location=locations["wh"], item=world["x"]).update(reorder_level=32)
    StockBalance.objects.filter(location=locations["wh"], item=world["z"]).update(reorder_level=5)
    flags = {s: (r["low_stock"], r["zero_stock"]) for s, r in rows(sa).items()}
    assert flags == {"SKU-X": (True, False), "SKU-Y": (False, True), "SKU-Z": (False, False)}
    assert set(rows(sa, flag="low")) == {"SKU-X"} and set(rows(sa, flag="zero")) == {"SKU-Y"}
    assert sa.get(URL, {"flag": "huge"}).status_code == 400


def test_search_category_status_and_attribute_filters(users: dict[str, Any], world: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    assert set(rows(sa, q="dell")) == {"SKU-Y"}  # a searchable attribute value
    assert set(rows(sa, q="SKU-Z")) == {"SKU-Z"}
    assert set(rows(sa, category_id=world["cat"].pk)) == {"SKU-X", "SKU-Y"}
    assert set(rows(sa, **{"attr[brand]": "hp"})) == {"SKU-X"}
    assert set(rows(sa, **{"attr[ram_gb][min]": "10"})) == {"SKU-Y"}
    assert set(rows(sa, category_id=world["cat"].pk, **{"attr[ram_gb]": "8"})) == {"SKU-X"}
    assert rows(sa, status="draft") == {}
    assert sa.get(URL, {"attr[nope]": "x"}).status_code == 400
    assert sa.get(URL, {"category_id": "x"}).status_code == 400
    assert sa.get(URL, {"page_size": 2}).json()["count"] == 3


def test_list_columns_and_no_cost_or_price(users: dict[str, Any], world: dict[str, Any]) -> None:
    row = rows(client_as(users["sa"]))["SKU-X"]
    assert row["list_columns"] == [
        {"key": "brand", "name": "Brand", "data_type": "text", "unit": "", "value": "HP"}
    ]
    text = str(rows(client_as(users["wa"])) | rows(client_as(users["ba"])))
    assert "price" not in text and "cost" not in text


def test_items_without_any_stock_or_transit_are_not_listed(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    make("SKU-NONE", world["cat"])
    Item.objects.filter(sku="SKU-Z").update(status="discontinued")
    assert set(rows(client_as(users["sa"]))) == {"SKU-X", "SKU-Y"}


def test_the_summary_makes_a_constant_number_of_queries(
    users: dict[str, Any], world: dict[str, Any], locations: Any
) -> None:
    sa = client_as(users["sa"])
    with CaptureQueriesContext(connection) as few:
        sa.get(URL)
    for n in range(15):
        extra = make(f"SKU-N{n}", world["cat"], brand="X")
        stock(locations["wh"], extra, 2)
        stock(locations["a"], extra, 1)
    with CaptureQueriesContext(connection) as many:
        assert len(sa.get(URL, {"page_size": 100}).json()["results"]) == 18
    assert len(many) <= len(few) + 1


# ---- scope for every role ------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["sa", "wa", "cw"])
def test_warehouse_roles_see_every_item_in_full(
    role: str, users: dict[str, Any], world: dict[str, Any]
) -> None:
    x = rows(client_as(users[role]))["SKU-X"]
    assert (x["unassigned"], x["in_transit"], x["on_hold"], x["assigned"], x["total"]) == (32, 5, 1, 11, 49)
    assert len(x["assignments"]) == 2


def test_a_branch_admin_sees_only_the_own_branchs_assignments(
    users: dict[str, Any], world: dict[str, Any], locations: Any
) -> None:
    found = rows(client_as(users["ba"]))  # Branch A
    x, y = found["SKU-X"], found["SKU-Y"]
    assert set(found) == {"SKU-X", "SKU-Y"}  # Z and the other branch's stock are not theirs
    assert (x["assigned"], x["in_transit"]) == (9, 0)
    assert [a["branch_id"] for a in x["assignments"]] == [locations["a"].pk]
    assert (x["unassigned"], x["on_hold"], x["total"]) == (None, None, None)  # no warehouse figures
    assert (y["assigned"], y["in_transit"], y["zero_stock"]) == (0, 3, True)  # 3 on the way to Branch A
    other = rows(client_as(world["ba_b"]))["SKU-X"]
    assert (other["assigned"], other["in_transit"]) == (2, 5) and other["assignments"][0]["quantity"] == 2
    assert set(rows(client_as(world["ba_b"]))) == {"SKU-X", "SKU-Z"} or set(
        rows(client_as(world["ba_b"]))
    ) == {"SKU-X"}


def test_a_branch_admin_cannot_widen_the_scope_with_a_warehouse_filter(
    users: dict[str, Any], world: dict[str, Any], locations: Any
) -> None:
    ba = client_as(users["ba"])
    widened = rows(ba, warehouse_id=locations["wh"].pk)  # the filter changes nothing for this role
    assert widened == rows(ba) and widened["SKU-X"]["unassigned"] is None


def test_a_warehouse_admin_sees_only_the_own_warehouse(
    users: dict[str, Any], world: dict[str, Any], locations: Any, make_user: Any
) -> None:
    second = Location.objects.create(kind=LocationKind.WAREHOUSE, code="WH2", name="Second")
    other = make_user("warehouse_admin", "wh")
    other.permanent_location = second
    other.save()
    assert rows(client_as(other)) == {}  # nothing of the first warehouse's stock
    refused = client_as(other).get(URL, {"warehouse_id": locations["wh"].pk})
    assert refused.status_code == 403 and refused.json()["code"] == "wrong_branch"
    mine = client_as(users["wa"]).get(URL, {"warehouse_id": locations["wh"].pk})
    assert mine.status_code == 200 and mine.json()["count"] == 3


def test_super_admin_and_central_can_pick_one_of_several_warehouses(
    users: dict[str, Any], world: dict[str, Any], locations: Any
) -> None:
    second = Location.objects.create(kind=LocationKind.WAREHOUSE, code="WH2", name="Second")
    stock(second, world["x"], 7)
    for key in ("sa", "cw"):
        client = client_as(users[key])
        assert rows(client)["SKU-X"]["unassigned"] == 39  # both warehouses
        assert rows(client, warehouse_id=second.pk)["SKU-X"]["unassigned"] == 7
        assert rows(client, warehouse_id=locations["wh"].pk)["SKU-X"]["unassigned"] == 32
        assert client.get(URL, {"warehouse_id": 999999}).status_code == 400


def test_front_staff_and_anonymous_are_refused(
    users: dict[str, Any], world: dict[str, Any], api: Any
) -> None:
    fs = client_as(users["fs"])
    assert fs.get(URL).status_code == 403 and fs.get(URL).json()["code"] == "permission_denied"
    assert api.get(URL).status_code == 401

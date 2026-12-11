"""B14.9 (CR7): branch stock with no warehouse source is reported, flagged, and new branch opening-balance
imports are blocked (a setting allows a controlled go-live load)."""

import io
from decimal import Decimal
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from audit.models import AuditEvent
from inventory.models import Item, ItemPrice, StockBalance
from stock_ledger.models import StockMovement
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

URL = "/api/v1/stock/branch-reconciliation/"
IMPORT = "/api/v1/item-imports/"


@pytest.fixture
def world(users: dict[str, Any], locations: dict[str, Any], make_user: Any) -> dict[str, Any]:
    cat = factories.category("Laptop")
    items = {}
    for sku in ("SKU-O", "SKU-C", "SKU-W"):
        item = Item.objects.create(sku=sku, name=sku, category=cat, status="active")
        ItemPrice.objects.create(item=item, min_price=Decimal("5.00"), max_price=Decimal("9.00"))
        items[sku] = item
    a, b, wh = locations["a"], locations["b"], locations["wh"]
    stock(a, items["SKU-O"], 10)  # a CSV opening balance at the branch: no warehouse source
    stock(b, items["SKU-O"], 4)
    stock(a, items["SKU-C"], 5)
    stock(wh, items["SKU-W"], 30)
    sa, ba = client_as(users["sa"]), client_as(users["ba"])
    # SKU-W comes from the warehouse: assigned and approved, so it is NOT reported
    made = call(
        sa,
        "POST",
        "/api/v1/assignments/",
        {"branches": [{"destination_id": a.pk, "lines": [{"item_id": items["SKU-W"].pk, "quantity": 6}]}]},
    ).json()[0]
    line = made["lines"][0]["id"]
    done = call(
        ba,
        "POST",
        f"/api/v1/dispatches/{made['id']}/receive/",
        {"decision": "approve_all", "lines": [{"line_id": line, "qty_received": 6, "qty_accepted": 6}]},
    )
    assert done.status_code == 200
    # SKU-C: sold, then cancelled: the cancel credit is reported
    customer = {"name": "Ama Mensah", "phone": "0244123456"}
    sale = call(
        ba,
        "POST",
        "/api/v1/sales/",
        {
            "payment_method": "cash",
            "customer": customer,
            "lines": [{"item_id": items["SKU-C"].pk, "quantity": 2}],
        },
    ).json()
    assert (
        call(ba, "POST", f"/api/v1/sales/{sale['id']}/cancel/", {"reason": "Changed mind"}).status_code == 200
    )
    return {"items": items, "ba_b": make_user("branch_admin", "b")}


def rows(client: Any, **params: Any) -> dict[tuple[int, str], dict[str, Any]]:
    response = client.get(URL, params)
    assert response.status_code == 200, response.content
    return {(r["branch_id"], r["sku"]): r for r in response.json()["results"]}


def test_the_report_lists_branch_stock_without_a_warehouse_source(
    users: dict[str, Any], world: dict[str, Any], locations: dict[str, Any]
) -> None:
    a, b = locations["a"].pk, locations["b"].pk
    found = rows(client_as(users["sa"]))
    assert set(found) == {(a, "SKU-O"), (b, "SKU-O"), (a, "SKU-C")}  # the warehouse-sourced SKU-W is clean
    opening = found[(a, "SKU-O")]
    assert (opening["opening_balance"], opening["cancel_credits"], opening["without_warehouse_source"]) == (
        10,
        0,
        10,
    )
    assert opening["flags"] == ["opening_balance"] and opening["on_hand"] == 10
    credit = found[(a, "SKU-C")]
    assert (credit["opening_balance"], credit["cancel_credits"], credit["without_warehouse_source"]) == (
        5,
        2,
        7,
    )
    assert credit["flags"] == ["opening_balance", "cancel_credit"] and credit["on_hand"] == 5
    assert found[(b, "SKU-O")]["without_warehouse_source"] == 4


def test_the_figures_reconcile_with_the_ledger_and_the_balances(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    for row in rows(client_as(users["sa"])).values():
        moves = StockMovement.objects.filter(
            location_id=row["branch_id"], item_id=row["item_id"], bucket="on_hand"
        )
        assert row["opening_balance"] == sum(
            m.quantity_delta for m in moves if m.movement_type == "opening_balance"
        )
        assert row["cancel_credits"] == sum(
            m.quantity_delta for m in moves if m.movement_type == "sale_cancellation"
        )
        balance = StockBalance.objects.get(location_id=row["branch_id"], item_id=row["item_id"])
        assert row["on_hand"] == balance.on_hand == sum(m.quantity_delta for m in moves)


def test_a_warehouse_received_quantity_is_counted_as_sourced(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    stock_rows = client_as(users["sa"]).get("/api/v1/stock/", {"q": "SKU-W"}).json()["results"]
    assert any(r["on_hand"] == 6 for r in stock_rows)  # it is at the branch, and clean
    assert not [k for k in rows(client_as(users["sa"])) if k[1] == "SKU-W"]


@pytest.mark.parametrize("role", ["sa", "wa", "cw"])
def test_warehouse_side_roles_see_every_branch(
    role: str, users: dict[str, Any], world: dict[str, Any]
) -> None:
    assert len(rows(client_as(users[role]))) == 3


def test_a_branch_admin_sees_only_the_own_branch(
    users: dict[str, Any], world: dict[str, Any], locations: dict[str, Any]
) -> None:
    mine = rows(client_as(users["ba"]))
    assert {k[0] for k in mine} == {locations["a"].pk} and len(mine) == 2
    assert {k[0] for k in rows(client_as(world["ba_b"]))} == {locations["b"].pk}
    refused = client_as(users["ba"]).get(URL, {"branch_id": locations["b"].pk})
    assert refused.status_code == 403 and refused.json()["code"] == "wrong_branch"
    assert len(rows(client_as(users["ba"]), branch_id=locations["a"].pk)) == 2


def test_filters_and_front_staff_refusal(
    users: dict[str, Any], world: dict[str, Any], locations: Any, api: Any
) -> None:
    sa = client_as(users["sa"])
    assert len(rows(sa, branch_id=locations["b"].pk)) == 1 and len(rows(sa, q="SKU-C")) == 1
    assert sa.get(URL, {"branch_id": "x"}).status_code == 400
    assert sa.get(URL, {"page_size": 2}).json()["count"] == 3
    fs = client_as(users["fs"])
    assert fs.get(URL).status_code == 403 and api.get(URL).status_code == 401


def test_the_report_changes_nothing(users: dict[str, Any], world: dict[str, Any]) -> None:
    client = client_as(users["sa"])  # building the client logs in, which is itself audited
    before = (StockMovement.objects.count(), AuditEvent.objects.count())
    rows(client)
    assert (StockMovement.objects.count(), AuditEvent.objects.count()) == before


# ---- new branch opening-balance imports are blocked --------------------------------------------------------


def upload(client: Any, location: Any, *, dry_run: bool) -> Any:
    text = "category,name,brand,opening_quantity,unit_cost\nLaptop,Probe,Acme,3,10.00\n"
    data = {
        "file": SimpleUploadedFile("s.csv", io.BytesIO(text.encode()).read()),
        "dry_run": "true" if dry_run else "false",
        "location_id": location.pk,
    }
    return client.post(
        IMPORT,
        data,
        format="multipart",
        HTTP_IDEMPOTENCY_KEY="44444444-4444-4444-8444-44444444444" + str(int(dry_run)),
    )


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_branch_opening_balance_import_is_refused_by_default(
    dry_run: bool, users: dict[str, Any], locations: dict[str, Any], world: dict[str, Any]
) -> None:
    before = StockMovement.objects.count()
    refused = upload(client_as(users["sa"]), locations["a"], dry_run=dry_run)
    assert refused.status_code == 400 and refused.json()["code"] == "validation_error"
    assert refused.json()["errors"][0]["field"] == "location_id"
    assert "warehouse" in refused.json()["message"].lower()
    assert (
        StockMovement.objects.count() == before and not Item.objects.filter(sku__startswith="SKU-0").exists()
    )


def test_a_warehouse_import_still_works(
    users: dict[str, Any], locations: dict[str, Any], world: dict[str, Any]
) -> None:
    done = upload(client_as(users["sa"]), locations["wh"], dry_run=False)
    assert done.status_code == 200 and done.json()["committed"] is True, done.content


def test_the_setting_allows_a_controlled_go_live_load(
    settings: Any, users: dict[str, Any], locations: dict[str, Any], world: dict[str, Any]
) -> None:
    settings.BRANCH_OPENING_IMPORTS_ALLOWED = True
    done = upload(client_as(users["sa"]), locations["a"], dry_run=False)
    assert done.status_code == 200 and done.json()["committed"] is True, done.content
    new = Item.objects.exclude(sku__in=world["items"]).get()
    assert [r["sku"] for r in client_as(users["sa"]).get(URL, {"q": new.sku}).json()["results"]] == [new.sku]

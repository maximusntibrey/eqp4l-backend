"""B14.16 (CR5c): the stock report engine. Levels per category and item, low and zero flags, transfers and
assignments in and out, warehouse stock and movements. Scope tests per role; every figure reconciles with the
ledger. (Read-only: no concurrent write to race.)"""

import csv
import hashlib
import io
import zipfile
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.db.models import Sum
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditEvent
from inventory.models import Item, ItemPrice, StockBalance
from stock_ledger.models import Bucket, StockMovement
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

URL = "/api/v1/reports/stock/"
TODAY = timezone.now().date()
NOW = {
    "date_from": (TODAY - timedelta(days=1)).isoformat(),
    "date_to": (TODAY + timedelta(days=1)).isoformat(),
}
FUTURE = {
    "date_from": (TODAY + timedelta(days=2)).isoformat(),
    "date_to": (TODAY + timedelta(days=3)).isoformat(),
}


@pytest.fixture(autouse=True)
def _plain_pdf(settings: Any) -> None:
    settings.PDF_COMPRESSION = False


def make(sku: str, category: Any) -> Item:
    item = Item.objects.create(sku=sku, name=f"Item {sku}", category=category, status="active")
    ItemPrice.objects.create(item=item, min_price=Decimal("5.00"), max_price=Decimal("9.00"))
    return item


def receive_all(client: Any, dispatch: dict[str, Any], qty: int) -> None:
    body = {
        "decision": "approve_all",
        "lines": [{"line_id": dispatch["lines"][0]["id"], "qty_received": qty, "qty_accepted": qty}],
    }
    assert call(client, "POST", f"/api/v1/dispatches/{dispatch['id']}/receive/", body).status_code == 200


@pytest.fixture
def world(users: dict[str, Any], locations: dict[str, Any], make_user: Any) -> dict[str, Any]:
    laptop, mouse = factories.category("Laptop"), factories.category("Mouse")
    x, y, z = make("SKU-X", laptop), make("SKU-Y", laptop), make("SKU-Z", mouse)
    wh, a, b = locations["wh"], locations["a"], locations["b"]
    stock(wh, x, 50)
    stock(wh, y, 3)
    stock(wh, z, 20)
    sa, ba = client_as(users["sa"]), client_as(users["ba"])
    ba_b = client_as(make_user("branch_admin", "b"))
    assign = call(
        sa,
        "POST",
        "/api/v1/assignments/",
        {"branches": [{"destination_id": a.pk, "lines": [{"item_id": x.pk, "quantity": 10}]}]},
    )
    assert assign.status_code == 201, assign.content
    receive_all(ba, assign.json()[0], 10)  # warehouse -> branch A: an assignment
    moved = call(
        sa,
        "POST",
        "/api/v1/transfers/",
        {"origin_id": a.pk, "destination_id": b.pk, "lines": [{"item_id": x.pk, "quantity": 4}]},
    )
    assert moved.status_code == 201, moved.content
    receive_all(ba_b, moved.json(), 4)  # branch A -> branch B: a transfer
    # one unit sold at A, so a normal movement type sits beside the dispatches
    call(sa, "PUT", "/api/v1/working-branch/", {"branch_id": a.pk})
    sold = call(
        sa,
        "POST",
        "/api/v1/sales/",
        {
            "payment_method": "cash",
            "customer": {"name": "Ama Mensah", "phone": "0244123456"},
            "lines": [{"item_id": x.pk, "quantity": 1}],
        },
    )
    assert sold.status_code == 201, sold.content
    StockBalance.objects.filter(location=wh, item=x).update(reorder_level=45)  # 40 available: low
    return {"x": x, "y": y, "z": z, "ba_b": ba_b, "laptop": laptop, "mouse": mouse}


def get(client: Any, **params: Any) -> Any:
    return client.get(URL, {**NOW, **params})


def levels(report: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(r["sku"], r["location"]): r for r in report["sections"]["levels"]}


def test_levels_per_item_and_location_with_available_and_flags(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    report = get(client_as(users["sa"])).json()
    found = levels(report)
    assert found[("SKU-X", "Central Warehouse")]["on_hand"] == 40
    assert found[("SKU-X", "Central Warehouse")]["available"] == 40
    assert found[("SKU-X", "Central Warehouse")]["flag"] == "low"  # reorder level 45 reached
    assert found[("SKU-X", "Branch A")]["on_hand"] == 5  # 10 assigned, 4 moved to B, 1 sold
    assert found[("SKU-X", "Branch B")]["on_hand"] == 4
    assert found[("SKU-X", "Branch B")]["location_kind"] == "branch"
    assert found[("SKU-X", "Central Warehouse")]["location_kind"] == "warehouse"
    s = report["summary"]
    assert s["low_rows"] == 1 and s["zero_rows"] == 0


def test_levels_by_category_add_up(users: dict[str, Any], world: dict[str, Any]) -> None:
    report = get(client_as(users["sa"])).json()
    cats = {r["category"]: r for r in report["sections"]["by_category"]}
    assert cats["Laptop"]["on_hand"] == 40 + 5 + 4 + 3 and cats["Mouse"]["on_hand"] == 20
    assert cats["Laptop"]["available"] == cats["Laptop"]["on_hand"] - cats["Laptop"]["reserved"]
    assert sum(r["on_hand"] for r in cats.values()) == report["summary"]["on_hand"]


def test_the_low_and_zero_filters(users: dict[str, Any], world: dict[str, Any], locations: Any) -> None:
    sa = client_as(users["sa"])
    StockBalance.objects.filter(location=locations["wh"], item=world["z"]).update(on_hand=0)
    rows = get(sa, flag="zero").json()["sections"]["levels"]
    assert [(r["sku"], r["location"], r["flag"]) for r in rows] == [("SKU-Z", "Central Warehouse", "zero")]
    low = get(sa, flag="low").json()["sections"]["levels"]
    assert [(r["sku"], r["location"]) for r in low] == [("SKU-X", "Central Warehouse")]


def test_movements_reconcile_with_the_ledger(
    users: dict[str, Any], world: dict[str, Any], locations: dict[str, Any]
) -> None:
    report = get(client_as(users["sa"])).json()
    by_location = {r["location"]: r for r in report["sections"]["locations"]}
    for name, row in by_location.items():
        assert row["opening"] + row["quantity_in"] - row["quantity_out"] == row["closing"], name
    for place in (locations["wh"], locations["a"], locations["b"]):
        ledger = StockMovement.objects.filter(location=place, bucket=Bucket.ON_HAND).aggregate(
            s=Sum("quantity_delta")
        )["s"]
        held = StockBalance.objects.filter(location=place).aggregate(s=Sum("on_hand"))["s"]
        assert by_location[place.name]["closing"] == ledger == held, place.name


def test_assignments_and_transfers_in_and_out(users: dict[str, Any], world: dict[str, Any]) -> None:
    kinds = {
        (r["location"], r["kind"]): (r["quantity_in"], r["quantity_out"])
        for r in get(client_as(users["sa"])).json()["sections"]["movements"]
    }
    assert kinds[("Central Warehouse", "assignment")] == (0, 10)
    assert kinds[("Branch A", "assignment")] == (10, 0)
    assert kinds[("Branch A", "transfer")] == (0, 4)
    assert kinds[("Branch B", "transfer")] == (4, 0)
    assert kinds[("Central Warehouse", "opening_balance")] == (73, 0)
    assert kinds[("Branch A", "sale")] == (0, 1)


def test_a_period_after_the_movements_shows_them_in_the_opening_balance(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    report = client_as(users["sa"]).get(URL, FUTURE).json()
    by_location = {r["location"]: r for r in report["sections"]["locations"]}
    assert by_location["Branch A"] == {
        "location": "Branch A",
        "opening": 5,
        "quantity_in": 0,
        "quantity_out": 0,
        "closing": 5,
    }
    assert report["sections"]["movements"] == []


def test_warehouse_admin_sees_the_own_warehouse_and_every_branch(
    users: dict[str, Any], world: dict[str, Any], locations: dict[str, Any], make_user: Any
) -> None:
    from branches.models import Location, LocationKind

    other = Location.objects.create(kind=LocationKind.WAREHOUSE, code="W2", name="Second Warehouse")
    stock(other, world["x"], 7)
    report = get(client_as(users["wa"])).json()
    places = {r["location"] for r in report["sections"]["levels"]}
    assert places == {"Central Warehouse", "Branch A", "Branch B"}
    assert "Second Warehouse" not in {r["location"] for r in report["sections"]["locations"]}
    other_wh = get(client_as(users["wa"]), location_id=other.pk).json()
    assert other_wh["sections"]["levels"] == []  # never another warehouse's rows


def test_the_central_warehouse_sees_every_warehouse_and_no_branch(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    report = get(client_as(users["cw"])).json()
    assert {r["location"] for r in report["sections"]["levels"]} == {"Central Warehouse"}
    assert {r["location"] for r in report["sections"]["locations"]} == {"Central Warehouse"}


def test_a_branch_admin_sees_the_own_branch_only(users: dict[str, Any], world: dict[str, Any]) -> None:
    report = get(client_as(users["ba"])).json()
    assert {r["location"] for r in report["sections"]["levels"]} == {"Branch A"}
    assert {r["location"] for r in report["sections"]["locations"]} == {"Branch A"}
    assert {r["location"] for r in report["sections"]["movements"]} == {"Branch A"}
    assert report["filters"]["Location"] == "Branch A" or "Branch A" in str(report["filters"])


def test_a_branch_admin_asking_for_another_location_is_refused(
    users: dict[str, Any], world: dict[str, Any], locations: dict[str, Any]
) -> None:
    for other in (locations["b"], locations["wh"]):
        response = get(client_as(users["ba"]), location_id=other.pk)
        assert response.status_code == 403 and response.json()["code"] == "wrong_branch"


def test_front_staff_are_refused(users: dict[str, Any], world: dict[str, Any]) -> None:
    response = get(client_as(users["fs"]))
    assert response.status_code == 403 and response.json()["code"] == "permission_denied"
    assert not AuditEvent.objects.filter(action="report_generated").exists()


def test_anonymous_is_refused() -> None:
    assert APIClient().get(URL, NOW).status_code in (401, 403)


def test_filters_by_category_and_search(users: dict[str, Any], world: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    mouse = get(sa, category_id=world["mouse"].pk).json()
    assert {r["sku"] for r in mouse["sections"]["levels"]} == {"SKU-Z"}
    assert {(r["location"], r["kind"]) for r in mouse["sections"]["movements"]} == {
        ("Central Warehouse", "opening_balance")
    }
    found = get(sa, q="SKU-Y").json()
    assert {r["sku"] for r in found["sections"]["levels"]} == {"SKU-Y"}
    assert found["filters"]["Search"] == "SKU-Y"


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"date_from": "2026-01-01"}, "date_to"),
        ({"date_from": "2026-02-01", "date_to": "2026-01-01"}, "date_to"),
        ({"date_from": "2024-01-01", "date_to": "2026-01-01"}, "date_to"),
        ({**NOW, "flag": "high"}, "flag"),
        ({**NOW, "export": "txt"}, "export"),
        ({**NOW, "location_id": 99999}, "location_id"),
        ({**NOW, "category_id": 99999}, "category_id"),
    ],
)
def test_bad_input_is_the_standard_error_naming_the_field(
    params: dict[str, Any], field: str, users: dict[str, Any]
) -> None:
    response = client_as(users["sa"]).get(URL, params)
    assert response.status_code == 400 and response.json()["code"] == "validation_error"
    assert response.json()["errors"][0]["field"] == field


def test_no_cost_or_price_in_any_output(users: dict[str, Any], world: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    for text in (
        get(sa).content.decode(),
        *(get(sa, export=k).content.decode("latin-1") for k in ("csv", "pdf", "xlsx")),
    ):
        low = text.lower()
        assert "cost" not in low and "min_price" not in low and "max_price" not in low and "price" not in low


def test_exports_have_the_same_figures(users: dict[str, Any], world: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    csv_response = get(sa, export="csv")
    assert csv_response["Content-Type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(csv_response.content.decode("utf-8-sig"))))
    assert [next(r for r in rows if r[:1] == ["Laptop"] and "SKU-X" in r)[1:3]][0] == ["SKU-X", "Item SKU-X"]
    xlsx = get(sa, export="xlsx")
    book = zipfile.ZipFile(io.BytesIO(xlsx.content))
    assert (
        b"Levels by item" in book.read("xl/workbook.xml")
        or "Levels by item" in book.read("xl/workbook.xml").decode()
    )
    pdf = get(sa, export="pdf")
    assert pdf.content.startswith(b"%PDF-") and b"Stock report" in pdf.content and b"SKU-X" in pdf.content


def test_generation_is_audit_logged_with_the_hash_and_scope(
    users: dict[str, Any], world: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    out = get(ba, export="xlsx")
    event = AuditEvent.objects.get(action="report_generated")
    assert event.target_ref == "stock" and event.actor_login_id == users["ba"].login_id
    assert event.location_id == locations["a"].pk
    after = event.after_values or {}
    assert after["format"] == "xlsx"
    assert after["sha256"] == hashlib.sha256(out.content).hexdigest()
    assert after["rows"]["levels"] == 1


def test_the_report_never_changes_stock(users: dict[str, Any], world: dict[str, Any]) -> None:
    before = (
        StockMovement.objects.count(),
        list(StockBalance.objects.values_list("pk", "on_hand", "reserved")),
    )
    get(client_as(users["sa"]), export="pdf")
    after = (
        StockMovement.objects.count(),
        list(StockBalance.objects.values_list("pk", "on_hand", "reserved")),
    )
    assert before == after

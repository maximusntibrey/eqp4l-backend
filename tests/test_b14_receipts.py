"""B14.11 receipt number and frozen snapshot, B14.14 void issues a credit note (CR5b)."""

import json
import threading
from decimal import Decimal
from typing import Any

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from audit.models import AuditEvent
from config.append_only import AppendOnlyError
from inventory.models import Attribute, Item, ItemPrice
from sales.models import Receipt, Sale
from stock_ledger.models import StockMovement
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import bal, stock
from tests.test_b14_price_audit import at_branch, sell

SALES = "/api/v1/sales/"


@pytest.fixture
def item(locations: dict[str, Any]) -> Item:
    category = factories.category("Laptop")
    Attribute.objects.create(
        category=category, internal_key="ram", name="RAM", data_type="text", unit="GB", show_in_list=True
    )
    row = Item.objects.create(
        sku="SKU-RC",
        name="Receipt item",
        category=category,
        status="active",
        dynamic_attributes={"ram": "16"},
    )
    ItemPrice.objects.create(item=row, min_price=Decimal("80.00"), max_price=Decimal("100.00"))
    stock(locations["a"], row, 10)
    return row


def test_a_sale_gets_a_sequential_numbered_receipt_with_a_frozen_snapshot(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    first = sell(ba, item, "90.00").json()
    second = sell(ba, item, None).json()
    assert (first["receipt_number"], second["receipt_number"]) == ("RCP-000001", "RCP-000002")
    receipts = call(ba, "GET", f"{SALES}{first['id']}/receipts/").json()
    assert [r["number"] for r in receipts] == ["RCP-000001"]
    snap = receipts[0]["snapshot"]
    assert snap["shop"] and snap["branch"]["code"] == locations["a"].code
    assert snap["customer"]["name"] == "Ama Mensah" and snap["staff"] == users["ba"].login_id
    assert snap["total"] == "90.00" and snap["sale_reference"] == first["reference"]
    line = snap["lines"][0]
    assert line["category"] == "Laptop" and line["attributes"] == [
        {"name": "RAM", "unit": "GB", "value": "16"}
    ]
    assert (line["quantity"], line["unit_price"], line["line_total"]) == (1, "90.00", "90.00")


def test_the_snapshot_never_carries_minimum_cost_or_discount(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    sale = sell(ba, item, "85.00").json()
    text = json.dumps(call(ba, "GET", f"{SALES}{sale['id']}/receipts/").json()).lower()
    for word in ("min_price", "minimum", "cost", "discount", "max_price", "80.00", "100.00"):
        assert word not in text
    assert "80.00" not in json.dumps(Receipt.objects.get().snapshot)


def test_the_snapshot_is_frozen_when_prices_and_names_change_later(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    sale = sell(ba, item, "90.00").json()
    before = call(ba, "GET", f"{SALES}{sale['id']}/receipts/").json()
    Item.objects.filter(pk=item.pk).update(name="Renamed", dynamic_attributes={"ram": "32"})
    ItemPrice.objects.filter(item=item).update(max_price=Decimal("500.00"))
    assert call(ba, "GET", f"{SALES}{sale['id']}/receipts/").json() == before


def test_the_database_refuses_to_update_or_delete_a_receipt(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    sell(at_branch(users, "ba", locations["a"]), item, None)
    receipt = Receipt.objects.get()
    with pytest.raises(AppendOnlyError):  # layer 1: the model
        Receipt.objects.filter(pk=receipt.pk).update(snapshot={})
    with pytest.raises(AppendOnlyError):
        receipt.delete()
    for sql in (
        "UPDATE sales_receipt SET snapshot = '{}'",
        "DELETE FROM sales_receipt",
    ):  # layer 2: the trigger
        with (
            pytest.raises(DatabaseError, match="append-only"),
            transaction.atomic(),
            connection.cursor() as cur,
        ):
            cur.execute(sql)
    with pytest.raises(IntegrityError), transaction.atomic():
        Receipt.objects.create(
            number="RCP-999999", sequence=1, kind="receipt", sale=receipt.sale, snapshot={}
        )


def test_scope_front_staff_sees_own_branch_only_and_other_branches_get_404(
    users: dict[str, Any], locations: dict[str, Any], item: Item, make_user: Any
) -> None:
    sale = sell(at_branch(users, "fs", locations["a"]), item, None).json()
    url = f"{SALES}{sale['id']}/receipts/"
    assert call(client_as(users["sa"]), "GET", url).status_code == 200
    assert call(client_as(users["ba"]), "GET", url).status_code == 200
    assert call(client_as(make_user("branch_admin", "b")), "GET", url).status_code == 404
    assert call(client_as(users["wa"]), "GET", url).status_code == 403
    assert call(client_as(users["cw"]), "GET", url).status_code == 403
    assert call(client_as(users["ba"]), "GET", f"{SALES}999999/receipts/").status_code == 404


def test_a_refused_sale_burns_no_receipt_number(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    assert sell(ba, item, "1.00").status_code == 400
    assert sell(ba, item, None).json()["receipt_number"] == "RCP-000001"


@pytest.mark.django_db(transaction=True)
def test_concurrent_sales_get_distinct_gapless_numbers(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    clients = [at_branch(users, "ba", locations["a"]) for _ in range(4)]
    results: list[Any] = []

    def go(client: Any) -> None:
        try:
            results.append(sell(client, item, None).json()["receipt_number"])
        finally:
            connection.close()

    threads = [threading.Thread(target=go, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [f"RCP-{i:06d}" for i in range(1, 5)]


# ---- B14.14 ------------------------------------------------------------------------------------------------


def test_a_void_issues_a_numbered_credit_note_and_reverses_the_stock(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    sale = sell(ba, item, "90.00").json()
    assert bal(locations["a"], item)[0] == 9
    voided = call(ba, "POST", f"{SALES}{sale['id']}/cancel/", {"reason": "Customer returned it"})
    assert voided.status_code == 200
    body = voided.json()
    assert body["status"] == "cancelled" and body["credit_note_number"] == "CRN-000001"
    assert body["receipt_number"] == "RCP-000001"  # the original is untouched
    assert bal(locations["a"], item)[0] == 10
    assert StockMovement.objects.filter(
        movement_type="sale_cancellation", reverses_movement__isnull=False
    ).exists()
    notes = call(ba, "GET", f"{SALES}{sale['id']}/receipts/").json()
    assert [n["number"] for n in notes] == ["RCP-000001", "CRN-000001"]
    assert notes[1]["snapshot"]["original_receipt"] == "RCP-000001" and notes[1]["kind"] == "credit_note"
    assert Receipt.objects.get(number="RCP-000001").snapshot == notes[0]["snapshot"]
    assert AuditEvent.objects.filter(action="sale_cancelled", target_ref=sale["reference"]).exists()


def test_void_permissions_reason_and_double_void(
    users: dict[str, Any], locations: dict[str, Any], item: Item, make_user: Any
) -> None:
    fs = at_branch(users, "fs", locations["a"])
    sale = sell(fs, item, None).json()
    url = f"{SALES}{sale['id']}/cancel/"
    for role in ("fs", "wa", "cw"):
        assert call(client_as(users[role]), "POST", url, {"reason": "x"}).status_code == 403
    ba = client_as(users["ba"])
    assert call(ba, "POST", url, {"reason": "  "}).status_code == 400
    assert call(client_as(make_user("branch_admin", "b")), "POST", url, {"reason": "x"}).status_code == 404
    assert call(client_as(users["sa"]), "POST", url, {"reason": "Wrong item"}).status_code == 200
    assert call(ba, "POST", url, {"reason": "again"}).status_code == 409
    assert Receipt.objects.filter(kind="credit_note").count() == 1
    assert Sale.objects.get(pk=sale["id"]).status == "cancelled"

"""B14.13 (CR5b): the receipt PDF. Scoped download, audit event per download, no minimum or discount shown."""

import json
from decimal import Decimal
from typing import Any

import pytest
from rest_framework.test import APIClient

from audit.models import AuditEvent
from inventory.models import Attribute, Item, ItemPrice
from sales.models import Receipt
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock
from tests.test_b14_price_audit import at_branch, sell

URL = "/api/v1/receipts/{}/pdf/"


@pytest.fixture(autouse=True)
def _plain_pdf(settings: Any) -> None:
    settings.PDF_COMPRESSION = False  # lets the tests read the text of the file


@pytest.fixture
def item(locations: dict[str, Any]) -> Item:
    category = factories.category("Laptop")
    Attribute.objects.create(
        category=category, internal_key="ram", name="RAM", data_type="text", unit="GB", show_in_list=True
    )
    row = Item.objects.create(
        sku="SKU-PDF",
        name="Probook <b>15</b>",  # markup in a name must not be interpreted by the PDF engine
        category=category,
        status="active",
        dynamic_attributes={"ram": "16"},
    )
    ItemPrice.objects.create(item=row, min_price=Decimal("80.00"), max_price=Decimal("100.00"))
    stock(locations["a"], row, 10)
    return row


@pytest.fixture
def sold(users: dict[str, Any], locations: dict[str, Any], item: Item) -> dict[str, Any]:
    ba = at_branch(users, "ba", locations["a"])
    sale = sell(ba, item, "85.00").json()  # 15.00 below the list price: a discount that must stay hidden
    return {"sale": sale, "number": sale["receipt_number"], "ba": ba}


def test_the_download_is_a_pdf_with_the_receipt_content(sold: dict[str, Any]) -> None:
    response = sold["ba"].get(URL.format(sold["number"]))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"] == f'attachment; filename="{sold["number"]}.pdf"'
    assert response["Cache-Control"] == "no-store"
    body = response.content
    assert body.startswith(b"%PDF-") and body.rstrip().endswith(b"%%EOF")
    for text in (sold["number"], "SKU-PDF", "Ama Mensah", "85.00", "Branch A", sold["sale"]["reference"]):
        assert text.encode() in body, text
    assert b"&lt;b&gt;15&lt;/b&gt;" not in body and b"Probook" in body  # text, not markup


def test_the_pdf_never_shows_the_minimum_the_list_price_or_a_discount(sold: dict[str, Any]) -> None:
    body = sold["ba"].get(URL.format(sold["number"])).content.lower()
    for word in (b"80.00", b"100.00", b"15.00", b"discount", b"minimum", b"cost", b"min_price", b"max_price"):
        assert word not in body, word


def test_the_pdf_is_drawn_from_the_frozen_snapshot_and_is_repeatable(sold: dict[str, Any]) -> None:
    first = sold["ba"].get(URL.format(sold["number"])).content
    Item.objects.filter(sku="SKU-PDF").update(name="Renamed later")
    ItemPrice.objects.update(max_price=Decimal("999.00"))
    second = sold["ba"].get(URL.format(sold["number"])).content
    assert second == first and b"Renamed later" not in second


@pytest.mark.parametrize("who", ["sa", "ba", "fs"])
def test_who_may_download_a_receipt_of_the_own_branch(
    who: str, users: dict[str, Any], locations: dict[str, Any], sold: dict[str, Any]
) -> None:
    client = at_branch(users, who, locations["a"])
    assert client.get(URL.format(sold["number"])).status_code == 200


def test_the_super_admin_downloads_a_receipt_of_any_branch(
    users: dict[str, Any], locations: dict[str, Any], sold: dict[str, Any]
) -> None:
    sa = at_branch(users, "sa", locations["b"])  # working at B, the sale is at A
    assert sa.get(URL.format(sold["number"])).status_code == 200


def test_another_branch_cannot_download_it_and_it_looks_like_a_missing_receipt(
    users: dict[str, Any], locations: dict[str, Any], sold: dict[str, Any], make_user: Any
) -> None:
    other_ba = client_as(make_user("branch_admin", "b"))
    fs_at_b = at_branch(users, "fs", locations["b"])
    missing = sold["ba"].get(URL.format("RCP-999999"))
    for client in (other_ba, fs_at_b):
        response = client.get(URL.format(sold["number"]))
        assert response.status_code == 404 and response.json()["code"] == "not_found"
        assert response.json() == missing.json()
    assert not AuditEvent.objects.filter(action="receipt_downloaded").exists()


@pytest.mark.parametrize("who", ["wa", "cw"])
def test_warehouse_roles_are_refused(who: str, users: dict[str, Any], sold: dict[str, Any]) -> None:
    response = client_as(users[who]).get(URL.format(sold["number"]))
    assert response.status_code == 403 and response.json()["code"] == "permission_denied"


def test_anonymous_is_refused(sold: dict[str, Any]) -> None:
    assert APIClient().get(URL.format(sold["number"])).status_code in (401, 403)


def test_every_download_writes_one_audit_event_without_customer_details(
    users: dict[str, Any], locations: dict[str, Any], sold: dict[str, Any]
) -> None:
    sa = at_branch(users, "sa", locations["b"])
    sold["ba"].get(URL.format(sold["number"]))
    sa.get(URL.format(sold["number"]))
    sold["ba"].get(URL.format(sold["number"]))
    events = AuditEvent.objects.filter(action="receipt_downloaded").order_by("id")
    assert [e.actor_login_id for e in events] == [
        users["ba"].login_id,
        users["sa"].login_id,
        users["ba"].login_id,
    ]
    first = events[0]
    assert first.target_type == "receipt" and first.target_ref == sold["number"]
    assert first.location_id == locations["a"].pk and first.actor_role == "branch_admin"
    assert first.after_values == {"sale_reference": sold["sale"]["reference"], "kind": "receipt"}
    text = json.dumps([e.after_values for e in events]) + "".join(e.target_ref for e in events)
    assert "Ama" not in text and "0244123456" not in text


def test_the_branch_admin_sees_the_event_of_a_super_admin_download_at_the_own_branch(
    users: dict[str, Any], locations: dict[str, Any], sold: dict[str, Any]
) -> None:
    at_branch(users, "sa", locations["b"]).get(URL.format(sold["number"]))
    log = sold["ba"].get("/api/v1/activity-log/").json()["results"]
    assert any(row["action"] == "receipt_downloaded" for row in log)


def test_a_credit_note_downloads_with_its_own_number_and_names_the_receipt(
    sold: dict[str, Any],
) -> None:
    cancelled = call(
        sold["ba"], "POST", f"/api/v1/sales/{sold['sale']['id']}/cancel/", {"reason": "Customer returned it"}
    )
    assert cancelled.status_code == 200
    note = cancelled.json()["credit_note_number"]
    body = sold["ba"].get(URL.format(note)).content
    assert note.encode() in body and b"CREDIT NOTE" in body and sold["number"].encode() in body
    assert Receipt.objects.count() == 2


def test_an_accept_header_for_pdf_is_not_refused(sold: dict[str, Any]) -> None:
    response = sold["ba"].get(URL.format(sold["number"]), HTTP_ACCEPT="application/pdf")
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"


def test_the_pdf_is_compressed_in_normal_use(settings: Any, sold: dict[str, Any]) -> None:
    settings.PDF_COMPRESSION = True
    body = sold["ba"].get(URL.format(sold["number"])).content
    assert body.startswith(b"%PDF-") and b"Ama Mensah" not in body and b"SKU-PDF" not in body

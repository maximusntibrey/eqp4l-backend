"""B13.1 (CR3): a rejected dispatch returns the reserved stock to the sender atomically.

Status Rejected, reason required, the audit event records the return, no open shortfall is created, short
quantities keep the manual resolution path (B14.4), and a legacy rejected dispatch keeps its open shortfall.
"""

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest
from django.db import connection

from audit.models import AuditEvent
from inventory.models import Brand, Item, StockBalance
from notifications.models import Notification
from stock_ledger.models import MovementType, StockMovement
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock
from transfers.models import Dispatch

TRF = "/api/v1/dispatches/"
pytestmark = pytest.mark.django_db


@pytest.fixture
def item(db: None) -> Item:
    return Item.objects.create(
        sku="SKU-RJ",
        name="Reject item",
        category=factories.category("Laptop"),
        brand=Brand.objects.create(name="HP"),
        status="active",
    )


@pytest.fixture
def sent(users: dict[str, Any], locations: dict[str, Any], item: Item) -> dict[str, Any]:
    stock(locations["wh"], item, 10)
    made = call(
        client_as(users["wa"]),
        "POST",
        TRF,
        {"destination_id": locations["a"].pk, "lines": [{"item_id": item.pk, "quantity": 4}]},
    )
    assert made.status_code == 201, made.content
    return dict(made.json())


def bal(location: Any, item: Item) -> tuple[int, int]:
    row = StockBalance.objects.get(location=location, item=item)
    return row.on_hand, row.reserved


def reject(client: Any, dispatch: dict[str, Any], reason: str = "wrong goods", **extra: Any) -> Any:
    body = {"decision": "reject", "reason": reason}
    return call(client, "POST", f"{TRF}{dispatch['id']}/receive/", body, **extra)


def test_reject_releases_the_reserved_stock_and_writes_ledger_and_audit(
    users: dict[str, Any], locations: dict[str, Any], item: Item, sent: dict[str, Any]
) -> None:
    assert bal(locations["wh"], item) == (10, 4)
    response = reject(client_as(users["ba"]), sent)
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "rejected" and body["has_open_discrepancy"] is False
    assert bal(locations["wh"], item) == (10, 0)  # on hand unchanged, reservation released
    assert not StockBalance.objects.filter(location=locations["a"], item=item).exists()
    row = StockMovement.objects.get(movement_type=MovementType.DISPATCH_RETURN)
    assert (row.location_id, row.bucket, row.quantity_delta, row.balance_after) == (
        locations["wh"].pk,
        "reserved",
        -4,
        0,
    )
    assert row.actor_id == users["ba"].pk and row.source_ref == sent["reference"]
    event = AuditEvent.objects.get(action="dispatch_rejected", target_ref=sent["reference"])
    assert event.after_values["returned_to_sender"] == 4 and event.after_values["reason"] == "wrong goods"  # type: ignore[index]
    assert event.after_values["shortfall"] == 0  # type: ignore[index]
    assert AuditEvent.objects.filter(action="stock_posted", operation_id=row.operation_id).exists()
    assert Dispatch.objects.get(pk=sent["id"]).returned_at is not None


def test_a_reason_is_required_and_a_blank_one_changes_nothing(
    users: dict[str, Any], locations: dict[str, Any], item: Item, sent: dict[str, Any]
) -> None:
    for reason in ("", "   "):
        response = reject(client_as(users["ba"]), sent, reason)
        assert response.status_code == 400 and response.json()["errors"][0]["field"] == "reason"
    assert bal(locations["wh"], item) == (10, 4)
    assert Dispatch.objects.get(pk=sent["id"]).status == "in_transit"


def test_the_rejected_quantity_is_no_open_shortfall(users: dict[str, Any], sent: dict[str, Any]) -> None:
    reject(client_as(users["ba"]), sent)
    for key in ("sa", "wa", "ba"):
        assert call(client_as(users[key]), "GET", "/api/v1/shortfalls/").json()["results"] == []
    resolve = {"resolution": "confirm_loss", "quantity": 1, "note": "x"}
    line = sent["lines"][0]["id"]
    assert (
        call(client_as(users["sa"]), "POST", f"/api/v1/shortfalls/{line}/resolve/", resolve).status_code
        == 404
    )


def test_the_sender_can_dispatch_the_returned_stock_again(
    users: dict[str, Any], locations: dict[str, Any], item: Item, sent: dict[str, Any]
) -> None:
    reject(client_as(users["ba"]), sent)
    again = call(
        client_as(users["wa"]),
        "POST",
        TRF,
        {"destination_id": locations["b"].pk, "lines": [{"item_id": item.pk, "quantity": 10}]},
    )
    assert again.status_code == 201, again.content  # all 10 are available again


def test_a_second_decision_is_refused_and_returns_nothing_twice(
    users: dict[str, Any], locations: dict[str, Any], item: Item, sent: dict[str, Any]
) -> None:
    assert reject(client_as(users["ba"]), sent).status_code == 200
    assert reject(client_as(users["ba"]), sent).status_code == 409
    assert bal(locations["wh"], item) == (10, 0)
    assert StockMovement.objects.filter(movement_type=MovementType.DISPATCH_RETURN).count() == 1


def test_replaying_the_same_key_returns_once(
    users: dict[str, Any], locations: dict[str, Any], item: Item, sent: dict[str, Any]
) -> None:
    key, ba = str(uuid.uuid4()), client_as(users["ba"])
    assert reject(ba, sent, key=key).status_code == 200
    assert reject(ba, sent, key=key).status_code == 200
    assert StockMovement.objects.filter(movement_type=MovementType.DISPATCH_RETURN).count() == 1
    assert bal(locations["wh"], item) == (10, 0)


def test_a_partial_receipt_keeps_the_manual_shortfall_path(
    users: dict[str, Any], locations: dict[str, Any], item: Item, sent: dict[str, Any]
) -> None:
    line = sent["lines"][0]["id"]
    body = {
        "decision": "approve_partial",
        "note": "2 damaged",
        "lines": [{"line_id": line, "qty_received": 4, "qty_accepted": 2}],
    }
    assert call(client_as(users["ba"]), "POST", f"{TRF}{sent['id']}/receive/", body).status_code == 200
    assert bal(locations["wh"], item) == (
        8,
        2,
    )  # 2 stay reserved: a flagged discrepancy (B14.4 decides later)
    assert not StockMovement.objects.filter(movement_type=MovementType.DISPATCH_RETURN).exists()
    assert len(call(client_as(users["sa"]), "GET", "/api/v1/shortfalls/").json()["results"]) == 1


def test_a_legacy_rejected_dispatch_keeps_its_open_shortfall(
    users: dict[str, Any], locations: dict[str, Any], item: Item, sent: dict[str, Any]
) -> None:
    """Rows rejected before CR3 (returned_at empty) still hold reserved stock until a person resolves it."""
    row = Dispatch.objects.get(pk=sent["id"])
    line = row.lines.get()
    line.qty_received, line.qty_accepted, line.qty_rejected = 4, 0, 4
    line.save()
    Dispatch.objects.filter(pk=row.pk).update(status="rejected")
    sa = client_as(users["sa"])
    assert len(call(sa, "GET", "/api/v1/shortfalls/").json()["results"]) == 1
    assert call(sa, "GET", f"{TRF}{row.pk}/").json()["has_open_discrepancy"] is True
    assert bal(locations["wh"], item) == (10, 4)


def test_the_sending_warehouse_admin_is_told(users: dict[str, Any], sent: dict[str, Any]) -> None:
    reject(client_as(users["ba"]), sent)
    kinds = list(Notification.objects.filter(recipient=users["wa"]).values_list("type", flat=True))
    assert "dispatch_rejected" in kinds


def test_only_the_receiver_may_reject_other_roles_are_refused(
    users: dict[str, Any], locations: dict[str, Any], item: Item, sent: dict[str, Any]
) -> None:
    for key in ("wa", "fs", "cw"):
        assert reject(client_as(users[key]), sent).status_code == 403
    assert bal(locations["wh"], item) == (10, 4)
    assert reject(client_as(users["sa"]), sent).status_code == 200  # SA may decide too (M23)


@pytest.mark.django_db(transaction=True)
def test_two_simultaneous_rejections_return_exactly_once(
    users: dict[str, Any], locations: dict[str, Any], item: Item, sent: dict[str, Any]
) -> None:
    barrier = Barrier(2)

    def go() -> int:
        client = client_as(users["ba"])
        barrier.wait()
        try:
            return int(reject(client, sent).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(f.result() for f in [pool.submit(go), pool.submit(go)])
    assert codes == [200, 409]
    assert bal(locations["wh"], item) == (10, 0)
    assert StockMovement.objects.filter(movement_type=MovementType.DISPATCH_RETURN).count() == 1

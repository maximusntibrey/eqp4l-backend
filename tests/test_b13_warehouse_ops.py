"""B13.19, B13.10, B13.11, B13.12 (CR2, CR3, CR7): intake, multi-branch assignment, adjustments, transfers.

Every endpoint: allowed roles, refused roles, wrong place, bad input; balances, ledger and audit of each
workflow; idempotency; stock never negative; the last unit under concurrency.
"""

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest
from django.db import connection

from audit.models import AuditEvent
from branches.models import Location, LocationKind
from config.append_only import AppendOnlyError
from inventory.models import Item, StockBalance
from notifications.models import Notification
from stock_ledger.models import MovementType, StockMovement
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock
from warehouse.models import StockAdjustment, StockAdjustmentLine

pytestmark = pytest.mark.django_db
GRN = "/api/v1/goods-receipts/"
ASSIGN = "/api/v1/assignments/"
TRANSFER = "/api/v1/transfers/"
ADJUST = "/api/v1/stock-adjustments/"
TRF = "/api/v1/dispatches/"


@pytest.fixture
def items(db: None) -> dict[str, Item]:
    cat = factories.category("Laptop")

    def make(sku: str, status: str = "active") -> Item:
        return Item.objects.create(sku=sku, name=f"Item {sku}", category=cat, status=status)

    return {"x": make("SKU-X"), "y": make("SKU-Y"), "draft": make("SKU-D", "draft")}


@pytest.fixture
def wh2(locations: dict[str, Any]) -> Location:
    locations["wh2"] = Location.objects.create(
        kind=LocationKind.WAREHOUSE, code="WH2", name="Second Warehouse"
    )
    return locations["wh2"]


def bal(location: Any, item: Item) -> tuple[int, int, int]:
    row = StockBalance.objects.filter(location=location, item=item).first()
    return (row.on_hand, row.reserved, row.quarantined) if row else (0, 0, 0)


def err(response: Any) -> tuple[str, str | None]:
    body = response.json()
    return body["code"], body["errors"][0]["field"] if body["errors"] else None


# ---- B13.19: warehouse intake leaves unassigned warehouse stock ------------------------------------------


@pytest.mark.parametrize(("key", "status"), [("sa", 201), ("wa", 201), ("cw", 201), ("ba", 403), ("fs", 403)])
def test_intake_roles(
    key: str, status: int, users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    body = {
        "supplier_name": "Acme",
        "lines": [{"item_id": items["x"].pk, "quantity": 5, "unit_cost": "10.00"}],
    }
    response = call(client_as(users[key]), "POST", GRN, body)
    assert response.status_code == status, response.content
    if status == 201:  # on hand at the warehouse, nothing reserved for a branch: unassigned
        assert bal(locations["wh"], items["x"]) == (5, 0, 0)
        assert StockMovement.objects.filter(movement_type=MovementType.SUPPLIER_RECEIPT).count() == 1
        assert AuditEvent.objects.filter(action="goods_receipt_confirmed").exists()
    else:
        assert bal(locations["wh"], items["x"]) == (0, 0, 0)


# ---- B13.11: adjustments ---------------------------------------------------------------------------------


def adjust(
    client: Any, reason_type: str, lines: list[dict[str, Any]], reason: str = "Shelf check", **extra: Any
) -> Any:
    return call(
        client, "POST", ADJUST, {"reason_type": reason_type, "reason": reason, "lines": lines}, **extra
    )


@pytest.mark.parametrize(("key", "status"), [("sa", 201), ("wa", 201), ("cw", 201), ("ba", 403), ("fs", 403)])
def test_adjustment_roles(
    key: str, status: int, users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["wh"], items["x"], 10)
    response = adjust(client_as(users[key]), "damage", [{"item_id": items["x"].pk, "quantity": 2}])
    assert response.status_code == status, response.content
    assert bal(locations["wh"], items["x"])[0] == (8 if status == 201 else 10)
    for method, url in (("GET", ADJUST), ("GET", f"{ADJUST}1/")):
        assert (call(client_as(users[key]), method, url).status_code == 403) == (status == 403)


def test_each_reason_posts_its_own_ledger_type_and_audit(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["wh"], x, 10)
    wa = client_as(users["wa"])
    assert adjust(wa, "damage", [{"item_id": x.pk, "quantity": 2}]).status_code == 201  # 8
    assert adjust(wa, "loss", [{"item_id": x.pk, "quantity": 1}]).status_code == 201  # 7
    assert adjust(wa, "found", [{"item_id": x.pk, "quantity": 5}]).status_code == 201  # 12
    count = adjust(wa, "count_correction", [{"item_id": x.pk, "counted_quantity": 9}])  # 9: -3
    assert count.status_code == 201, count.content
    assert bal(locations["wh"], x) == (9, 0, 0)
    types = list(
        StockMovement.objects.filter(source_type="stock_adjustment")
        .order_by("id")
        .values_list("movement_type", "quantity_delta", "balance_after")
    )
    assert types == [
        ("adjustment_damage", -2, 8),
        ("adjustment_loss", -1, 7),
        ("adjustment_found", 5, 12),
        ("adjustment_count", -3, 9),
    ]
    line = count.json()["lines"][0]
    assert (line["quantity_delta"], line["counted_quantity"], line["on_hand_after"]) == (-3, 9, 9)
    assert count.json()["reference"].startswith("ADJ-") and count.json()["created_by"] == users["wa"].login_id
    events = list(AuditEvent.objects.filter(action="stock_adjusted").order_by("id"))
    assert [e.after_values["reason_type"] for e in events] == ["damage", "loss", "found", "count_correction"]  # type: ignore[index]
    shown = [dict(e.after_values or {}) for e in events]
    assert all(v["reason"] == "Shelf check" and "cost" not in str(v) for v in shown)
    last = StockMovement.objects.filter(source_type="stock_adjustment").order_by("id").last()
    assert (
        last is not None
        and AuditEvent.objects.filter(action="stock_posted", operation_id=last.operation_id).exists()
    )


def test_a_reason_is_required_and_nothing_goes_negative_or_below_reserved(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["wh"], x, 5)
    wa = client_as(users["wa"])
    for reason in ("", "   "):
        assert err(adjust(wa, "loss", [{"item_id": x.pk, "quantity": 1}], reason)) == (
            "validation_error",
            "reason",
        )
    too_many = adjust(wa, "loss", [{"item_id": x.pk, "quantity": 6}])
    assert too_many.status_code == 409 and err(too_many) == ("insufficient_stock", "lines[0].quantity")
    call(wa, "POST", TRF, {"destination_id": locations["a"].pk, "lines": [{"item_id": x.pk, "quantity": 4}]})
    reserved = adjust(wa, "damage", [{"item_id": x.pk, "quantity": 2}])  # only 1 is free: 4 are reserved
    assert reserved.status_code == 409 and err(reserved)[1] == "lines[0].quantity"
    assert bal(locations["wh"], x) == (5, 4, 0)
    assert (
        StockAdjustment.objects.count() == 0
        and StockMovement.objects.filter(source_type="stock_adjustment").count() == 0
    )


@pytest.mark.parametrize(
    "body",
    [
        {"reason_type": "theft", "reason": "x", "lines": [{"item_id": 1, "quantity": 1}]},  # unknown reason
        {"reason_type": "loss", "reason": "x", "lines": []},
        {"reason_type": "loss", "reason": "x"},
        {"reason_type": "loss", "reason": "x", "lines": [{"item_id": 1}]},  # no quantity
        {"reason_type": "loss", "reason": "x", "lines": [{"item_id": 1, "quantity": 0}]},
        {
            "reason_type": "count_correction",
            "reason": "x",
            "lines": [{"item_id": 1, "quantity": 3}],
        },  # no count
        {
            "reason_type": "loss",
            "reason": "x",
            "lines": [{"item_id": 1, "quantity": 1}, {"item_id": 1, "quantity": 1}],
        },
        {"reason_type": "loss", "reason": "x", "lines": [{"item_id": 999999, "quantity": 1}]},
    ],
)
def test_bad_adjustment_input_is_a_400_and_changes_nothing(
    body: dict[str, Any], users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["wh"], items["x"], 5)
    for line in body.get("lines", []):
        if line.get("item_id") == 1:
            line["item_id"] = items["x"].pk
    response = call(client_as(users["wa"]), "POST", ADJUST, body)
    assert response.status_code == 400 and response.json()["code"] == "validation_error", response.content
    assert bal(locations["wh"], items["x"]) == (5, 0, 0) and StockAdjustment.objects.count() == 0


def test_a_count_equal_to_the_system_quantity_and_a_draft_item_are_refused(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["wh"], items["x"], 5)
    wa = client_as(users["wa"])
    same = adjust(wa, "count_correction", [{"item_id": items["x"].pk, "counted_quantity": 5}])
    assert same.status_code == 400 and err(same)[1] == "lines[0].quantity"
    assert adjust(wa, "found", [{"item_id": items["draft"].pk, "quantity": 1}]).status_code == 400


def test_a_warehouse_admin_adjusts_only_their_own_warehouse_central_and_sa_any(
    users: dict[str, Any], locations: dict[str, Any], wh2: Location, items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["wh"], x, 5)
    stock(wh2, x, 5)
    line = [{"item_id": x.pk, "quantity": 1}]
    wa = client_as(users["wa"])
    other = call(
        wa, "POST", ADJUST, {"warehouse_id": wh2.pk, "reason_type": "loss", "reason": "r", "lines": line}
    )
    assert other.status_code == 403 and other.json()["code"] == "wrong_branch"
    assert (
        call(wa, "POST", ADJUST, {"reason_type": "loss", "reason": "r", "lines": line}).status_code == 400
    )  # id needed
    for key in ("sa", "cw"):
        body = {"warehouse_id": wh2.pk, "reason_type": "loss", "reason": "r", "lines": line}
        assert call(client_as(users[key]), "POST", ADJUST, body).status_code == 201
    branch = call(
        client_as(users["sa"]),
        "POST",
        ADJUST,
        {"warehouse_id": locations["a"].pk, "reason_type": "loss", "reason": "r", "lines": line},
    )
    assert branch.status_code == 400  # a branch is not a warehouse
    assert bal(wh2, x)[0] == 3 and bal(locations["wh"], x)[0] == 5


def test_adjustment_history_is_scoped_and_append_only(
    users: dict[str, Any], locations: dict[str, Any], wh2: Location, items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["wh"], x, 5)
    stock(wh2, x, 5)
    own = {"warehouse_id": locations["wh"].pk, "reason_type": "loss", "reason": "r"}
    made = call(client_as(users["wa"]), "POST", ADJUST, {**own, "lines": [{"item_id": x.pk, "quantity": 1}]})
    other = call(
        client_as(users["sa"]),
        "POST",
        ADJUST,
        {
            "warehouse_id": wh2.pk,
            "reason_type": "loss",
            "reason": "r",
            "lines": [{"item_id": x.pk, "quantity": 1}],
        },
    )
    assert len(call(client_as(users["wa"]), "GET", ADJUST).json()["results"]) == 1
    assert len(call(client_as(users["sa"]), "GET", ADJUST).json()["results"]) == 2
    assert len(call(client_as(users["cw"]), "GET", ADJUST).json()["results"]) == 2
    assert (
        call(client_as(users["wa"]), "GET", f"{ADJUST}{other.json()['id']}/").status_code == 404
    )  # out of scope
    assert call(client_as(users["wa"]), "GET", f"{ADJUST}{made.json()['id']}/").status_code == 200
    row = StockAdjustment.objects.get(pk=made.json()["id"])
    with pytest.raises(AppendOnlyError):
        row.reason = "edited"
        row.save()
    with pytest.raises(AppendOnlyError):
        StockAdjustmentLine.objects.all().delete()


def test_the_idempotency_key_makes_a_replay_adjust_once(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["wh"], items["x"], 5)
    wa, key = client_as(users["wa"]), str(uuid.uuid4())
    one = adjust(wa, "loss", [{"item_id": items["x"].pk, "quantity": 1}], key=key)
    two = adjust(wa, "loss", [{"item_id": items["x"].pk, "quantity": 1}], key=key)
    assert one.status_code == two.status_code == 201 and one.json()["id"] == two.json()["id"]
    assert bal(locations["wh"], items["x"])[0] == 4 and StockAdjustment.objects.count() == 1
    assert call(wa, "POST", ADJUST, {}, key=False).status_code == 400  # the key is required


def test_anonymous_gets_401(api: Any) -> None:
    assert api.get(ADJUST).status_code in (401, 403)


@pytest.mark.django_db(transaction=True)
def test_two_adjustments_of_the_last_units_remove_them_once(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["wh"], items["x"], 3)
    barrier = Barrier(2)

    def go() -> int:
        client = client_as(users["wa"])
        barrier.wait()
        try:
            return int(adjust(client, "loss", [{"item_id": items["x"].pk, "quantity": 3}]).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(f.result() for f in [pool.submit(go), pool.submit(go)])
    assert codes == [201, 409]
    assert bal(locations["wh"], items["x"]) == (0, 0, 0)


# ---- B13.10: assign to several branches in one atomic action ---------------------------------------------


def assign(client: Any, branches: list[dict[str, Any]], **extra: Any) -> Any:
    return call(client, "POST", ASSIGN, {"branches": branches}, **extra)


def entry(location: Any, *lines: tuple[Item, int]) -> dict[str, Any]:
    return {"destination_id": location.pk, "lines": [{"item_id": i.pk, "quantity": q} for i, q in lines]}


@pytest.mark.parametrize(("key", "status"), [("sa", 201), ("wa", 201), ("cw", 201), ("ba", 403), ("fs", 403)])
def test_assignment_roles(
    key: str, status: int, users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["wh"], items["x"], 10)
    response = assign(client_as(users[key]), [entry(locations["a"], (items["x"], 2))])
    assert response.status_code == status, response.content
    assert bal(locations["wh"], items["x"]) == (10, 2 if status == 201 else 0, 0)


def test_one_request_reaches_several_branches_and_keeps_the_stock_at_the_warehouse(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x, y = items["x"], items["y"]
    stock(locations["wh"], x, 10)
    stock(locations["wh"], y, 4)
    response = assign(
        client_as(users["wa"]),
        [entry(locations["a"], (x, 3), (y, 1)), entry(locations["b"], (x, 5))],
    )
    assert response.status_code == 201, response.content
    made = response.json()
    assert len(made) == 2 and {d["destination"]["id"] for d in made} == {locations["a"].pk, locations["b"].pk}
    assert all(d["status"] == "in_transit" and d["origin"]["id"] == locations["wh"].pk for d in made)
    assert bal(locations["wh"], x) == (10, 8, 0) and bal(locations["wh"], y) == (
        4,
        1,
        0,
    )  # stays until approval
    assert bal(locations["a"], x) == (0, 0, 0)
    moves = StockMovement.objects.filter(movement_type=MovementType.DISPATCH)
    assert moves.count() == 3 and len({m.operation_id for m in moves}) == 1  # ONE stock operation
    assert AuditEvent.objects.filter(action="dispatch_created").count() == 2
    ba_a = Notification.objects.filter(type="dispatch_incoming", recipient=users["ba"])
    assert ba_a.count() == 1 and ba_a[0].payload["origin"] == locations["wh"].name
    # each Branch Admin approves their own assignment: stock moves only now
    first = made[0]
    body = {
        "decision": "approve_all",
        "lines": [
            {"line_id": ln["id"], "qty_received": ln["qty_sent"], "qty_accepted": ln["qty_sent"]}
            for ln in first["lines"]
        ],
    }
    assert call(client_as(users["ba"]), "POST", f"{TRF}{first['id']}/receive/", body).status_code == 200
    assert bal(locations["a"], x)[0] == 3 and bal(locations["wh"], x) == (7, 5, 0)


def test_over_assignment_names_the_line_and_saves_nothing(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["wh"], x, 10)
    wa = client_as(users["wa"])
    # each branch alone fits (6 and 6 of 10) but together they do not: the SECOND line is the one named
    response = assign(wa, [entry(locations["a"], (x, 6)), entry(locations["b"], (x, 6))])
    assert response.status_code == 409 and err(response) == (
        "insufficient_stock",
        "branches[1].lines[0].quantity",
    )
    assert "4 left" in response.json()["message"]
    assert (
        bal(locations["wh"], x) == (10, 0, 0)
        and not StockMovement.objects.filter(movement_type="dispatch").exists()
    )
    from transfers.models import Dispatch

    assert Dispatch.objects.count() == 0
    # stock already reserved by an earlier dispatch counts too
    assert assign(wa, [entry(locations["a"], (x, 7))]).status_code == 201
    again = assign(wa, [entry(locations["b"], (x, 4))])
    assert again.status_code == 409 and err(again)[1] == "branches[0].lines[0].quantity"


@pytest.mark.parametrize(
    "case",
    [
        "empty",
        "duplicate_branch",
        "warehouse_destination",
        "unknown_branch",
        "draft_item",
        "twice_in_branch",
        "zero_qty",
        "inactive",
    ],
)
def test_bad_assignment_input_is_a_400_and_saves_nothing(
    case: str, users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["wh"], x, 10)
    a, b = locations["a"], locations["b"]
    if case == "inactive":
        Location.objects.filter(pk=b.pk).update(is_active=False)
    branches = {
        "empty": [],
        "duplicate_branch": [entry(a, (x, 1)), entry(a, (x, 1))],
        "warehouse_destination": [entry(locations["wh"], (x, 1))],
        "unknown_branch": [{"destination_id": 999999, "lines": [{"item_id": x.pk, "quantity": 1}]}],
        "draft_item": [entry(a, (items["draft"], 1))],
        "twice_in_branch": [entry(a, (x, 1), (x, 1))],
        "zero_qty": [entry(a, (x, 0))],
        "inactive": [entry(a, (x, 1)), entry(b, (x, 1))],
    }[case]
    response = assign(client_as(users["wa"]), branches)
    assert response.status_code == 400 and response.json()["code"] == "validation_error", response.content
    assert bal(locations["wh"], x) == (10, 0, 0)


def test_the_error_for_a_later_branch_names_that_branchs_line(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["wh"], x, 10)
    response = assign(
        client_as(users["wa"]), [entry(locations["a"], (x, 1)), entry(locations["b"], (items["draft"], 1))]
    )
    assert err(response) == ("validation_error", "branches[1].lines[0].item_id")


def test_a_warehouse_admin_assigns_only_from_their_own_warehouse(
    users: dict[str, Any], locations: dict[str, Any], wh2: Location, items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(wh2, x, 5)
    body = {"warehouse_id": wh2.pk, "branches": [entry(locations["a"], (x, 1))]}
    denied = call(client_as(users["wa"]), "POST", ASSIGN, body)
    assert denied.status_code == 403 and denied.json()["code"] == "wrong_branch"
    assert call(client_as(users["cw"]), "POST", ASSIGN, body).status_code == 201


def test_assignment_replay_with_the_same_key_assigns_once(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["wh"], x, 10)
    wa, key = client_as(users["wa"]), str(uuid.uuid4())
    branches = [entry(locations["a"], (x, 2)), entry(locations["b"], (x, 3))]
    one, two = assign(wa, branches, key=key), assign(wa, branches, key=key)
    assert one.status_code == two.status_code == 201 and one.json() == two.json()
    assert bal(locations["wh"], x) == (10, 5, 0)


@pytest.mark.django_db(transaction=True)
def test_two_simultaneous_assignments_of_the_last_units_exactly_one_wins(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["wh"], x, 5)
    barrier = Barrier(2)

    def go(branch: str) -> int:
        client = client_as(users["wa"])
        barrier.wait()
        try:
            return int(assign(client, [entry(locations[branch], (x, 5))]).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(f.result() for f in [pool.submit(go, "a"), pool.submit(go, "b")])
    assert codes == [201, 409]
    assert bal(locations["wh"], x) == (5, 5, 0)


# ---- B13.12: transfers between locations -----------------------------------------------------------------


def transfer(client: Any, origin: Any, destination: Any, *lines: tuple[Item, int], **extra: Any) -> Any:
    body = {
        "origin_id": origin.pk,
        "destination_id": destination.pk,
        "lines": [{"item_id": i.pk, "quantity": q} for i, q in lines],
    }
    return call(client, "POST", TRANSFER, body, **extra)


def test_super_admin_moves_stock_branch_to_branch_and_the_receiver_approves(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["a"], x, 6)
    made = transfer(client_as(users["sa"]), locations["a"], locations["b"], (x, 4))
    assert made.status_code == 201, made.content
    body = made.json()
    assert body["origin"]["id"] == locations["a"].pk and body["destination"]["id"] == locations["b"].pk
    assert bal(locations["a"], x) == (6, 4, 0)  # reserved at the sender until the receiver decides
    assert AuditEvent.objects.filter(action="transfer_created", target_ref=body["reference"]).exists()
    ba_b = Notification.objects.filter(type="dispatch_incoming")
    assert ba_b.count() == 0  # no Branch Admin exists at B in this fixture
    receiver = client_as(users["sa"])
    line = body["lines"][0]
    approve = {
        "decision": "approve_all",
        "lines": [{"line_id": line["id"], "qty_received": 4, "qty_accepted": 4}],
    }
    assert call(receiver, "POST", f"{TRF}{body['id']}/receive/", approve).status_code == 200
    assert bal(locations["a"], x) == (2, 0, 0) and bal(locations["b"], x) == (4, 0, 0)


def test_a_rejected_transfer_goes_back_to_the_sending_branch(
    users: dict[str, Any], locations: dict[str, Any], make_user: Any, items: dict[str, Item]
) -> None:
    x = items["x"]
    ba_b = make_user("branch_admin", "b")
    stock(locations["a"], x, 6)
    made = transfer(client_as(users["ba"]), locations["a"], locations["b"], (x, 4))
    assert made.status_code == 201, made.content
    assert Notification.objects.filter(type="dispatch_incoming", recipient=ba_b).count() == 1
    sender_view = call(client_as(users["ba"]), "GET", f"{TRF}{made.json()['id']}/")
    assert sender_view.status_code == 200  # the sending Branch Admin follows the transfer
    assert (
        call(
            client_as(users["ba"]),
            "POST",
            f"{TRF}{made.json()['id']}/receive/",
            {"decision": "reject", "reason": "x"},
        ).status_code
        == 404
    )
    rejected = call(
        client_as(ba_b),
        "POST",
        f"{TRF}{made.json()['id']}/receive/",
        {"decision": "reject", "reason": "wrong model"},
    )
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    assert bal(locations["a"], x) == (6, 0, 0) and bal(locations["b"], x) == (0, 0, 0)


@pytest.mark.parametrize(("key", "status"), [("sa", 201), ("ba", 201), ("wa", 403), ("fs", 403), ("cw", 403)])
def test_transfer_roles_branch_to_branch(
    key: str, status: int, users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    response = transfer(client_as(users[key]), locations["a"], locations["b"], (items["x"], 1))
    assert response.status_code == status, response.content


def test_a_branch_admin_cannot_send_another_branchs_stock(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["b"], x, 5)  # the BA works at A
    denied = transfer(client_as(users["ba"]), locations["b"], locations["a"], (x, 1))
    assert denied.status_code == 403 and denied.json()["code"] == "wrong_branch"
    assert bal(locations["b"], x) == (5, 0, 0)
    warehouse = transfer(client_as(users["ba"]), locations["wh"], locations["a"], (x, 1))
    assert warehouse.status_code in (400, 403)


def test_warehouse_to_warehouse_is_for_super_admin_only(
    users: dict[str, Any], locations: dict[str, Any], wh2: Location, items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["wh"], x, 5)
    made = transfer(client_as(users["sa"]), locations["wh"], wh2, (x, 3))
    assert made.status_code == 201, made.content
    assert bal(locations["wh"], x) == (5, 3, 0)
    sa = client_as(users["sa"])
    line = made.json()["lines"][0]
    approve = {
        "decision": "approve_all",
        "lines": [{"line_id": line["id"], "qty_received": 3, "qty_accepted": 3}],
    }
    assert call(sa, "POST", f"{TRF}{made.json()['id']}/receive/", approve).status_code == 200
    assert bal(locations["wh"], x) == (2, 0, 0) and bal(wh2, x) == (3, 0, 0)
    for key in ("wa", "cw", "fs"):
        assert transfer(client_as(users[key]), locations["wh"], wh2, (x, 1)).status_code == 403


def test_a_rejected_warehouse_to_warehouse_transfer_returns_the_stock_to_the_sender_atomically(
    users: dict[str, Any], locations: dict[str, Any], wh2: Location, items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["wh"], x, 5)
    sa = client_as(users["sa"])
    made = transfer(sa, locations["wh"], wh2, (x, 3))
    assert made.status_code == 201, made.content
    url = f"{TRF}{made.json()['id']}/receive/"
    assert bal(locations["wh"], x) == (5, 3, 0)
    for reason in ("", "   "):  # a reason is required; nothing changes
        refused = call(sa, "POST", url, {"decision": "reject", "reason": reason})
        assert refused.status_code == 400 and refused.json()["errors"][0]["field"] == "reason"
    assert bal(locations["wh"], x) == (5, 3, 0)
    done = call(sa, "POST", url, {"decision": "reject", "reason": "wrong goods"})
    assert done.status_code == 200 and done.json()["status"] == "rejected", done.content
    assert bal(locations["wh"], x) == (5, 0, 0)  # reservation released, on hand unchanged
    assert not StockBalance.objects.filter(location=wh2, item=x).exists()
    move = StockMovement.objects.get(movement_type=MovementType.DISPATCH_RETURN)
    assert (move.location_id, move.bucket, move.quantity_delta, move.balance_after) == (
        locations["wh"].pk,
        "reserved",
        -3,
        0,
    )
    assert AuditEvent.objects.filter(action="dispatch_rejected", target_ref=made.json()["reference"]).exists()
    assert AuditEvent.objects.filter(action="stock_posted", operation_id=move.operation_id).exists()
    assert call(sa, "POST", url, {"decision": "reject", "reason": "again"}).status_code == 409
    assert StockMovement.objects.filter(movement_type=MovementType.DISPATCH_RETURN).count() == 1


@pytest.mark.parametrize(
    "case", ["same_place", "mixed_kinds", "unknown_origin", "inactive_destination", "draft_item", "no_lines"]
)
def test_bad_transfer_input_is_a_400_and_changes_nothing(
    case: str, users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["a"], x, 5)
    a, b = locations["a"], locations["b"]
    if case == "inactive_destination":
        Location.objects.filter(pk=b.pk).update(is_active=False)
    body: dict[str, Any] = {
        "origin_id": a.pk,
        "destination_id": b.pk,
        "lines": [{"item_id": x.pk, "quantity": 1}],
    }
    if case == "same_place":
        body["destination_id"] = a.pk
    if case == "mixed_kinds":
        body["destination_id"] = locations["wh"].pk
    if case == "unknown_origin":
        body["origin_id"] = 999999
    if case == "draft_item":
        body["lines"] = [{"item_id": items["draft"].pk, "quantity": 1}]
    if case == "no_lines":
        body["lines"] = []
    response = call(client_as(users["sa"]), "POST", TRANSFER, body)
    assert response.status_code == 400, response.content
    assert bal(a, x) == (5, 0, 0)


def test_a_transfer_cannot_take_more_than_is_available_and_stock_never_goes_negative(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["a"], x, 3)
    sa = client_as(users["sa"])
    assert transfer(sa, locations["a"], locations["b"], (x, 4)).status_code == 409
    assert transfer(sa, locations["a"], locations["b"], (x, 3)).status_code == 201
    assert transfer(sa, locations["a"], locations["b"], (x, 1)).status_code == 409  # all 3 are reserved
    assert bal(locations["a"], x) == (3, 3, 0)


@pytest.mark.django_db(transaction=True)
def test_two_simultaneous_transfers_of_the_last_unit_exactly_one_wins(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    x = items["x"]
    stock(locations["a"], x, 1)
    barrier = Barrier(2)

    def go() -> int:
        client = client_as(users["sa"])
        barrier.wait()
        try:
            return int(transfer(client, locations["a"], locations["b"], (x, 1)).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(f.result() for f in [pool.submit(go), pool.submit(go)])
    assert codes == [201, 409]
    assert bal(locations["a"], x) == (1, 1, 0)


def test_the_transfer_replay_creates_one_dispatch(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    sa, key = client_as(users["sa"]), str(uuid.uuid4())
    one = transfer(sa, locations["a"], locations["b"], (items["x"], 2), key=key)
    two = transfer(sa, locations["a"], locations["b"], (items["x"], 2), key=key)
    assert one.status_code == two.status_code == 201 and one.json()["id"] == two.json()["id"]
    assert bal(locations["a"], items["x"]) == (5, 2, 0)

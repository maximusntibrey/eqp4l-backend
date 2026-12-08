"""B16.1 (CR7): branch stock adjustments and reversals with approval.

Every endpoint: allowed roles, refused roles, wrong branch, bad input; balances, ledger and audit of each
workflow; self-approval; reversals; idempotency; the append-only rows; and two approvers racing for the last
units (exactly one wins).
"""

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest
from django.db import connection, transaction
from django.db.utils import DatabaseError

from audit.models import AuditEvent
from config.append_only import AppendOnlyError
from inventory.models import Item, StockBalance
from notifications.models import Notification
from stock_ledger.models import MovementType, StockMovement
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock
from warehouse.models import (
    AdjustmentDecision,
    AdjustmentRequest,
    StockAdjustment,
)

pytestmark = pytest.mark.django_db
REQ = "/api/v1/branch-adjustments/"
WH_ADJUST = "/api/v1/stock-adjustments/"


@pytest.fixture
def items(db: None) -> dict[str, Item]:
    cat = factories.category("Laptop")

    def make(sku: str, status: str = "active") -> Item:
        return Item.objects.create(sku=sku, name=f"Item {sku}", category=cat, status=status)

    return {"x": make("SKU-X"), "y": make("SKU-Y"), "draft": make("SKU-D", "draft")}


@pytest.fixture
def ba_b(make_user: Any) -> Any:
    return make_user("branch_admin", "b")


@pytest.fixture
def ba_a2(make_user: Any) -> Any:
    return make_user("branch_admin", "a")


def fs_client(users: dict[str, Any], locations: dict[str, Any], branch: str = "a") -> Any:
    client = client_as(users["fs"])
    assert (
        call(client, "PUT", "/api/v1/working-branch/", {"branch_id": locations[branch].pk}).status_code == 200
    )
    return client


def bal(location: Any, item: Item) -> tuple[int, int, int]:
    row = StockBalance.objects.filter(location=location, item=item).first()
    return (row.on_hand, row.reserved, row.quarantined) if row else (0, 0, 0)


def file(
    client: Any,
    reason_type: str,
    lines: list[dict[str, Any]],
    reason: str = "shelf check",
    key: str | None = None,
    **extra: Any,
) -> Any:
    body: dict[str, Any] = {"reason_type": reason_type, "reason": reason, "lines": lines, **extra}
    return call(client, "POST", REQ, body, key=key)


def decide(client: Any, request_id: int, decision: str = "approved", note: str = "", **extra: Any) -> Any:
    return call(client, "POST", f"{REQ}{request_id}/decision/", {"decision": decision, "note": note}, **extra)


def err(response: Any) -> tuple[str, str | None]:
    body = response.json()
    return body["code"], body["errors"][0]["field"] if body["errors"] else None


def line(item: Item, quantity: int | None = None, counted: int | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"item_id": item.pk}
    if quantity is not None:
        out["quantity"] = quantity
    if counted is not None:
        out["counted_quantity"] = counted
    return out


# ---- filing a request: roles, scope, bad input ----


@pytest.mark.parametrize(("key", "status"), [("sa", 201), ("ba", 201), ("fs", 201), ("wa", 403), ("cw", 403)])
def test_filing_roles(
    key: str, status: int, users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    client = fs_client(users, locations) if key == "fs" else client_as(users[key])
    extra = {"branch_id": locations["a"].pk} if key == "sa" else {}
    response = file(client, "damage", [line(items["x"], 2)], **extra)
    assert response.status_code == status, response.content
    if status == 201:
        body = response.json()
        assert (
            body["status"] == "pending"
            and body["decision"] is None
            and body["branch_id"] == locations["a"].pk
        )
        assert body["reference"].startswith("ADQ-") and body["lines"][0]["quantity"] == 2
    # filing never moves stock and writes no ledger row
    assert bal(locations["a"], items["x"]) == (5, 0, 0)
    assert not StockMovement.objects.filter(movement_type=MovementType.ADJUSTMENT_DAMAGE).exists()


def test_filing_is_audited_and_notifies_the_branch_admin_and_super_admin(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    made = file(fs_client(users, locations), "loss", [line(items["x"], 1)])
    ref = made.json()["reference"]
    assert AuditEvent.objects.filter(action="adjustment_requested", target_ref=ref).count() == 1
    kinds = Notification.objects.filter(type="adjustment_requested")
    assert {n.recipient_id for n in kinds} == {users["ba"].pk, users["sa"].pk}


def test_front_staff_without_a_working_branch_and_foreign_branch_are_refused(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    fs = client_as(users["fs"])
    assert err(file(fs, "damage", [line(items["x"], 1)])) == ("validation_error", "branch_id")
    # a Branch Admin cannot name another branch: SA only may, so branch_id is ignored for BA (own branch)
    ba = client_as(users["ba"])
    made = file(ba, "damage", [line(items["x"], 1)], branch_id=locations["b"].pk)
    assert made.status_code == 201 and made.json()["branch_id"] == locations["a"].pk


def test_super_admin_must_pick_a_real_branch(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    sa = client_as(users["sa"])
    assert err(file(sa, "damage", [line(items["x"], 1)])) == ("validation_error", "branch_id")
    assert err(file(sa, "damage", [line(items["x"], 1)], branch_id=locations["wh"].pk))[1] == "branch_id"
    assert err(file(sa, "damage", [line(items["x"], 1)], branch_id=99999))[1] == "branch_id"


@pytest.mark.parametrize(
    ("reason_type", "lines", "reason", "field"),
    [
        ("damage", [], "r", "lines"),
        ("damage", [{"item_id": 1}], "r", "lines[0].quantity"),
        ("count_correction", [{"item_id": 1, "quantity": 2}], "r", "lines[0].counted_quantity"),
        ("damage", [{"item_id": 1, "quantity": 0}], "r", "lines.0.quantity"),
        ("damage", [{"item_id": 1, "quantity": 1}], "   ", "reason"),
        ("damage", [{"item_id": 1, "quantity": 1}, {"item_id": 1, "quantity": 1}], "r", "lines[1].item_id"),
        ("damage", [{"item_id": 999999, "quantity": 1}], "r", "lines[0].item_id"),
        ("nonsense", [{"item_id": 1, "quantity": 1}], "r", "reason_type"),
        ("reversal", [{"item_id": 1, "quantity": 1}], "r", "lines"),
        ("reversal", [], "r", "reverses_id"),
    ],
)
def test_bad_input_is_a_400_and_stores_nothing(
    reason_type: str,
    lines: list[dict[str, Any]],
    reason: str,
    field: str,
    users: dict[str, Any],
    locations: dict[str, Any],
    items: dict[str, Item],
) -> None:
    for entry in lines:  # item 1 stands for a real item
        if entry["item_id"] == 1:
            entry["item_id"] = items["x"].pk
    response = file(client_as(users["ba"]), reason_type, lines, reason)
    assert response.status_code == 400, response.content
    assert err(response)[1] == field
    assert AdjustmentRequest.objects.count() == 0


def test_a_draft_item_and_a_plain_reverses_id_are_refused(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    ba = client_as(users["ba"])
    assert err(file(ba, "found", [line(items["draft"], 1)])) == ("validation_error", "lines[0].item_id")
    assert err(file(ba, "found", [line(items["x"], 1)], reverses_id=1))[1] == "reverses_id"


def test_unauthenticated_is_refused(api: Any) -> None:
    assert api.get(REQ).status_code in (401, 403)
    assert api.post(REQ, {}, format="json").status_code in (401, 403)


# ---- approving: balances, ledger, audit, atomic ----


def test_the_branch_admin_approves_a_front_staff_request_and_stock_moves_once(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 10)
    stock(locations["a"], items["y"], 10)
    made = file(
        fs_client(users, locations),
        "damage",
        [line(items["x"], 3), line(items["y"], 1)],
        "dropped",
    ).json()
    response = decide(client_as(users["ba"]), made["id"], "approved", "seen")
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "approved" and body["decision"]["is_self_approval"] is False
    assert body["decision"]["adjustment_reference"].startswith("ADJ-")
    assert bal(locations["a"], items["x"]) == (7, 0, 0) and bal(locations["a"], items["y"]) == (9, 0, 0)
    rows = StockMovement.objects.filter(movement_type=MovementType.ADJUSTMENT_DAMAGE).order_by("item_id")
    assert [(r.quantity_delta, r.balance_after, r.location_id) for r in rows] == [
        (-3, 7, locations["a"].pk),
        (-1, 9, locations["a"].pk),
    ]
    assert all(
        r.actor_id == users["ba"].pk and r.source_ref == body["decision"]["adjustment_reference"]
        for r in rows
    )
    adjustment = StockAdjustment.objects.get(pk=body["decision"]["adjustment_id"])
    assert adjustment.location_id == locations["a"].pk and adjustment.reason == "dropped"
    assert AuditEvent.objects.filter(action="stock_adjusted", target_ref=adjustment.reference).count() == 1
    approved = AuditEvent.objects.get(action="adjustment_approved", target_ref=made["reference"])
    assert approved.is_self_approval is False and approved.actor_id == users["ba"].pk
    note = Notification.objects.get(type="adjustment_decided")
    assert note.recipient_id == users["fs"].pk and note.payload["decision"] == "approved"


def test_found_and_count_correction_are_judged_at_approval_time(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 10)
    ba = client_as(users["ba"])
    found = file(ba, "found", [line(items["x"], 4)]).json()
    count = file(
        client_as(users["sa"]), "count_correction", [line(items["x"], counted=6)], branch_id=locations["a"].pk
    ).json()
    assert decide(client_as(users["sa"]), found["id"]).status_code == 200  # 14
    assert bal(locations["a"], items["x"])[0] == 14
    assert decide(ba, count["id"]).status_code == 200  # count 6 against 14 now: -8
    assert bal(locations["a"], items["x"])[0] == 6
    deltas = list(
        StockMovement.objects.filter(movement_type=MovementType.ADJUSTMENT_COUNT).values_list(
            "quantity_delta", flat=True
        )
    )
    assert deltas == [-8]


def test_an_approval_that_would_go_below_the_reserved_stock_is_refused_and_stays_pending(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    StockBalance.objects.filter(location=locations["a"], item=items["x"]).update(reserved=4)
    made = file(client_as(users["ba"]), "loss", [line(items["x"], 2)]).json()
    other = file(fs_client(users, locations), "loss", [line(items["x"], 2)]).json()
    response = decide(client_as(users["sa"]), other["id"])
    assert response.status_code == 409 and err(response) == ("insufficient_stock", "lines[0].quantity")
    assert bal(locations["a"], items["x"]) == (5, 4, 0)
    assert not AdjustmentDecision.objects.exists() and not StockAdjustment.objects.exists()
    assert call(client_as(users["ba"]), "GET", f"{REQ}{other['id']}/").json()["status"] == "pending"
    assert made["status"] == "pending"


def test_rejecting_needs_a_reason_and_changes_no_stock(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    made = file(fs_client(users, locations), "loss", [line(items["x"], 2)]).json()
    ba = client_as(users["ba"])
    assert err(decide(ba, made["id"], "rejected", "  ")) == ("validation_error", "note")
    ok = decide(ba, made["id"], "rejected", "recount first")
    assert ok.status_code == 200 and ok.json()["status"] == "rejected"
    assert ok.json()["decision"]["adjustment_id"] is None
    assert bal(locations["a"], items["x"]) == (5, 0, 0)
    assert not StockMovement.objects.filter(movement_type=MovementType.ADJUSTMENT_LOSS).exists()
    assert AuditEvent.objects.filter(action="adjustment_rejected", target_ref=made["reference"]).count() == 1
    assert Notification.objects.get(type="adjustment_decided").payload["note"] == "recount first"
    assert decide(ba, made["id"]).status_code == 409  # decided once


def test_a_request_can_only_be_decided_once(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    made = file(fs_client(users, locations), "loss", [line(items["x"], 1)]).json()
    assert decide(client_as(users["ba"]), made["id"]).status_code == 200
    again = decide(client_as(users["sa"]), made["id"])
    assert again.status_code == 409 and again.json()["code"] == "conflict"
    assert bal(locations["a"], items["x"])[0] == 4 and StockAdjustment.objects.count() == 1


# ---- who may decide ----


@pytest.mark.parametrize(("key", "status"), [("fs", 403), ("wa", 403), ("cw", 403)])
def test_other_roles_cannot_decide(
    key: str, status: int, users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    made = file(client_as(users["ba"]), "loss", [line(items["x"], 1)]).json()
    assert decide(client_as(users[key]), made["id"]).status_code == status
    assert bal(locations["a"], items["x"])[0] == 5


def test_a_branch_admin_cannot_approve_their_own_request_but_a_colleague_can(
    users: dict[str, Any], ba_a2: Any, locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    ba = client_as(users["ba"])
    made = file(ba, "loss", [line(items["x"], 1)]).json()
    own = decide(ba, made["id"])
    assert own.status_code == 403 and bal(locations["a"], items["x"])[0] == 5
    assert decide(client_as(ba_a2), made["id"]).status_code == 200
    assert bal(locations["a"], items["x"])[0] == 4


def test_the_super_admin_may_approve_their_own_request_and_it_is_flagged(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    sa = client_as(users["sa"])
    made = file(sa, "loss", [line(items["x"], 2)], branch_id=locations["a"].pk).json()
    response = decide(sa, made["id"])
    assert response.status_code == 200 and response.json()["decision"]["is_self_approval"] is True
    assert bal(locations["a"], items["x"])[0] == 3
    event = AuditEvent.objects.get(action="adjustment_approved", target_ref=made["reference"])
    assert event.is_self_approval is True


def test_branch_isolation_on_reads_and_decisions(
    users: dict[str, Any], ba_b: Any, locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    made = file(client_as(users["ba"]), "loss", [line(items["x"], 1)]).json()
    other = client_as(ba_b)
    assert call(other, "GET", f"{REQ}{made['id']}/").status_code == 404
    assert decide(other, made["id"]).status_code == 404
    assert call(other, "GET", REQ).json()["results"] == []
    assert bal(locations["a"], items["x"])[0] == 5
    # front staff see only what they filed
    fs = fs_client(users, locations)
    assert call(fs, "GET", REQ).json()["results"] == []
    assert call(fs, "GET", f"{REQ}{made['id']}/").status_code == 404
    mine = file(fs, "loss", [line(items["x"], 1)]).json()
    assert [r["id"] for r in call(fs, "GET", REQ).json()["results"]] == [mine["id"]]
    # super admin sees all, BA of A sees both
    assert len(call(client_as(users["sa"]), "GET", REQ).json()["results"]) == 2
    assert len(call(client_as(users["ba"]), "GET", REQ).json()["results"]) == 2
    assert call(client_as(users["wa"]), "GET", REQ).status_code == 403
    assert call(client_as(users["cw"]), "GET", f"{REQ}{made['id']}/").status_code == 403


def test_the_list_filters_by_status_and_rejects_an_unknown_one(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 9)
    fs = fs_client(users, locations)
    one = file(fs, "loss", [line(items["x"], 1)]).json()
    two = file(fs, "loss", [line(items["x"], 1)]).json()
    decide(client_as(users["ba"]), one["id"])
    sa = client_as(users["sa"])

    def ids(status: str) -> list[int]:
        return [r["id"] for r in call(sa, "GET", f"{REQ}?status={status}").json()["results"]]

    assert ids("pending") == [two["id"]] and ids("approved") == [one["id"]] and ids("rejected") == []
    assert call(sa, "GET", f"{REQ}?status=bogus").status_code == 400


def test_the_deciding_endpoint_validates_its_body(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    ba = client_as(users["ba"])
    assert call(ba, "POST", f"{REQ}999999/decision/", {"decision": "approved"}).status_code == 404
    assert call(ba, "POST", f"{REQ}1/decision/", {"decision": "maybe"}).status_code == 400
    assert call(ba, "POST", f"{REQ}1/decision/", {}).status_code == 400


# ---- reversals ----


def posted_adjustment(
    users: dict[str, Any], locations: dict[str, Any], item: Item, kind: str, qty: int
) -> dict[str, Any]:
    made = file(client_as(users["ba"]), kind, [line(item, qty)]).json()
    done = decide(client_as(users["sa"]), made["id"])
    assert done.status_code == 200, done.content
    return {"request": made, "adjustment_id": done.json()["decision"]["adjustment_id"]}


def test_a_reversal_compensates_the_original_which_stays_visible(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 10)
    original = posted_adjustment(users, locations, items["x"], "loss", 4)  # 10 -> 6
    assert bal(locations["a"], items["x"])[0] == 6
    ba = client_as(users["ba"])
    rev = call(
        ba,
        "POST",
        REQ,
        {"reason_type": "reversal", "reason": "counted wrong", "reverses_id": original["adjustment_id"]},
    )
    assert rev.status_code == 201, rev.content
    assert rev.json()["reverses_id"] == original["adjustment_id"] and rev.json()["lines"] == []
    assert bal(locations["a"], items["x"])[0] == 6  # nothing until approved
    done = decide(client_as(users["sa"]), rev.json()["id"])
    assert done.status_code == 200, done.content
    assert bal(locations["a"], items["x"])[0] == 10
    reversal = StockAdjustment.objects.get(pk=done.json()["decision"]["adjustment_id"])
    assert reversal.reverses_id == original["adjustment_id"] and reversal.reason_type == "reversal"
    assert reversal.lines.get().quantity_delta == 4
    # ledger: both rows exist, the compensating one points at the original
    first = StockMovement.objects.get(movement_type=MovementType.ADJUSTMENT_LOSS)
    second = StockMovement.objects.get(movement_type=MovementType.ADJUSTMENT_REVERSAL)
    assert second.reverses_movement_id == first.pk and second.quantity_delta == 4
    assert StockAdjustment.objects.get(pk=original["adjustment_id"]).lines.get().quantity_delta == -4
    assert AuditEvent.objects.filter(action="stock_adjusted", target_ref=reversal.reference).count() == 1


def test_reversal_limits(users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]) -> None:
    stock(locations["a"], items["x"], 10)
    original = posted_adjustment(users, locations, items["x"], "loss", 2)
    ba = client_as(users["ba"])

    def reverse(adjustment_id: int, client: Any = ba) -> Any:
        return call(
            client, "POST", REQ, {"reason_type": "reversal", "reason": "undo", "reverses_id": adjustment_id}
        )

    first = reverse(original["adjustment_id"])
    assert first.status_code == 201
    dup = reverse(original["adjustment_id"])  # a request is already waiting
    assert dup.status_code == 409
    assert decide(client_as(users["sa"]), first.json()["id"]).status_code == 200
    assert reverse(original["adjustment_id"]).status_code == 409  # already reversed
    reversal_id = StockAdjustment.objects.get(reverses_id=original["adjustment_id"]).pk
    assert reverse(reversal_id).status_code == 409  # a reversal is not reversed
    assert reverse(999999).status_code == 400


def test_a_rejected_reversal_can_be_filed_again(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 10)
    original = posted_adjustment(users, locations, items["x"], "loss", 2)
    ba = client_as(users["ba"])
    body = {"reason_type": "reversal", "reason": "undo", "reverses_id": original["adjustment_id"]}
    first = call(ba, "POST", REQ, body).json()
    assert decide(client_as(users["sa"]), first["id"], "rejected", "no").status_code == 200
    assert call(ba, "POST", REQ, body).status_code == 201


def test_a_reversal_that_would_leave_less_than_reserved_is_refused(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 10)
    original = posted_adjustment(users, locations, items["x"], "found", 5)  # 15
    StockBalance.objects.filter(location=locations["a"], item=items["x"]).update(on_hand=7, reserved=6)
    rev = call(
        client_as(users["ba"]),
        "POST",
        REQ,
        {"reason_type": "reversal", "reason": "undo", "reverses_id": original["adjustment_id"]},
    ).json()
    response = decide(client_as(users["sa"]), rev["id"])  # 7 - 5 = 2 < reserved 6
    assert response.status_code == 409 and response.json()["code"] == "insufficient_stock"
    assert bal(locations["a"], items["x"]) == (7, 6, 0) and StockAdjustment.objects.count() == 1


def test_a_warehouse_adjustment_cannot_be_reversed_here_and_the_wrong_branch_is_refused(
    users: dict[str, Any], ba_b: Any, locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["wh"], items["x"], 10)
    stock(locations["a"], items["x"], 10)
    wh = call(
        client_as(users["wa"]),
        "POST",
        WH_ADJUST,
        {"reason_type": "loss", "reason": "r", "lines": [line(items["x"], 1)]},
    ).json()
    body = {"reason_type": "reversal", "reason": "undo", "reverses_id": wh["id"]}
    assert err(call(client_as(users["ba"]), "POST", REQ, body)) == ("validation_error", "reverses_id")
    original = posted_adjustment(users, locations, items["x"], "loss", 1)
    foreign = call(client_as(ba_b), "POST", REQ, {**body, "reverses_id": original["adjustment_id"]})
    missing = call(client_as(ba_b), "POST", REQ, {**body, "reverses_id": 999999})
    # a foreign id and a missing id look the same, so ids of other branches are not revealed
    assert foreign.status_code == missing.status_code == 400
    assert err(foreign) == err(missing) == ("validation_error", "reverses_id")


def test_the_warehouse_endpoint_never_accepts_a_reversal(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    response = call(
        client_as(users["wa"]),
        "POST",
        WH_ADJUST,
        {"reason_type": "reversal", "reason": "r", "lines": [line(items["x"], 1)]},
    )
    assert response.status_code == 400 and err(response)[1] == "reason_type"


# ---- idempotency, append-only, concurrency ----


def test_a_replayed_decision_posts_once(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    made = file(fs_client(users, locations), "loss", [line(items["x"], 1)]).json()
    ba = client_as(users["ba"])
    key = str(uuid.uuid4())
    one = decide(ba, made["id"], key=key)
    two = decide(ba, made["id"], key=key)
    assert one.status_code == two.status_code == 200 and one.json() == two.json()
    assert bal(locations["a"], items["x"])[0] == 4 and StockAdjustment.objects.count() == 1


def test_a_replayed_request_files_once(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    key = str(uuid.uuid4())
    ba = client_as(users["ba"])
    one = file(ba, "found", [line(items["x"], 1)], key=key)
    two = file(ba, "found", [line(items["x"], 1)], key=key)
    assert one.status_code == two.status_code == 201 and one.json()["id"] == two.json()["id"]
    assert AdjustmentRequest.objects.count() == 1


def test_requests_decisions_and_lines_are_append_only(
    users: dict[str, Any], locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    made = file(client_as(users["ba"]), "loss", [line(items["x"], 1)]).json()
    decide(client_as(users["sa"]), made["id"])
    row = AdjustmentRequest.objects.get(pk=made["id"])
    row.reason = "edited"
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(AppendOnlyError):
        row.delete()
    with pytest.raises(AppendOnlyError):
        AdjustmentDecision.objects.all().update(note="x")
    with pytest.raises(AppendOnlyError):
        row.lines.all().delete()
    for table in (
        "warehouse_adjustmentrequest",
        "warehouse_adjustmentdecision",
        "warehouse_adjustmentrequestline",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
            cur.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names above


@pytest.mark.django_db(transaction=True)
def test_two_approvers_deciding_one_request_post_it_once(
    users: dict[str, Any], ba_a2: Any, locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 5)
    made = file(fs_client(users, locations), "loss", [line(items["x"], 2)]).json()
    barrier = Barrier(2)

    def go(user: Any) -> int:
        client = client_as(user)
        barrier.wait()
        try:
            return int(decide(client, made["id"]).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(f.result() for f in [pool.submit(go, users["ba"]), pool.submit(go, ba_a2)])
    assert codes == [200, 409]
    assert bal(locations["a"], items["x"]) == (3, 0, 0) and StockAdjustment.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_requests_for_the_last_units_approved_together_remove_them_once(
    users: dict[str, Any], ba_a2: Any, locations: dict[str, Any], items: dict[str, Item]
) -> None:
    stock(locations["a"], items["x"], 3)
    fs = fs_client(users, locations)
    one = file(fs, "loss", [line(items["x"], 3)]).json()
    two = file(fs, "damage", [line(items["x"], 3)]).json()
    barrier = Barrier(2)

    def go(user: Any, request_id: int) -> int:
        client = client_as(user)
        barrier.wait()
        try:
            return int(decide(client, request_id).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(
            f.result() for f in [pool.submit(go, users["ba"], one["id"]), pool.submit(go, ba_a2, two["id"])]
        )
    assert codes == [200, 409]
    assert bal(locations["a"], items["x"]) == (0, 0, 0)
    assert StockMovement.objects.filter(source_type="stock_adjustment").count() == 1

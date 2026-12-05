"""B14.8 (CR7): the assignments list with status, quantities, who assigned, who decided and why."""

from decimal import Decimal
from typing import Any

import pytest

from inventory.models import Item, ItemPrice
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

URL = "/api/v1/assignments/"


@pytest.fixture
def world(users: dict[str, Any], locations: dict[str, Any], make_user: Any) -> dict[str, Any]:
    """Three assignments: A approves in full, B rejects with a reason, A has one still pending."""
    item = Item.objects.create(
        sku="SKU-AS", name="Assigned", category=factories.category("Laptop"), status="active"
    )
    ItemPrice.objects.create(item=item, min_price=Decimal("5.00"), max_price=Decimal("9.00"))
    stock(locations["wh"], item, 50)
    ba_b = make_user("branch_admin", "b")
    sa = client_as(users["sa"])

    def assign(branch: Any, qty: int) -> dict[str, Any]:
        body = {"branches": [{"destination_id": branch.pk, "lines": [{"item_id": item.pk, "quantity": qty}]}]}
        made = call(sa, "POST", URL, body)
        assert made.status_code == 201, made.content
        return dict(made.json()[0])

    approved, rejected = assign(locations["a"], 5), assign(locations["b"], 7)
    pending = assign(locations["a"], 2)
    done = call(
        client_as(users["ba"]),
        "POST",
        f"/api/v1/dispatches/{approved['id']}/receive/",
        {
            "decision": "approve_all",
            "lines": [{"line_id": approved["lines"][0]["id"], "qty_received": 5, "qty_accepted": 5}],
        },
    )
    assert done.status_code == 200, done.content
    nope = call(
        client_as(ba_b), "POST", f"/api/v1/dispatches/{rejected['id']}/receive/", {"decision": "reject"}
    )
    assert nope.status_code == 400  # a reason is required
    gone = call(
        client_as(ba_b),
        "POST",
        f"/api/v1/dispatches/{rejected['id']}/receive/",
        {"decision": "reject", "reason": "Wrong model"},
    )
    assert gone.status_code == 200, gone.content
    return {"item": item, "ba_b": ba_b, "ids": (approved["id"], rejected["id"], pending["id"])}


def rows(client: Any, **params: Any) -> list[dict[str, Any]]:
    response = client.get(URL, params)
    assert response.status_code == 200, response.content
    return list(response.json()["results"])


def test_the_list_shows_status_quantities_who_assigned_who_decided_and_why(
    users: dict[str, Any], world: dict[str, Any], locations: dict[str, Any]
) -> None:
    approved_id, rejected_id, pending_id = world["ids"]
    by_id = {r["id"]: r for r in rows(client_as(users["sa"]))}
    assert set(by_id) == {approved_id, rejected_id, pending_id}
    approved, rejected, pending = by_id[approved_id], by_id[rejected_id], by_id[pending_id]
    assert (approved["status"], pending["status"], rejected["status"]) == ("approved", "pending", "rejected")
    assert approved["lines"][0]["quantity"] == 5 and approved["lines"][0]["quantity_accepted"] == 5
    assert approved["assigned_by"] == users["sa"].login_id and approved["decided_by"] == users["ba"].login_id
    assert approved["warehouse"]["id"] == locations["wh"].pk and approved["branch"]["id"] == locations["a"].pk
    assert approved["returned_to_unassigned"] is False and approved["partial"] is False
    assert rejected["decided_by"] == world["ba_b"].login_id and rejected["decision_note"] == "Wrong model"
    assert rejected["returned_to_unassigned"] is True  # B13.1: back in the warehouse's unassigned stock
    assert rejected["lines"][0]["quantity_accepted"] == 0 and rejected["lines"][0]["quantity_rejected"] == 7
    assert (
        pending["decided_by"] is None and pending["decided_at"] is None and pending["decision_note"] is None
    )
    assert pending["lines"][0]["quantity_accepted"] is None


def test_a_partial_approval_is_approved_and_flagged_partial(
    users: dict[str, Any], locations: dict[str, Any], world: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    pending_id = world["ids"][2]
    line = next(r for r in rows(sa) if r["id"] == pending_id)["lines"][0]
    done = call(
        client_as(users["ba"]),
        "POST",
        f"/api/v1/dispatches/{pending_id}/receive/",
        {
            "decision": "approve_partial",
            "note": "One broken",
            "lines": [{"line_id": line["id"], "qty_received": 2, "qty_accepted": 1}],
        },
    )
    assert done.status_code == 200
    row = next(r for r in rows(sa) if r["id"] == pending_id)
    assert row["status"] == "approved" and row["partial"] is True and row["decision_note"] == "One broken"
    assert (row["lines"][0]["quantity"], row["lines"][0]["quantity_accepted"]) == (2, 1)


def test_filters_by_status_branch_and_warehouse(
    users: dict[str, Any], world: dict[str, Any], locations: Any
) -> None:
    sa = client_as(users["sa"])
    approved_id, rejected_id, pending_id = world["ids"]
    assert [r["id"] for r in rows(sa, status="pending")] == [pending_id]
    assert [r["id"] for r in rows(sa, status="approved")] == [approved_id]
    assert [r["id"] for r in rows(sa, status="rejected")] == [rejected_id]
    assert {r["id"] for r in rows(sa, branch_id=locations["a"].pk)} == {approved_id, pending_id}
    assert (
        len(rows(sa, warehouse_id=locations["wh"].pk)) == 3 and rows(sa, warehouse_id=locations["a"].pk) == []
    )
    assert sa.get(URL, {"status": "maybe"}).status_code == 400
    assert sa.get(URL, {"branch_id": "x"}).status_code == 400
    assert sa.get(URL, {"page_size": 2}).json()["count"] == 3


def test_a_branch_admin_sees_only_the_assignments_to_the_own_branch(
    users: dict[str, Any], world: dict[str, Any], locations: Any
) -> None:
    approved_id, rejected_id, pending_id = world["ids"]
    ba_a, ba_b = client_as(users["ba"]), client_as(world["ba_b"])
    assert {r["id"] for r in rows(ba_a)} == {approved_id, pending_id}  # incoming list: own branch only
    assert {r["id"] for r in rows(ba_b)} == {rejected_id}
    assert {r["id"] for r in rows(ba_a, status="pending")} == {pending_id}
    assert {r["id"] for r in rows(ba_a, branch_id=locations["a"].pk)} == {approved_id, pending_id}
    other = ba_a.get(URL, {"branch_id": locations["b"].pk})  # asking for another branch is refused
    assert other.status_code == 403 and other.json()["code"] == "wrong_branch"


def test_the_warehouse_roles_see_the_assignments_of_their_warehouses(
    users: dict[str, Any], world: dict[str, Any], locations: Any, make_user: Any
) -> None:
    assert len(rows(client_as(users["wa"]))) == 3
    assert len(rows(client_as(users["cw"]))) == 3
    from branches.models import Location, LocationKind

    second = Location.objects.create(kind=LocationKind.WAREHOUSE, code="WH2", name="Second Warehouse")
    other_wa = make_user("warehouse_admin", "wh")
    other_wa.permanent_location = second
    other_wa.save()
    assert rows(client_as(other_wa)) == []  # another warehouse's assignments are not theirs
    refused = client_as(other_wa).get(URL, {"warehouse_id": locations["wh"].pk})
    assert refused.status_code == 403 and refused.json()["code"] == "wrong_branch"


def test_front_staff_and_anonymous_are_refused(
    users: dict[str, Any], world: dict[str, Any], api: Any
) -> None:
    fs = client_as(users["fs"])
    assert fs.get(URL).status_code == 403
    assert api.get(URL).status_code == 401


def test_the_list_carries_no_price_or_cost(users: dict[str, Any], world: dict[str, Any]) -> None:
    text = str(rows(client_as(users["ba"])) + rows(client_as(users["wa"])))
    assert "price" not in text and "cost" not in text


def test_a_branch_to_branch_transfer_is_not_an_assignment(
    users: dict[str, Any], world: dict[str, Any], locations: Any
) -> None:
    stock(locations["a"], world["item"], 5)
    made = call(
        client_as(users["sa"]),
        "POST",
        "/api/v1/transfers/",
        {
            "origin_id": locations["a"].pk,
            "destination_id": locations["b"].pk,
            "lines": [{"item_id": world["item"].pk, "quantity": 1}],
        },
    )
    assert made.status_code == 201
    assert made.json()["id"] not in {r["id"] for r in rows(client_as(users["sa"]))}

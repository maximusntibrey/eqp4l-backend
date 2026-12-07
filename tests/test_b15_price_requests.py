# mypy: disable-error-code="index, union-attr, arg-type"
"""B15.7 (CR6b) branch price change requests."""

import json
import uuid
from decimal import Decimal
from typing import Any

import pytest

from audit.models import AuditEvent
from inventory.models import BranchPrice, Item, ItemPrice, PriceChangeRequest
from notifications.models import Notification
from tests import factories
from tests.api import call, client_as
from tests.test_b14_price_audit import at_branch

URL = "/api/v1/price-requests/"


@pytest.fixture
def item(locations: dict[str, Any]) -> Item:
    row = Item.objects.create(
        sku="SKU-PR", name="Request item", category=factories.category("Laptop"), status="active"
    )
    ItemPrice.objects.create(item=row, min_price=Decimal("80.00"), max_price=Decimal("100.00"))
    return row


def ask(client: Any, item: Item, **over: Any) -> Any:
    body = {
        "item_id": item.pk,
        "proposed_max": "120.00",
        "proposed_min": "90.00",
        "reason": "Competitor price",
    }
    body.update(over)
    return call(client, "POST", URL, body)


def test_a_branch_admin_submits_for_the_own_branch(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = client_as(users["ba"])
    response = ask(ba, item)
    assert response.status_code == 201, response.content
    data = response.json()
    assert data["status"] == "pending" and data["branch_id"] == locations["a"].pk and data["sku"] == "SKU-PR"
    assert (
        data["proposed_max"] == "120.00"
        and data["proposed_min"] == "90.00"
        and data["requested_by"] == users["ba"].login_id
    )
    event = AuditEvent.objects.get(action="price_request_submitted")
    assert event.location_id == locations["a"].pk and event.after_values["proposed_max"] == "120.00"
    assert Notification.objects.filter(type="price_request_submitted", recipient=users["sa"]).exists()
    assert Notification.objects.filter(type="price_request_submitted", recipient=users["wa"]).exists()


def test_one_pending_request_per_item_and_branch_and_other_branches_are_independent(
    users: dict[str, Any], locations: dict[str, Any], item: Item, make_user: Any
) -> None:
    ba = client_as(users["ba"])
    assert ask(ba, item).status_code == 201
    again = ask(ba, item, proposed_max="130.00")
    assert again.status_code == 409 and again.json()["code"] == "conflict"
    assert PriceChangeRequest.objects.count() == 1
    assert ask(client_as(make_user("branch_admin", "b")), item).status_code == 201  # another branch may ask


def test_a_withdrawn_or_decided_request_frees_the_slot(users: dict[str, Any], item: Item) -> None:
    ba = client_as(users["ba"])
    first = ask(ba, item).json()
    assert call(ba, "POST", f"{URL}{first['id']}/withdraw/").json()["status"] == "withdrawn"
    event = AuditEvent.objects.get(action="price_request_withdrawn")
    assert event.actor_id == users["ba"].pk and event.before_values["proposed_max"] == "120.00"
    second = ask(ba, item)
    assert second.status_code == 201
    assert (
        call(
            client_as(users["sa"]), "POST", f"{URL}{second.json()['id']}/reject/", {"reason": "No"}
        ).status_code
        == 200
    )
    assert ask(ba, item).status_code == 201


def test_only_the_pending_state_can_change(users: dict[str, Any], item: Item) -> None:
    ba, sa = client_as(users["ba"]), client_as(users["sa"])
    rid = ask(ba, item).json()["id"]
    assert call(sa, "POST", f"{URL}{rid}/approve/").status_code == 200
    for who, action, body in (
        (ba, "withdraw", None),
        (sa, "approve", None),
        (sa, "reject", {"reason": "late"}),
    ):
        response = call(who, "POST", f"{URL}{rid}/{action}/", body)
        assert response.status_code == 409 and "approved" in response.json()["message"]


def test_approval_creates_the_override_from_that_moment(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba, wa = client_as(users["ba"]), client_as(users["wa"])
    rid = ask(ba, item).json()["id"]
    done = call(wa, "POST", f"{URL}{rid}/approve/")
    assert (
        done.status_code == 200
        and done.json()["status"] == "approved"
        and done.json()["decided_by"] == users["wa"].login_id
    )
    override = BranchPrice.objects.get(item=item, location=locations["a"])
    assert (override.min_price, override.max_price) == (Decimal("90.00"), Decimal("120.00"))
    assert ItemPrice.objects.get().max_price == Decimal("100.00")  # the base range is untouched
    assert AuditEvent.objects.filter(action="price_request_approved").count() == 1
    assert AuditEvent.objects.filter(action="price_override_set", location=locations["a"]).count() == 1
    note = Notification.objects.get(type="price_request_approved", recipient=users["ba"])
    assert note.payload["max_price"] == "120.00" and "min" not in json.dumps(note.payload).lower()


def test_approval_without_a_minimum_keeps_the_current_one_and_refuses_when_it_no_longer_fits(
    users: dict[str, Any], item: Item
) -> None:
    ba, sa = client_as(users["ba"]), client_as(users["sa"])
    rid = ask(ba, item, proposed_min=None, proposed_max="95.00").json()["id"]
    assert call(sa, "POST", f"{URL}{rid}/approve/").status_code == 200
    assert BranchPrice.objects.get().min_price == Decimal("80.00")
    second = ask(ba, item, proposed_min=None, proposed_max="85.00").json()["id"]
    BranchPrice.objects.update(
        min_price=Decimal("88.00"), max_price=Decimal("120.00")
    )  # minimum moved meanwhile
    refused = call(sa, "POST", f"{URL}{second}/approve/")
    assert refused.status_code == 409 and PriceChangeRequest.objects.get(pk=second).status == "pending"


def test_a_rejection_needs_a_reason_and_tells_the_requester(users: dict[str, Any], item: Item) -> None:
    ba, sa = client_as(users["ba"]), client_as(users["sa"])
    rid = ask(ba, item).json()["id"]
    bad = call(sa, "POST", f"{URL}{rid}/reject/", {"reason": "  "})
    assert bad.status_code == 400 and bad.json()["errors"][0]["field"] == "reason"
    ok = call(sa, "POST", f"{URL}{rid}/reject/", {"reason": "Margin too thin"})
    assert ok.json()["status"] == "rejected" and ok.json()["decision_reason"] == "Margin too thin"
    assert not BranchPrice.objects.exists()
    assert (
        Notification.objects.get(type="price_request_rejected", recipient=users["ba"]).payload["reason"]
        == "Margin too thin"
    )
    assert AuditEvent.objects.get(action="price_request_rejected").after_values == {
        "reason": "Margin too thin"
    }


@pytest.mark.parametrize(
    "over, field",
    [
        ({"proposed_max": "0.00"}, "proposed_max"),
        ({"proposed_max": "80.005"}, "proposed_max"),
        ({"proposed_min": "130.00"}, "proposed_min"),
        ({"proposed_min": "0.00"}, "proposed_min"),
        ({"reason": " "}, "reason"),
        ({"item_id": 0}, "item_id"),
    ],
)
def test_bad_input_is_a_400_naming_the_field(
    over: dict[str, Any], field: str, users: dict[str, Any], item: Item
) -> None:
    response = ask(client_as(users["ba"]), item, **over)
    assert response.status_code == 400 and field in {e["field"] for e in response.json()["errors"]}
    assert not PriceChangeRequest.objects.exists()


def test_unknown_discontinued_and_unpriced_items(users: dict[str, Any], item: Item) -> None:
    ba = client_as(users["ba"])
    assert ask(ba, item, item_id=999999).status_code == 404
    bare = Item.objects.create(sku="SKU-NP", name="No price", category=item.category, status="active")
    assert ask(ba, bare).status_code == 400
    Item.objects.filter(pk=item.pk).update(status="discontinued")
    assert ask(ba, item).status_code == 400


def test_a_max_only_request_must_stay_above_the_current_minimum(users: dict[str, Any], item: Item) -> None:
    response = ask(client_as(users["ba"]), item, proposed_min=None, proposed_max="70.00")
    assert response.status_code == 400


def test_roles_and_scope(
    users: dict[str, Any], locations: dict[str, Any], item: Item, make_user: Any
) -> None:
    ba = client_as(users["ba"])
    rid = ask(ba, item).json()["id"]
    # only a Branch Admin submits
    for who in ("sa", "wa", "cw"):
        assert ask(client_as(users[who]), item).status_code == 403
    assert ask(at_branch(users, "fs", locations["a"]), item).status_code == 403
    # only SA and WA decide
    for caller in (ba, client_as(users["cw"]), at_branch(users, "fs", locations["a"])):
        assert call(caller, "POST", f"{URL}{rid}/approve/").status_code == 403
        assert call(caller, "POST", f"{URL}{rid}/reject/", {"reason": "x"}).status_code == 403
    # a Branch Admin of another branch cannot see, withdraw or touch it
    other = client_as(make_user("branch_admin", "b"))
    assert other.get(URL).json()["count"] == 0
    assert call(other, "POST", f"{URL}{rid}/withdraw/").status_code == 404
    assert PriceChangeRequest.objects.get(pk=rid).status == "pending"
    # reads
    assert ba.get(URL).json()["count"] == 1
    for who in ("sa", "wa"):
        assert client_as(users[who]).get(URL).json()["count"] == 1
    assert client_as(users["cw"]).get(URL).status_code == 403
    assert at_branch(users, "fs", locations["a"]).get(URL).status_code == 403


def test_list_filters(users: dict[str, Any], item: Item, make_user: Any) -> None:
    ask(client_as(users["ba"]), item)
    ask(client_as(make_user("branch_admin", "b")), item)
    sa = client_as(users["sa"])
    assert sa.get(URL).json()["count"] == 2
    assert sa.get(URL, {"status": "approved"}).json()["count"] == 0
    assert sa.get(URL, {"item_id": item.pk, "status": "pending"}).json()["count"] == 2
    assert sa.get(URL, {"status": "bogus"}).status_code == 400


def test_the_unique_pending_rule_holds_in_the_database_too(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    from django.db import IntegrityError, transaction

    PriceChangeRequest.objects.create(
        item=item, location=locations["a"], proposed_max=Decimal("1"), reason="x", requested_by=users["ba"]
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        PriceChangeRequest.objects.create(
            item=item,
            location=locations["a"],
            proposed_max=Decimal("2"),
            reason="y",
            requested_by=users["ba"],
        )


def test_a_retry_with_the_same_key_creates_one_request(users: dict[str, Any], item: Item) -> None:
    ba, key = client_as(users["ba"]), uuid.uuid4()
    body = {"item_id": item.pk, "proposed_max": "120.00", "proposed_min": "90.00", "reason": "r"}
    first = call(ba, "POST", URL, body, key=key)
    again = call(ba, "POST", URL, body, key=key)
    assert first.status_code == again.status_code == 201 and first.json() == again.json()
    assert PriceChangeRequest.objects.count() == 1


def test_concurrent_approvals_apply_once(users: dict[str, Any], item: Item) -> None:
    """The second decision sees the first one's result (row lock), never two overrides or two audit events."""
    ba, sa, wa = client_as(users["ba"]), client_as(users["sa"]), client_as(users["wa"])
    rid = ask(ba, item).json()["id"]
    assert call(sa, "POST", f"{URL}{rid}/approve/").status_code == 200
    assert call(wa, "POST", f"{URL}{rid}/approve/").status_code == 409
    assert (
        BranchPrice.objects.count() == 1
        and AuditEvent.objects.filter(action="price_request_approved").count() == 1
    )

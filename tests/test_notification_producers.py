# ruff: noqa: F811 (fixtures are imported by name and used as arguments)
"""B12.10: the first producers of the single notification system: rejections, shortfalls, price overrides.

Recipient rules: a rejection or shortfall goes to the sending warehouse's admins, a price override change to
the admins of that branch. Nothing carries cost, customer detail or a minimum price. A failed notification
never undoes the business action.
"""

from decimal import Decimal
from typing import Any
from unittest import mock

import pytest

from inventory import pricing
from inventory.models import Item, ItemPrice
from notifications.models import Notification
from tests.api import call, client_as
from tests.test_b5_stock_flow import TRF, items, lines_for, make_dispatch  # noqa: F401

pytestmark = pytest.mark.django_db
URL = "/api/v1/notifications/"


def receive(users: dict[str, Any], d: dict[str, Any], body: dict[str, Any]) -> Any:
    return call(client_as(users["ba"]), "POST", f"{TRF}{d['id']}/receive/", body)


def test_a_rejection_notifies_the_sending_warehouse_admin_only(
    users: dict[str, Any], locations: Any, items: dict[str, Item]
) -> None:
    d = make_dispatch(users, locations, items)
    assert receive(users, d, {"decision": "reject", "reason": "wrong goods"}).status_code == 200
    rows = Notification.objects.exclude(type="dispatch_incoming")  # the dispatch itself told the branch
    assert [(n.recipient_id, n.type) for n in rows] == [(users["wa"].pk, "dispatch_rejected")]
    assert rows[0].payload["reference"] == d["reference"] and rows[0].payload["reason"] == "wrong goods"
    assert (
        rows[0].payload["destination"] == "Branch A"
        and rows[0].payload["shortfall"] == 0
        and rows[0].payload["returned"] == 15
    )
    feed = call(client_as(users["wa"]), "GET", URL).json()
    assert [n["type"] for n in feed["results"]] == ["dispatch_rejected"]
    ba_feed = call(client_as(users["ba"]), "GET", URL).json()["results"]
    assert {n["type"] for n in ba_feed} == {
        "dispatch_incoming"
    }  # the receiver hears of the dispatch, not of the rejection
    for role in ("sa", "fs", "cw"):
        assert call(client_as(users[role]), "GET", URL).json()["results"] == []


def test_a_short_receipt_notifies_and_a_full_one_does_not(
    users: dict[str, Any], locations: Any, items: dict[str, Item]
) -> None:
    full = make_dispatch(users, locations, items)
    assert (
        receive(
            users, full, {"decision": "approve_all", "lines": lines_for(full, [10, 5], [10, 5])}
        ).status_code
        == 200
    )
    assert not Notification.objects.exclude(type="dispatch_incoming").exists()
    short = make_dispatch(users, locations, items)
    body = {"decision": "approve_partial", "note": "2 damaged", "lines": lines_for(short, [10, 5], [8, 5])}
    assert receive(users, short, body).status_code == 200
    got = Notification.objects.exclude(type="dispatch_incoming").get()
    assert got.type == "dispatch_shortfall" and got.recipient_id == users["wa"].pk
    assert got.payload["shortfall"] == 2 and got.payload["reference"] == short["reference"]


def test_another_warehouses_admin_is_not_told(
    users: dict[str, Any], locations: Any, items: dict[str, Item], make_user: Any
) -> None:
    from branches.models import Location, LocationKind

    d = make_dispatch(users, locations, items)
    other = Location.objects.create(kind=LocationKind.WAREHOUSE, code="WH2", name="Second Warehouse")
    locations["wh2"] = other
    outsider = make_user("warehouse_admin", "wh2")
    receive(users, d, {"decision": "reject", "reason": "no"})
    assert Notification.objects.filter(recipient=outsider).count() == 0


def test_a_failing_notification_never_undoes_the_receipt(
    users: dict[str, Any], locations: Any, items: dict[str, Item]
) -> None:
    d = make_dispatch(users, locations, items)
    with mock.patch("notifications.services.notify", side_effect=RuntimeError("boom")):
        response = receive(users, d, {"decision": "reject", "reason": "no"})
    assert response.status_code == 200 and response.json()["status"] == "rejected"
    assert not Notification.objects.exclude(type="dispatch_incoming").exists()


def test_override_changes_notify_the_branch_admin_with_the_maximum_only(
    users: dict[str, Any], locations: Any
) -> None:
    from inventory.models import Brand
    from tests import factories

    item = Item.objects.create(
        sku="SKU-N1",
        name="N1",
        category=factories.category("Laptop"),
        brand=Brand.objects.create(name="Dell"),
        status="active",
    )
    ItemPrice.objects.create(item=item, min_price=Decimal("80.00"), max_price=Decimal("100.00"))
    pricing.set_branch_overrides(
        None, users["sa"], item.pk, [locations["a"].pk], Decimal("85.00"), Decimal("120.00"), "Local"
    )
    got = Notification.objects.exclude(type="dispatch_incoming").get()
    assert (got.recipient_id, got.type) == (users["ba"].pk, "price_override_set")
    assert got.payload == {
        "item_id": item.pk,
        "sku": "SKU-N1",
        "branch_id": locations["a"].pk,
        "max_price": "120.00",
    }
    assert "85.00" not in str(got.payload)  # the minimum never leaves
    pricing.remove_branch_override(None, users["sa"], item.pk, locations["a"].pk)
    types = sorted(Notification.objects.values_list("type", flat=True))
    assert types == ["price_override_removed", "price_override_set"]
    assert Notification.objects.filter(recipient=users["fs"]).count() == 0  # no branch-bound role, no row

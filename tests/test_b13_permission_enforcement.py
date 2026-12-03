"""B13.2 and B13.18: the CR2 matrix and the signed central_warehouse column enforced on the server.

Every case goes through the real HTTP endpoint and the real login; the expected answers come from the signed
matrix (PERMISSION_TABLE.md section A, owner 2026-12-01), not from the code under test.
"""

from decimal import Decimal
from typing import Any

import pytest

from inventory.models import Brand, Item, ItemPrice
from roles.models import UserPermission
from roles.permissions import effective_actions, has_action
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

pytestmark = pytest.mark.django_db


@pytest.fixture
def item(db: None) -> Item:
    row = Item.objects.create(
        sku="SKU-ENF",
        name="Enforcement item",
        category=factories.category("Laptop"),
        brand=Brand.objects.create(name="HP"),
        status="active",
    )
    ItemPrice.objects.create(item=row, min_price=Decimal("90.00"), max_price=Decimal("100.00"))
    return row


# ---- central_warehouse (OQ-52): the warehouse side of WA over every warehouse, nothing else -----------


CW_FORBIDDEN: list[tuple[str, str, Any]] = [
    ("GET", "/api/v1/activity-log/", None),  # no audit log
    ("GET", "/api/v1/activity-log/export/", None),
    ("GET", "/api/v1/dashboard/", None),  # no dashboard
    ("POST", "/api/v1/items/", {"category_id": 1}),  # no item administration
    ("POST", "/api/v1/categories/", {"name": "X", "internal_key": "x"}),  # no category administration
    ("POST", "/api/v1/brands/", {"name": "Brand"}),
    ("POST", "/api/v1/item-imports/", None),  # no CSV import
    ("GET", "/api/v1/shortfalls/", None),  # no shortfall resolution
    ("POST", "/api/v1/shortfalls/1/resolve/", {"resolution": "confirm_loss", "quantity": 1, "note": "x"}),
    (
        "POST",
        "/api/v1/sales/",
        {"payment_method": "cash", "lines": [{"item_id": 1, "quantity": 1}]},
    ),  # no selling
    ("GET", "/api/v1/users/", None),  # no user management
    ("POST", "/api/v1/users/", {"full_name": "N N", "roles": ["front_staff"]}),
]


@pytest.mark.parametrize(("method", "url", "body"), CW_FORBIDDEN)
def test_central_warehouse_is_refused_where_the_signed_column_says_no(
    method: str, url: str, body: Any, users: dict[str, Any]
) -> None:
    response = call(client_as(users["cw"]), method, url, body)
    assert response.status_code == 403, (method, url, response.content)


def test_central_warehouse_holds_no_customer_or_price_or_cost_action(users: dict[str, Any]) -> None:
    held = set(effective_actions(users["cw"]))
    assert not held & {
        "customers.view",
        "customers.edit",
        "prices.manage",
        "prices.view_all_ranges",
        "items.view_cost",
        "items.manage",
        "items.import",
        "activity.view",
        "dashboard.view",
        "shortfalls.resolve",
        "sales.record",
        "users.manage",
        "users.view",
    }
    # the warehouse side of Warehouse Admin stays
    assert {"goods_receipts.manage", "dispatches.create", "warehouse.view", "warehouse.adjust"} <= held


def test_central_warehouse_still_reads_items_for_find_and_stock(users: dict[str, Any], item: Item) -> None:
    """Reading items (Find, stock lines) is not item administration; the signed column keeps `items.view`."""
    client = client_as(users["cw"])
    assert call(client, "GET", "/api/v1/items/").status_code == 200
    assert call(client, "GET", f"/api/v1/items/{item.pk}/").status_code == 200


# ---- the customer actions (B13.18, M25 and M26) -------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "view", "edit"),
    [("sa", True, True), ("wa", True, True), ("ba", True, False), ("fs", True, False), ("cw", False, False)],
)
def test_customer_actions_by_role(key: str, view: bool, edit: bool, users: dict[str, Any]) -> None:
    assert has_action(users[key], "customers.view") is view
    assert has_action(users[key], "customers.edit") is edit
    me = call(client_as(users[key]), "GET", "/api/v1/auth/me/").json()
    assert ("customers.view" in me["permissions"]) is view
    assert ("customers.edit" in me["permissions"]) is edit


# ---- B13.2: the CR2 rules on the existing endpoints ----------------------------------------------------


@pytest.mark.parametrize("key", ["ba", "fs", "cw"])
def test_only_sa_and_wa_set_a_price_range_even_with_a_stored_grant(
    key: str, users: dict[str, Any], item: Item, locations: dict[str, Any]
) -> None:
    UserPermission.objects.create(user=users[key], permission="manage_prices", granted_by=users["sa"])
    client = client_as(users[key])
    patch = call(client, "PATCH", f"/api/v1/items/{item.pk}/", {"min_price": "80.00", "max_price": "120.00"})
    assert patch.status_code == 403
    put = call(
        client,
        "PUT",
        f"/api/v1/items/{item.pk}/price-overrides/",
        {"branch_ids": [locations["a"].pk], "min_price": "80.00", "max_price": "120.00", "reason": "x"},
    )
    assert put.status_code == 403
    assert ItemPrice.objects.get(item=item).min_price == Decimal("90.00")


@pytest.mark.parametrize("key", ["sa", "wa"])
def test_super_admin_and_warehouse_admin_set_the_range_by_role(
    key: str, users: dict[str, Any], item: Item, locations: dict[str, Any]
) -> None:
    client = client_as(users[key])
    ok = call(client, "PATCH", f"/api/v1/items/{item.pk}/", {"min_price": "80.00", "max_price": "120.00"})
    assert ok.status_code == 200, ok.content
    ok = call(
        client,
        "PUT",
        f"/api/v1/items/{item.pk}/price-overrides/",
        {"branch_ids": [locations["a"].pk], "min_price": "85.00", "max_price": "110.00", "reason": "demand"},
    )
    assert ok.status_code == 200, ok.content


def test_front_staff_get_403_on_dispatches_receipts_and_warehouse_reads_even_with_a_receive_grant(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    UserPermission.objects.create(user=users["fs"], permission="receive_stock", granted_by=users["sa"])
    fs = client_as(users["fs"])
    call(fs, "PUT", "/api/v1/working-branch/", {"branch_id": locations["a"].pk})
    assert call(fs, "GET", "/api/v1/dispatches/").status_code == 403
    assert call(fs, "GET", "/api/v1/goods-receipts/").status_code == 403
    sent = {"destination_id": locations["a"].pk, "lines": [{"item_id": item.pk, "quantity": 1}]}
    assert call(fs, "POST", "/api/v1/dispatches/", sent).status_code == 403
    assert (
        call(fs, "POST", "/api/v1/dispatches/1/receive/", {"decision": "reject", "reason": "x"}).status_code
        == 403
    )
    assert (
        call(fs, "GET", "/api/v1/dispatches/waiting/").status_code == 200
    )  # the own branch's waiting list stays


def test_warehouse_admin_cannot_approve_a_receipt_and_the_sender_never_approves_own_dispatch(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    stock(locations["wh"], item, 5)
    sent = {"destination_id": locations["a"].pk, "lines": [{"item_id": item.pk, "quantity": 2}]}
    made = call(client_as(users["wa"]), "POST", "/api/v1/dispatches/", sent)
    assert made.status_code == 201, made.content
    dispatch_id = made.json()["id"]
    reject = {"decision": "reject", "reason": "no"}
    assert (
        call(client_as(users["wa"]), "POST", f"/api/v1/dispatches/{dispatch_id}/receive/", reject).status_code
        == 403
    )
    assert (
        call(client_as(users["cw"]), "POST", f"/api/v1/dispatches/{dispatch_id}/receive/", reject).status_code
        == 403
    )


def test_super_admin_may_approve_a_dispatch_it_sent_itself(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    """M23: the Super Admin may approve its own request (the audit event is flagged where a rule says so)."""
    stock(locations["wh"], item, 5)
    sa = client_as(users["sa"])
    sent = {"destination_id": locations["a"].pk, "lines": [{"item_id": item.pk, "quantity": 2}]}
    made = call(sa, "POST", "/api/v1/dispatches/", sent)
    assert made.status_code == 201, made.content
    line = made.json()["lines"][0]
    body = {
        "decision": "approve_all",
        "lines": [{"line_id": line["id"], "qty_received": 2, "qty_accepted": 2}],
    }
    done = call(sa, "POST", f"/api/v1/dispatches/{made.json()['id']}/receive/", body)
    assert done.status_code == 200, done.content
    assert done.json()["status"] == "completed"

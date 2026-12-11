"""B17.6 (CR15): `/locations/` beside `/branches/`, `location_*` fields beside `branch_*`, menu label.

Additive: every old name keeps working and carries the same value as the new one.
"""

from decimal import Decimal
from typing import Any

import pytest
from rest_framework.test import APIClient

from audit.models import AuditEvent
from branches.models import Location
from inventory.models import Item, ItemPrice
from roles.menu import menu_for
from tests import factories
from tests.api import call, client_as

pytestmark = pytest.mark.django_db
OLD, NEW = "/api/v1/branches/", "/api/v1/locations/"
ROLES = ("sa", "wa", "ba", "fs", "cw")


def test_locations_list_is_the_same_page_as_branches_for_every_role(
    users: dict[str, Any], locations: Any
) -> None:
    for key in ROLES:
        client = client_as(users[key])
        old, new = call(client, "GET", OLD), call(client, "GET", NEW)
        assert new.status_code == 200 and new.json() == old.json(), key
    assert APIClient().get(NEW).status_code == 401


def test_every_location_row_has_location_type_beside_branch_type_and_kind(
    users: dict[str, Any], locations: Any
) -> None:
    rows = call(client_as(users["sa"]), "GET", NEW).json()["results"]
    assert {r["code"]: r["location_type"] for r in rows} == {"WH": "warehouse", "A": "branch", "B": "branch"}
    assert all(r["location_type"] == r["branch_type"] == r["kind"] for r in rows)


def test_location_type_filter_and_old_filters_agree(users: dict[str, Any], locations: Any) -> None:
    sa = client_as(users["sa"])
    for url in (OLD, NEW):
        assert [
            r["code"] for r in call(sa, "GET", url, {"location_type": "warehouse"}).json()["results"]
        ] == ["WH"]
        assert call(sa, "GET", url, {"branch_type": "warehouse"}).json()["count"] == 1
    bad = call(sa, "GET", NEW, {"location_type": "moon"})
    assert bad.status_code == 400 and bad.json()["errors"][0]["field"] == "location_type"


def test_create_edit_deactivate_activate_work_on_locations(users: dict[str, Any], locations: Any) -> None:
    sa = client_as(users["sa"])
    made = call(sa, "POST", NEW, {"code": "N1", "name": "New Hub", "location_type": "warehouse"})
    assert made.status_code == 201 and made.json()["location_type"] == "warehouse"
    pk = made.json()["id"]
    assert call(sa, "GET", f"{NEW}{pk}/").json()["name"] == "New Hub"
    assert call(sa, "GET", f"{OLD}{pk}/").json()["name"] == "New Hub"  # same row under both names
    edited = call(sa, "PATCH", f"{NEW}{pk}/", {"name": "New Hub 2", "location_type": "warehouse"})
    assert edited.status_code == 200 and edited.json()["name"] == "New Hub 2"
    assert call(sa, "POST", f"{NEW}{pk}/deactivate/").json()["is_active"] is False
    assert call(sa, "POST", f"{NEW}{pk}/activate/").json()["is_active"] is True
    # the old body name still works on both paths
    old_body = call(sa, "POST", NEW, {"code": "N2", "name": "Old Body", "branch_type": "branch"})
    assert old_body.status_code == 201 and old_body.json()["location_type"] == "branch"


def test_create_without_a_type_names_the_field_the_caller_used_or_branch_type(
    users: dict[str, Any], locations: Any
) -> None:
    refused = call(client_as(users["sa"]), "POST", NEW, {"code": "N3", "name": "No Type"})
    assert refused.status_code == 400
    assert refused.json()["errors"][0]["field"] in {"branch_type", "location_type"}
    wrong = call(client_as(users["sa"]), "POST", NEW, {"code": "N3", "name": "x", "location_type": "moon"})
    assert wrong.status_code == 400


def test_only_super_admin_writes_on_locations_and_wrong_input_is_standard(
    users: dict[str, Any], locations: Any
) -> None:
    body = {"code": "N4", "name": "Nope", "location_type": "branch"}
    for key in ("wa", "ba", "fs", "cw"):
        client = client_as(users[key])
        assert call(client, "POST", NEW, body).status_code == 403, key
        assert call(client, "PATCH", f"{NEW}{locations['a'].pk}/", {"name": "Z"}).status_code == 403, key
        assert call(client, "POST", f"{NEW}{locations['a'].pk}/deactivate/").status_code == 403, key
    assert not Location.objects.filter(code="N4").exists()
    sa = client_as(users["sa"])
    assert call(sa, "POST", NEW, body, key=False).status_code == 400  # Idempotency-Key still required
    assert call(sa, "GET", f"{NEW}99999/").status_code == 404


def test_inactive_locations_stay_hidden_from_everyone_but_the_super_admin(
    users: dict[str, Any], locations: Any
) -> None:
    closed = Location.objects.create(kind="branch", code="Z", name="Closed", is_active=False)
    assert call(client_as(users["ba"]), "GET", f"{NEW}{closed.pk}/").status_code == 404
    assert call(client_as(users["sa"]), "GET", f"{NEW}{closed.pk}/").status_code == 200


def test_audit_event_carries_location_fields_beside_branch_fields(
    users: dict[str, Any], locations: Any
) -> None:
    AuditEvent.objects.create(
        action="x_done",
        target_type="item",
        target_ref="S1",
        location=locations["a"],
        actor=users["sa"],
        actor_login_id=users["sa"].login_id,
        actor_role="super_admin",
    )
    sa = client_as(users["sa"])
    row = call(sa, "GET", "/api/v1/activity-log/", {"action": "x_done"}).json()["results"][0]
    assert row["branch_id"] == row["location_id"] == locations["a"].pk
    assert row["branch_name"] == row["location_name"] == "Branch A"
    by_new = call(sa, "GET", "/api/v1/activity-log/", {"location_id": locations["a"].pk}).json()
    assert [r["action"] for r in by_new["results"]] == ["x_done"]
    assert call(sa, "GET", "/api/v1/activity-log/", {"location_id": locations["b"].pk}).json()["count"] == 0
    assert call(sa, "GET", "/api/v1/activity-log/", {"location_id": "x"}).status_code == 400


def test_branch_availability_rows_carry_location_fields_and_warehouses_are_marked(
    users: dict[str, Any], locations: Any
) -> None:
    item = Item.objects.create(
        sku="SKU-L", name="Loc item", category=factories.category("Laptop"), status="active"
    )
    ItemPrice.objects.create(item=item, min_price=Decimal("10.00"), max_price=Decimal("10.00"))
    rows = call(client_as(users["sa"]), "GET", f"/api/v1/items/{item.pk}/branch-availability/").json()
    assert rows, "expected the other locations"
    for r in rows:
        assert r["branch_id"] == r["location_id"] and r["branch_name"] == r["location_name"]
    kinds = {r["location_name"]: r["kind"] for r in rows}
    assert kinds["Central Warehouse"] == "warehouse" and kinds["Branch A"] == "branch"


def test_super_admin_menu_says_branches_and_warehouses_everywhere_else_unchanged() -> None:
    labels = {m["key"]: m["label"] for m in menu_for("super_admin")}
    assert labels["branches"] == "Branches and warehouses"
    for role in ("front_staff", "branch_admin", "warehouse_admin", "central_warehouse"):
        assert all("arehouses" not in m["label"] or m["key"] != "branches" for m in menu_for(role))
    assert next(m for m in menu_for("super_admin") if m["key"] == "branches")["path"] == "/branches"

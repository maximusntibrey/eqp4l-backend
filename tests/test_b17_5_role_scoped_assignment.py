"""B17.5 (CR14): a role offers only its own permissions and location kind; the server enforces it."""

from typing import Any

import pytest

from accounts.models import User
from audit.models import AuditEvent
from roles import constants as c
from roles.models import UserPermission
from roles.permissions import active_grants
from roles.services import role_codes
from tests.api import call, client_as

URL = "/api/v1/users/"
RULES = f"{URL}assignment-rules/"
ROLES = [
    "super_admin",
    "warehouse_admin",
    "branch_admin",
    "front_staff",
    "central_warehouse",
    "website_admin",
]


def put(client: Any, user: Any, codes: list[str]) -> Any:
    return call(client, "PUT", f"{URL}{user.pk}/permissions/", {"permissions": codes})


# ---- rules endpoint ------------------------------------------------------------------------------------


def test_the_rules_list_every_role_with_its_permissions_and_location_kind(users: dict[str, Any]) -> None:
    resp = call(client_as(users["sa"]), "GET", RULES)
    assert resp.status_code == 200, resp.content
    rules = {r["role"]: r for r in resp.json()}
    assert set(rules) == set(ROLES)
    assert (
        rules["branch_admin"]["location_kind"] == "branch"
        and rules["branch_admin"]["location_required"] is True
    )
    assert rules["warehouse_admin"]["location_kind"] == "warehouse"
    assert (
        rules["front_staff"]["location_kind"] == "none" and rules["front_staff"]["location_required"] is False
    )
    assert rules["front_staff"]["permissions"] == ["receive_stock", "discount"]
    assert "manage_prices" not in rules["branch_admin"]["permissions"]
    assert "manage_prices" in rules["warehouse_admin"]["permissions"]
    assert rules["central_warehouse"]["permissions"] == []


@pytest.mark.parametrize("role", ["wa", "ba", "fs", "cw"])
def test_only_super_admin_reads_the_rules(users: dict[str, Any], role: str) -> None:
    assert call(client_as(users[role]), "GET", RULES).status_code == 403


def test_the_rules_need_a_login(api: Any) -> None:
    assert api.get(RULES).status_code in (401, 403)


# ---- permissions follow the role -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "role, code, ok",
    [
        ("wa", "manage_prices", True),
        ("wa", "discount", True),
        ("wa", "receive_stock", False),
        ("ba", "manage_prices", False),
        ("ba", "receive_stock", False),
        ("ba", "discount", True),
        ("fs", "manage_prices", False),
        ("fs", "receive_stock", True),
        ("fs", "discount", True),
        ("cw", "discount", False),
        ("cw", "manage_prices", False),
        ("sa", "receive_stock", False),
        ("sa", "manage_prices", True),
    ],
)
def test_the_server_refuses_a_permission_the_role_does_not_offer(
    users: dict[str, Any], role: str, code: str, ok: bool
) -> None:
    sa = client_as(users["sa"])
    resp = put(sa, users[role], [code])
    if ok:
        assert resp.status_code == 200 and resp.json()["permissions"] == [code]
        assert (
            AuditEvent.objects.filter(action="permission_granted", target_ref=users[role].login_id).count()
            == 1
        )
    else:
        assert resp.status_code == 400 and resp.json()["code"] == "validation_error"
        assert [e["field"] for e in resp.json()["errors"]] == ["permissions"]
        assert active_grants(users[role]) == []
        assert not AuditEvent.objects.filter(action="permission_granted").exists()


def test_a_refused_set_changes_nothing_even_when_part_of_it_is_fine(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    assert put(sa, users["ba"], ["discount"]).status_code == 200
    assert put(sa, users["ba"], ["discount", "manage_prices"]).status_code == 400
    assert active_grants(users["ba"]) == ["discount"]


def test_a_user_with_two_roles_may_hold_what_either_role_offers(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    both = users["fs"]
    resp = call(sa, "PATCH", f"{URL}{both.pk}/", {"roles": ["super_admin", "front_staff"]})
    assert resp.status_code == 200, resp.content
    assert put(sa, both, ["manage_prices", "receive_stock"]).status_code == 200


def test_changing_the_role_revokes_grants_the_new_role_does_not_offer(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    fs = users["fs"]
    assert put(sa, fs, ["receive_stock", "discount"]).status_code == 200
    resp = call(
        sa, "PATCH", f"{URL}{fs.pk}/", {"roles": ["branch_admin"], "permanent_location_id": locations["a"].pk}
    )
    assert resp.status_code == 200, resp.content
    assert resp.json()["permissions"] == ["discount"] and active_grants(fs) == ["discount"]
    revoked = AuditEvent.objects.get(action="permission_revoked", target_ref=fs.login_id)
    assert revoked.before_values == {"permission": "receive_stock"}
    assert (
        UserPermission.objects.filter(user=fs, permission="receive_stock", revoked_at__isnull=False).count()
        == 1
    )


# ---- location kind follows the role ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "role, where, ok",
    [
        ("branch_admin", "a", True),
        ("branch_admin", "wh", False),
        ("branch_admin", None, False),
        ("warehouse_admin", "wh", True),
        ("warehouse_admin", "a", False),
        ("warehouse_admin", None, False),
        ("front_staff", "a", False),
        ("front_staff", "wh", False),
        ("front_staff", None, True),
        ("super_admin", "a", False),
        ("super_admin", "wh", False),
        ("super_admin", None, True),
        ("central_warehouse", "a", False),
        ("central_warehouse", None, True),
    ],
)
def test_create_checks_the_location_kind_of_the_role(
    users: dict[str, Any], locations: dict[str, Any], role: str, where: str | None, ok: bool
) -> None:
    body: dict[str, Any] = {"full_name": "Scoped Person", "roles": [role]}
    if where:
        body["permanent_location_id"] = locations[where].pk
    before = User.objects.count()
    resp = call(client_as(users["sa"]), "POST", URL, body)
    if ok:
        assert resp.status_code == 201, resp.content
    else:
        assert resp.status_code == 400 and resp.json()["code"] == "validation_error"
        assert resp.json()["errors"][0]["field"] in ("permanent_location_id", "roles")
        assert User.objects.count() == before


def test_an_inactive_location_is_refused(users: dict[str, Any], locations: dict[str, Any]) -> None:
    locations["b"].is_active = False
    locations["b"].save()
    resp = call(
        client_as(users["sa"]),
        "POST",
        URL,
        {"full_name": "X", "roles": ["branch_admin"], "permanent_location_id": locations["b"].pk},
    )
    assert resp.status_code == 400


def test_edit_cannot_leave_a_role_with_the_wrong_kind_of_location(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    ba = users["ba"]
    # branch admin -> warehouse admin while still pinned to a branch
    assert call(sa, "PATCH", f"{URL}{ba.pk}/", {"roles": ["warehouse_admin"]}).status_code == 400
    # moving a branch admin to the warehouse without changing the role
    assert (
        call(sa, "PATCH", f"{URL}{ba.pk}/", {"permanent_location_id": locations["wh"].pk}).status_code == 400
    )
    ok = call(
        sa,
        "PATCH",
        f"{URL}{ba.pk}/",
        {"roles": ["warehouse_admin"], "permanent_location_id": locations["wh"].pk},
    )
    assert ok.status_code == 200
    ba.refresh_from_db()
    assert role_codes(ba) == ["warehouse_admin"] and ba.permanent_location_id == locations["wh"].pk


def test_the_rule_tables_cover_every_role() -> None:
    assert set(c.ROLE_PERMISSIONS) == set(c.ROLE_LOCATION_KIND) == set(c.ROLE_NAMES)
    assert c.allowed_permissions([]) == []
    assert c.allowed_permissions(["front_staff", "super_admin"]) == [
        "receive_stock",
        "manage_prices",
        "discount",
    ]


@pytest.mark.parametrize("role", ["wa", "ba", "fs", "cw"])
def test_other_roles_cannot_set_permissions(users: dict[str, Any], role: str) -> None:
    assert put(client_as(users[role]), users["fs"], ["discount"]).status_code == 403

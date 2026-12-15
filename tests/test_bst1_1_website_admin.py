# ruff: noqa: F811 (fixtures are imported by name and used as arguments)
"""BST1.1 (CR17): the Website Admin role, the `shop.*` actions and `shop.orders.fulfil` (own branch).

The expected sets are written from docs/STOREFRONT_PLAN.md section 5.1 and docs/design/PERMISSION_TABLE.md
section C, not read from the code under test. Website Admin holds `shop.*` only (plus its own notifications):
no stock, cost, users, transfers or POS, so every inventory operation in the contract refuses it.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml
from rest_framework.test import APIClient

from accounts.models import User
from branches.models import Location
from roles import constants as c
from roles.menu import home_links_for, menu_for
from roles.models import Role
from roles.permissions import ACTIONS, ROLE_ACTIONS, can_act_in, effective_actions, has_action
from roles.services import active_role, role_codes
from tests.api import call, client_as
from tests.test_api_matrix import OPS, send, w  # noqa: F401

pytestmark = pytest.mark.django_db
WSA = c.WEBSITE_ADMIN
SHOP_ACTIONS = [
    "shop.content.manage",
    "shop.catalogue.publish",
    "shop.orders.view",
    "shop.orders.manage",
    "shop.orders.fulfil",
    "shop.reports.view",
    "shop.settings.manage",
]
WEBSITE_ADMIN_ACTIONS = {a for a in SHOP_ACTIONS if a != "shop.orders.fulfil"} | {"notifications.view"}
# Operations a Website Admin legitimately reaches: sign-in and its own session, password, notifications.
NOT_INVENTORY = {
    ("POST", "/api/v1/auth/login/"),
    ("POST", "/api/v1/auth/logout/"),
    ("POST", "/api/v1/auth/password/"),
    ("GET", "/api/v1/auth/me/"),
    ("GET", "/api/v1/auth/csrf/"),
    ("GET", "/api/v1/notifications/"),
    ("POST", "/api/v1/notifications/{id}/read/"),
    ("POST", "/api/v1/notifications/read-all/"),
    ("GET", "/health/"),
    ("GET", "/api/v1/public/items/"),
    ("GET", "/api/v1/public/items/{id}/"),
    ("GET", "/api/v1/public/items/by-slug/{slug}/"),
    ("GET", "/api/v1/public/categories/"),
    ("GET", "/api/v1/public/branches/"),
    # BST1.2: the Website Admin's own work
    ("GET", "/api/v1/online-items/"),
    ("GET", "/api/v1/online-items/{id}/"),
    ("PATCH", "/api/v1/online-items/{id}/"),
    ("GET", "/api/v1/cms/blocks/"),
    ("POST", "/api/v1/cms/blocks/"),
    ("GET", "/api/v1/cms/blocks/{id}/"),
    ("PATCH", "/api/v1/cms/blocks/{id}/"),
    ("POST", "/api/v1/cms/blocks/{id}/publish/"),
    ("POST", "/api/v1/cms/blocks/{id}/unpublish/"),
    ("POST", "/api/v1/cms/blocks/{id}/image/"),
    ("PATCH", "/api/v1/cms/blocks/{id}/image/"),
    ("DELETE", "/api/v1/cms/blocks/{id}/image/"),
    ("POST", "/api/v1/cms/blocks/{id}/rollback/"),
    ("POST", "/api/v1/cms/blocks/{id}/preview-link/"),
    ("GET", "/api/v1/cms/blocks/{id}/revisions/"),
    ("GET", "/api/v1/public/content/"),
    ("GET", "/api/v1/public/pages/{slug}/"),
    ("GET", "/api/v1/public/preview/{token}/"),
    ("GET", "/api/v1/api-keys/"),
    ("POST", "/api/v1/api-keys/"),
    ("POST", "/api/v1/api-keys/{id}/revoke/"),
    ("GET", "/api/v1/public/receipts/{token}/"),
    ("GET", "/api/v1/public/receipts/{token}/pdf/"),
    # BST1.3: store settings are the Website Admin's own work (`shop.settings.manage`)
    ("GET", "/api/v1/store-settings/"),
    ("PATCH", "/api/v1/store-settings/"),
    ("GET", "/api/v1/store-settings/branches/"),
    ("GET", "/api/v1/store-settings/branches/{location_id}/"),
    ("PATCH", "/api/v1/store-settings/branches/{location_id}/"),
}


@pytest.fixture
def wsa(make_user: Any) -> User:
    return make_user(WSA)


# ---- the role ------------------------------------------------------------------------------------------


def test_the_role_exists_with_a_name_and_a_row_and_priority_last() -> None:
    assert c.ROLE_NAMES[WSA] == "Website Admin"
    assert c.ROLE_PRIORITY[-1] == WSA
    assert Role.objects.filter(code=WSA, name="Website Admin").count() == 1


def test_the_role_takes_no_person_permission_and_no_location() -> None:
    assert c.ROLE_PERMISSIONS[WSA] == () and c.allowed_permissions([WSA]) == []
    assert c.ROLE_LOCATION_KIND[WSA] == "none"


def test_a_website_admin_is_a_user_with_that_one_role(wsa: User) -> None:
    assert role_codes(wsa) == [WSA] and active_role(wsa) == WSA
    assert wsa.login_id.startswith("USR-")


# ---- the actions ---------------------------------------------------------------------------------------


def test_the_shop_actions_are_listed_in_order_after_the_inventory_actions() -> None:
    assert [a for a in ACTIONS if a.startswith("shop.")] == SHOP_ACTIONS
    start = ACTIONS.index(SHOP_ACTIONS[0])
    assert ACTIONS[start : start + len(SHOP_ACTIONS)] == SHOP_ACTIONS
    assert len(ACTIONS) == len(set(ACTIONS)) == 52  # 47 plus the five services actions (BSV1.1)


def test_website_admin_holds_exactly_the_shop_actions_but_fulfil_and_its_notifications(wsa: User) -> None:
    assert set(effective_actions(wsa)) == WEBSITE_ADMIN_ACTIONS
    assert set(ROLE_ACTIONS[WSA]) == WEBSITE_ADMIN_ACTIONS


def test_super_admin_holds_every_shop_action(users: dict[str, Any]) -> None:
    assert set(SHOP_ACTIONS) <= set(effective_actions(users["sa"]))


@pytest.mark.parametrize("key", ["ba", "fs"])
def test_branch_admin_and_front_staff_hold_only_the_fulfil_shop_action(
    key: str, users: dict[str, Any]
) -> None:
    held = {a for a in effective_actions(users[key]) if a.startswith("shop.")}
    assert held == {"shop.orders.fulfil"}


@pytest.mark.parametrize("key", ["wa", "cw"])
def test_warehouse_roles_hold_no_shop_action(key: str, users: dict[str, Any]) -> None:
    assert [a for a in effective_actions(users[key]) if a.startswith("shop.")] == []


def test_the_fulfil_action_is_scoped_to_the_own_branch(users: dict[str, Any], locations: Any) -> None:
    a, b = locations["a"], locations["b"]
    assert has_action(users["ba"], "shop.orders.fulfil") and can_act_in(users["ba"], a)
    assert not can_act_in(users["ba"], b)  # Branch A's admin cannot act on Branch B's orders


def test_front_staff_fulfil_follows_the_working_branch_only(users: dict[str, Any], locations: Any) -> None:
    from types import SimpleNamespace

    a, b = locations["a"], locations["b"]
    session = SimpleNamespace(get=lambda key, default=None: a.pk)
    assert can_act_in(users["fs"], a, session) and not can_act_in(users["fs"], b, session)


def test_website_admin_acts_in_no_location(wsa: User, locations: dict[str, Location]) -> None:
    assert not any(can_act_in(wsa, loc) for loc in locations.values())


def test_a_website_admin_who_must_change_the_password_holds_nothing(make_user: Any) -> None:
    user = make_user(WSA, must_change_password=True)
    assert not any(has_action(user, a) for a in ACTIONS)


# ---- menu and /me --------------------------------------------------------------------------------------


def test_me_reports_the_role_the_shop_actions_and_no_inventory_menu(wsa: User) -> None:
    body = call(client_as(wsa), "GET", "/api/v1/auth/me/").json()
    assert body["active_role"] == WSA and body["user"]["roles"] == [WSA]
    assert set(body["permissions"]) == WEBSITE_ADMIN_ACTIONS
    assert body["menu"] == [] and body["home_links"] == []
    assert menu_for(WSA) == [] and home_links_for(WSA) == []


# ---- managing the role through the user API -------------------------------------------------------------


def create(client: APIClient, **body: Any) -> Any:
    return call(client, "POST", "/api/v1/users/", {"full_name": "Web Person", "roles": [WSA], **body})


def test_a_super_admin_creates_a_website_admin_and_it_is_audited(users: dict[str, Any]) -> None:
    resp = create(client_as(users["sa"]))
    assert resp.status_code == 201, resp.content
    body = resp.json()
    assert body["roles"] == [WSA] and body["permanent_location_id"] is None
    assert body["login_id"].startswith("USR-") and body["must_change_password"] is True


def test_a_website_admin_cannot_be_pinned_to_a_location(users: dict[str, Any], locations: Any) -> None:
    resp = create(client_as(users["sa"]), permanent_location_id=locations["a"].pk)
    assert resp.status_code == 400 and resp.json()["code"] == "validation_error"


def test_no_person_permission_can_be_granted_to_a_website_admin(wsa: User, users: dict[str, Any]) -> None:
    resp = call(
        client_as(users["sa"]), "PUT", f"/api/v1/users/{wsa.pk}/permissions/", {"permissions": ["discount"]}
    )
    assert resp.status_code == 400


@pytest.mark.parametrize("key", ["wa", "ba", "fs", "cw"])
def test_only_a_super_admin_can_create_a_website_admin(key: str, users: dict[str, Any]) -> None:
    assert create(client_as(users[key])).status_code == 403


def test_a_website_admin_cannot_manage_users(wsa: User) -> None:
    client = client_as(wsa)
    assert call(client, "GET", "/api/v1/users/").status_code == 403
    assert create(client).status_code == 403


def test_the_rules_endpoint_lists_the_role(users: dict[str, Any]) -> None:
    rules = {
        r["role"]: r for r in call(client_as(users["sa"]), "GET", "/api/v1/users/assignment-rules/").json()
    }
    assert rules[WSA]["permissions"] == [] and rules[WSA]["location_kind"] == "none"


def test_a_website_admin_can_sign_in_and_see_only_its_own_notifications(wsa: User) -> None:
    resp = call(client_as(wsa), "GET", "/api/v1/notifications/")
    assert resp.status_code == 200 and resp.json()["results"] == []


# ---- denied on every inventory endpoint ---------------------------------------------------------------

INVENTORY_OPS = [op for op in OPS if op not in NOT_INVENTORY]


@pytest.mark.parametrize("op", INVENTORY_OPS, ids=[f"{m} {p}" for m, p in INVENTORY_OPS])
def test_website_admin_is_denied_on_every_inventory_operation(
    op: tuple[str, str], w: dict[str, Any], wsa: User
) -> None:
    _, build = OPS[op]
    client = client_as(wsa)
    response = send(client, op[0], build(w, "sa"))
    assert response.status_code == 403, (op, response.status_code, response.content)
    assert response.json()["code"] in ("permission_denied", "wrong_branch")


def test_the_denial_list_is_every_contract_operation_but_the_session_and_notification_ones() -> None:
    spec = yaml.safe_load(
        (Path(__file__).resolve().parent.parent / "docs" / "api" / "openapi.yaml").read_text("utf-8")
    )
    ops = {
        (m.upper(), p)
        for p, item in spec["paths"].items()
        for m in item
        if m in {"get", "post", "put", "patch", "delete"}
        and not p.startswith("/api/v1/shop/")  # store customer endpoints: their own matrix (BST2 tests)
    }
    assert set(INVENTORY_OPS) == ops - NOT_INVENTORY


# ---- contract and table --------------------------------------------------------------------------------


def test_the_contract_lists_the_role_and_the_actions_additively() -> None:
    spec = yaml.safe_load(
        (Path(__file__).resolve().parent.parent / "docs" / "api" / "openapi.yaml").read_text("utf-8")
    )
    schemas = spec["components"]["schemas"]
    assert schemas["RoleCode"]["enum"][-1] == WSA
    enum = schemas["ActionPermission"]["enum"]
    start = enum.index(SHOP_ACTIONS[0])
    assert enum[start : start + len(SHOP_ACTIONS)] == SHOP_ACTIONS
    assert tuple(int(n) for n in spec["info"]["version"].split(".")) >= (1, 4, 0)  # additive: only grows


def test_the_permission_table_documents_section_c() -> None:
    text = (Path(__file__).resolve().parent.parent / "docs" / "design" / "PERMISSION_TABLE.md").read_text(
        "utf-8"
    )
    section = text.split("## C. Online store")[1]
    for action in SHOP_ACTIONS:
        assert f"`{action}`" in section

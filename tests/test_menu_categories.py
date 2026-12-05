"""B12.7 (CR1, CR9): Categories is offered to Super Admin and Warehouse Admin only, from the server."""

from typing import Any

import pytest

from roles.menu import home_links_for, menu_for
from tests.api import call, client_as

CATEGORIES = {"key": "categories", "label": "Categories", "path": "/categories"}


@pytest.mark.parametrize(
    ("role", "shown"), [("sa", True), ("wa", True), ("ba", False), ("fs", False), ("cw", False)]
)
def test_me_lists_categories_for_sa_and_wa_only(users: dict[str, Any], role: str, shown: bool) -> None:
    me = client_as(users[role]).get("/api/v1/auth/me/").json()
    assert (CATEGORIES in me["home_links"]) is shown
    assert CATEGORIES not in me["menu"] and len(me["menu"]) <= 5  # it never takes a nav slot
    assert ("items.manage" in me["permissions"]) is shown  # the tile follows the action behind it


@pytest.mark.parametrize("role", ["front_staff", "branch_admin", "central_warehouse", None, "unknown"])
def test_other_roles_and_no_role_get_no_categories_link(role: str | None) -> None:
    assert CATEGORIES not in home_links_for(role) and CATEGORIES not in menu_for(role)


@pytest.mark.parametrize("role", ["super_admin", "warehouse_admin"])
def test_the_link_is_present_for_the_two_admin_roles(role: str) -> None:
    assert home_links_for(role).count(CATEGORIES) == 1


@pytest.mark.parametrize("role", ["ba", "fs"])
def test_hiding_the_link_is_not_the_protection_the_server_refuses_writes(
    users: dict[str, Any], role: str
) -> None:
    client = client_as(users[role])
    assert call(client, "POST", "/api/v1/categories/", {"internal_key": "x", "name": "X"}).status_code == 403
    assert client.get("/api/v1/categories/").status_code == 200  # reading the schema is for every role

"""X13.1: the real /auth/me/ menu and home_links per role, pinned.

The table in docs/design/PERMISSION_TABLE.md section 4.12 is written from this test. A change to a menu or a
home link must change both. Gaps against the CR9 navigation (Customers and Warehouse entries) are listed there
and in tasks.md; they are not built here.
"""

from typing import Any

import pytest

from tests.api import call, client_as

pytestmark = pytest.mark.django_db
# role -> (menu keys, home link keys), exactly as the server answers today
EXPECTED: dict[str, tuple[list[str], list[str]]] = {
    "sa": (
        ["home", "items", "warehouse", "branches", "users"],
        ["activity", "shortfalls", "sell", "find", "receive", "sales", "categories"],
    ),
    "wa": (["home", "items", "receive_stock", "dispatch", "find"], ["activity", "shortfalls", "categories"]),
    "ba": (["home", "sell", "find", "stock", "receive"], ["activity", "shortfalls", "sales"]),
    "fs": (["sell", "find", "stock", "receive", "sales"], []),
    "cw": (["stock", "receive_stock", "dispatch", "find"], []),
}
# the action a menu or home entry needs (the server also checks every request); a role never sees an entry
# whose action it does not hold
ENTRY_ACTION = {
    "home": None,
    "items": "items.view",
    "warehouse": "warehouse.view",
    "branches": "branches.view",
    "users": "users.view",
    "receive_stock": "goods_receipts.manage",
    "dispatch": "dispatches.create",
    "find": "find.use",
    "sell": "sales.record",
    "stock": "stock.view",
    "receive": "dispatches.receive",  # Front Staff hold only `dispatches.waiting` (M11): see the gap list
    "sales": "sales.record",
    "activity": "activity.view",
    "shortfalls": "shortfalls.resolve",
    "categories": "items.manage",
}


@pytest.mark.parametrize("key", list(EXPECTED))
def test_the_real_menu_and_home_links_per_role(key: str, users: dict[str, Any]) -> None:
    me = call(client_as(users[key]), "GET", "/api/v1/auth/me/").json()
    menu, links = EXPECTED[key]
    assert [m["key"] for m in me["menu"]] == menu
    assert [m["key"] for m in me["home_links"]] == links
    assert len(me["menu"]) <= 5  # FE s3: at most 5 navigation slots
    for entry in me["menu"] + me["home_links"]:
        needed = ENTRY_ACTION[entry["key"]]
        if key == "fs" and entry["key"] == "receive":
            needed = "dispatches.waiting"  # GAP: FS sees the Receive screen but may not approve (M11)
        assert needed is None or needed in me["permissions"], (key, entry["key"], needed)
        assert entry["path"].startswith("/") and entry["label"]


def test_no_role_is_offered_an_entry_for_customers_or_the_warehouse_page_yet(users: dict[str, Any]) -> None:
    """The gap list of X13.1: CR9 wants these tabs (B14.18 customers, B13.14 warehouse summary).

    The menus do not
    have them until the screens exist. Delete this test when the entries are added."""
    for key in EXPECTED:
        me = call(client_as(users[key]), "GET", "/api/v1/auth/me/").json()
        keys = {m["key"] for m in me["menu"] + me["home_links"]}
        assert "customers" not in keys
    assert "warehouse" not in {
        m["key"] for m in call(client_as(users["wa"]), "GET", "/api/v1/auth/me/").json()["menu"]
    }

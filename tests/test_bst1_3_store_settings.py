"""BST1.3 (CR17): store settings, global and per branch. Role-gated (`shop.settings.manage`: Super Admin and
Website Admin), every change audited with the old and new values, nothing written by a read."""

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from django.db import connection
from rest_framework.test import APIClient

from audit.models import AuditEvent
from shop.models import BranchStoreSettings, StoreSettings
from tests.api import call, client_as

pytestmark = pytest.mark.django_db
GLOBAL = "/api/v1/store-settings/"
BRANCHES = "/api/v1/store-settings/branches/"
WEEK = [{"day": d, "opens": "09:00", "closes": "18:00"} for d in range(0, 6)]


@pytest.fixture
def wsa(make_user: Any) -> Any:
    return make_user("website_admin")


def branch_url(location: Any) -> str:
    return f"{BRANCHES}{location.pk}/"


# ---- permissions ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["sa", "wsa"])
def test_super_admin_and_website_admin_read_and_change_settings(
    who: str, users: dict[str, Any], wsa: Any, locations: dict[str, Any]
) -> None:
    client = client_as(wsa if who == "wsa" else users[who])
    assert call(client, "get", GLOBAL).status_code == 200
    assert call(client, "patch", GLOBAL, {"cash_max_open_orders": 3}).status_code == 200
    assert call(client, "get", BRANCHES).status_code == 200
    r = call(client, "patch", branch_url(locations["a"]), {"pickup_enabled": False})
    assert r.status_code == 200, r.content


@pytest.mark.parametrize("who", ["wa", "ba", "fs", "cw"])
def test_every_other_role_is_refused_everywhere(
    who: str, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = client_as(users[who])
    assert call(client, "get", GLOBAL).status_code == 403
    assert call(client, "patch", GLOBAL, {"cash_max_open_orders": 3}).status_code == 403
    assert call(client, "get", BRANCHES).status_code == 403
    assert call(client, "get", branch_url(locations["a"])).status_code == 403
    assert call(client, "patch", branch_url(locations["a"]), {"pickup_enabled": False}).status_code == 403
    assert not AuditEvent.objects.filter(
        action__in=["store_setting_changed", "branch_store_setting_changed"]
    ).exists()
    assert not StoreSettings.objects.exists() and not BranchStoreSettings.objects.exists()


def test_anonymous_callers_are_refused() -> None:
    anon = APIClient()
    for url in (GLOBAL, BRANCHES):
        assert call(anon, "get", url).status_code in (401, 403)
    assert call(anon, "patch", GLOBAL, {"cash_max_open_orders": 3}, key=False).status_code in (401, 403)


def test_website_admin_still_has_no_inventory_access(wsa: Any) -> None:
    """Having store settings gives no other door (regression for BST1.1)."""
    client = client_as(wsa)
    assert call(client, "get", "/api/v1/stock/").status_code == 403


# ---- global settings --------------------------------------------------------------------------------------


def test_a_read_shows_the_defaults_and_writes_nothing(users: dict[str, Any]) -> None:
    body = call(client_as(users["sa"]), "get", GLOBAL).json()
    assert body["unpaid_hold_minutes"] == 120  # decision 6: two hours
    assert body["cash_max_open_orders"] == 2  # decision 10
    assert body["cash_requires_verified_account"] is True
    assert body["cash_no_show_strike_limit"] == 3
    assert body["contact_phone"] == "" and body["contact_email"] == "" and body["contact_address"] == ""
    assert not StoreSettings.objects.exists()


def test_a_change_is_saved_and_audited_with_old_and_new_values(users: dict[str, Any]) -> None:
    client = client_as(users["sa"])
    r = call(
        client,
        "patch",
        GLOBAL,
        {"unpaid_hold_minutes": 90, "contact_phone": "+233 24 000 0000", "contact_email": "shop@example.com"},
    )
    assert r.status_code == 200, r.content
    assert r.json()["unpaid_hold_minutes"] == 90 and r.json()["contact_phone"] == "+233 24 000 0000"
    assert call(client, "get", GLOBAL).json()["contact_email"] == "shop@example.com"
    event = AuditEvent.objects.get(action="store_setting_changed")
    assert event.before_values == {"unpaid_hold_minutes": 120, "contact_phone": "", "contact_email": ""}
    assert event.after_values == {
        "unpaid_hold_minutes": 90,
        "contact_phone": "+233 24 000 0000",
        "contact_email": "shop@example.com",
    }
    assert event.actor_id == users["sa"].pk


def test_a_change_that_changes_nothing_writes_no_audit_row(users: dict[str, Any]) -> None:
    client = client_as(users["sa"])
    assert call(client, "patch", GLOBAL, {"unpaid_hold_minutes": 90}).status_code == 200
    assert call(client, "patch", GLOBAL, {"unpaid_hold_minutes": 90}).status_code == 200
    assert AuditEvent.objects.filter(action="store_setting_changed").count() == 1


def test_a_retried_change_is_applied_once(users: dict[str, Any]) -> None:
    client = client_as(users["sa"])
    key = "6d9c1b0e-0f8d-4bb0-9a43-5f7f3b1a0001"
    first = call(client, "patch", GLOBAL, {"cash_max_open_orders": 4}, key=key)
    again = call(client, "patch", GLOBAL, {"cash_max_open_orders": 4}, key=key)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert AuditEvent.objects.filter(action="store_setting_changed").count() == 1


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"unpaid_hold_minutes": 4},
        {"unpaid_hold_minutes": 1441},
        {"unpaid_hold_minutes": "soon"},
        {"cash_max_open_orders": 0},
        {"cash_max_open_orders": 11},
        {"cash_no_show_strike_limit": 0},
        {"cash_requires_verified_account": "maybe"},
        {"contact_email": "not-an-email"},
        {"contact_phone": "x" * 31},
        {"contact_address": "y" * 301},
    ],
)
def test_bad_input_is_a_standard_400_and_changes_nothing(bad: dict[str, Any], users: dict[str, Any]) -> None:
    r = call(client_as(users["sa"]), "patch", GLOBAL, bad)
    assert r.status_code == 400 and r.json()["code"] == "validation_error", r.content
    assert not StoreSettings.objects.exists()
    assert not AuditEvent.objects.filter(action="store_setting_changed").exists()


def test_the_idempotency_key_is_required(users: dict[str, Any]) -> None:
    r = call(client_as(users["sa"]), "patch", GLOBAL, {"cash_max_open_orders": 3}, key=False)
    assert r.status_code == 400


# ---- branch settings --------------------------------------------------------------------------------------


def test_the_branch_list_has_every_active_branch_with_defaults_and_no_warehouse(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    rows = call(client_as(users["sa"]), "get", BRANCHES).json()["results"]
    ids = {r["location_id"] for r in rows}
    assert ids == {locations["a"].pk, locations["b"].pk}
    for row in rows:
        assert row["pickup_enabled"] is False and row["opening_hours"] == []
    assert not BranchStoreSettings.objects.exists()


def test_a_branch_can_switch_pickup_on_with_hours_and_it_is_audited(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = client_as(users["sa"])
    r = call(client, "patch", branch_url(locations["a"]), {"pickup_enabled": True, "opening_hours": WEEK})
    assert r.status_code == 200, r.content
    assert r.json()["pickup_enabled"] is True and r.json()["opening_hours"] == WEEK
    assert call(client, "get", branch_url(locations["a"])).json()["opening_hours"] == WEEK
    other = call(client, "get", branch_url(locations["b"])).json()
    assert other["pickup_enabled"] is False  # another branch is untouched
    event = AuditEvent.objects.get(action="branch_store_setting_changed")
    assert event.location_id == locations["a"].pk and event.target_ref == "A"
    assert event.before_values is not None and event.after_values is not None
    assert event.before_values["pickup_enabled"] is False and event.after_values["pickup_enabled"] is True
    assert event.after_values["opening_hours"] == WEEK


def test_pickup_cannot_be_enabled_without_opening_hours(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = client_as(users["sa"])
    r = call(client, "patch", branch_url(locations["a"]), {"pickup_enabled": True})
    assert r.status_code == 400 and r.json()["code"] == "validation_error"
    r = call(client, "patch", branch_url(locations["a"]), {"pickup_enabled": True, "opening_hours": []})
    assert r.status_code == 400
    ok = call(client, "patch", branch_url(locations["a"]), {"opening_hours": WEEK})
    assert ok.status_code == 200  # hours alone are fine
    assert call(client, "patch", branch_url(locations["a"]), {"pickup_enabled": True}).status_code == 200
    # hours may not be removed while pickup is on
    gone = call(client, "patch", branch_url(locations["a"]), {"opening_hours": []})
    assert gone.status_code == 400


@pytest.mark.parametrize(
    "hours",
    [
        [{"day": 7, "opens": "09:00", "closes": "18:00"}],
        [{"day": -1, "opens": "09:00", "closes": "18:00"}],
        [{"day": 0, "opens": "9am", "closes": "18:00"}],
        [{"day": 0, "opens": "09:00", "closes": "25:00"}],
        [{"day": 0, "opens": "18:00", "closes": "09:00"}],
        [{"day": 0, "opens": "09:00", "closes": "09:00"}],
        [
            {"day": 0, "opens": "09:00", "closes": "12:00"},
            {"day": 0, "opens": "13:00", "closes": "18:00"},
        ],
        [{"day": 0, "opens": "09:00"}],
        [{"opens": "09:00", "closes": "18:00"}],
        "9 to 6",
    ],
)
def test_bad_opening_hours_are_400(hours: Any, users: dict[str, Any], locations: dict[str, Any]) -> None:
    r = call(client_as(users["sa"]), "patch", branch_url(locations["a"]), {"opening_hours": hours})
    assert r.status_code == 400 and r.json()["code"] == "validation_error", r.content
    assert not BranchStoreSettings.objects.exists()


def test_hours_are_stored_in_day_order(users: dict[str, Any], locations: dict[str, Any]) -> None:
    client = client_as(users["sa"])
    shuffled = [WEEK[3], WEEK[0], WEEK[5]]
    r = call(client, "patch", branch_url(locations["a"]), {"opening_hours": shuffled})
    assert [h["day"] for h in r.json()["opening_hours"]] == [0, 3, 5]


def test_a_warehouse_or_an_unknown_location_is_404(users: dict[str, Any], locations: dict[str, Any]) -> None:
    client = client_as(users["sa"])
    assert call(client, "get", branch_url(locations["wh"])).status_code == 404
    assert call(client, "patch", branch_url(locations["wh"]), {"pickup_enabled": False}).status_code == 404
    assert call(client, "get", f"{BRANCHES}999999/").status_code == 404
    assert call(client, "patch", f"{BRANCHES}999999/", {"pickup_enabled": False}).status_code == 404


def test_an_inactive_branch_is_not_listed_and_not_editable(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    type(locations["b"]).objects.filter(pk=locations["b"].pk).update(is_active=False)
    client = client_as(users["sa"])
    ids = {r["location_id"] for r in call(client, "get", BRANCHES).json()["results"]}
    assert locations["b"].pk not in ids
    assert call(client, "patch", branch_url(locations["b"]), {"opening_hours": WEEK}).status_code == 404


def test_an_empty_branch_change_is_400_and_a_no_op_writes_no_audit(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = client_as(users["sa"])
    assert call(client, "patch", branch_url(locations["a"]), {}).status_code == 400
    assert call(client, "patch", branch_url(locations["a"]), {"pickup_enabled": False}).status_code == 200
    assert not AuditEvent.objects.filter(action="branch_store_setting_changed").exists()


# ---- concurrency ------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_first_writes_to_one_branch_both_land(users: dict[str, Any], locations: dict[str, Any]) -> None:
    """Both create the row at once; neither errors, and the result holds both changes."""
    barrier = threading.Barrier(2)

    def run(body: dict[str, Any]) -> int:
        try:
            client = client_as(users["sa"])
            barrier.wait(timeout=10)
            return int(call(client, "patch", branch_url(locations["a"]), body).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(run, [{"opening_hours": WEEK}, {"opening_hours": WEEK[:2]}]))
    assert results == [200, 200]
    assert BranchStoreSettings.objects.filter(location=locations["a"]).count() == 1

"""B12.10: the single notification system: notify(), recipient rules, idempotency, scope-safe reads."""

import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from django.db import connection, transaction

from accounts.models import UserStatus
from notifications.models import Notification
from notifications.services import NotifyError, inbox, notify, notify_safe
from tests.api import call, client_as

URL = "/api/v1/notifications/"
ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.django_db


# ---- notify(): who receives ----------------------------------------------------------------------


def test_a_notification_to_one_user_is_stored_unread(users: dict[str, Any]) -> None:
    made = notify("assignment_created", recipient=users["ba"], payload={"dispatch_id": 7})
    assert len(made) == 1 and made[0].recipient == users["ba"] and made[0].read_at is None
    assert made[0].payload == {"dispatch_id": 7} and made[0].audience_role == ""
    assert inbox(users["ba"]).count() == 1 and inbox(users["wa"]).count() == 0


def test_a_role_address_reaches_only_holders_at_the_location(
    users: dict[str, Any], locations: dict[str, Any], make_user: Callable[..., Any]
) -> None:
    ba_b = make_user("branch_admin", "b")
    made = notify("assignment_created", role="branch_admin", location=locations["a"], payload={"n": 1})
    assert [n.recipient_id for n in made] == [users["ba"].pk]
    assert made[0].audience_role == "branch_admin" and made[0].scope_location == locations["a"]
    assert inbox(ba_b).count() == 0  # the other branch's admin is not told about branch A
    notify("assignment_created", role="warehouse_admin", location=locations["wh"])
    assert inbox(users["wa"]).count() == 1 and inbox(users["ba"]).count() == 1


def test_global_roles_reach_every_active_holder_and_a_location_is_only_context(
    users: dict[str, Any], locations: dict[str, Any], make_user: Callable[..., Any]
) -> None:
    second = make_user("super_admin")
    made = notify("price_request_submitted", role="super_admin", location=locations["a"])
    assert {n.recipient_id for n in made} == {users["sa"].pk, second.pk}
    cw = notify("stock_adjusted", role="central_warehouse")
    assert [n.recipient_id for n in cw] == [users["cw"].pk]


@pytest.mark.parametrize(
    "state", [UserStatus.SUSPENDED, UserStatus.DEACTIVATED, UserStatus.PENDING_ACTIVATION]
)
def test_inactive_accounts_are_not_notified(state: str, users: dict[str, Any]) -> None:
    type(users["ba"]).objects.filter(pk=users["ba"].pk).update(status=state)
    users["ba"].refresh_from_db()
    assert notify("x", recipient=users["ba"]) == []
    assert notify("x", role="branch_admin", location=users["ba"].permanent_location) == []
    assert Notification.objects.count() == 0


def test_bad_addresses_and_payloads_are_programming_errors(users: dict[str, Any], locations: Any) -> None:
    for kwargs in (
        {},  # nobody
        {"recipient": users["ba"], "role": "branch_admin"},  # two addresses
        {"role": "branch_admin"},  # location-bound role without a location
        {"role": "warehouse_admin"},
        {"role": "front_staff", "location": locations["a"]},  # no permanent location: address a person
        {"role": "no_such_role"},
    ):
        with pytest.raises(NotifyError):
            notify("x", **kwargs)
    for key in ("unit_cost", "average_cost", "customer_name", "phone", "email", "min_price", "Minimum"):
        with pytest.raises(NotifyError):
            notify("x", recipient=users["sa"], payload={key: 1})
    assert Notification.objects.count() == 0


# ---- idempotent ------------------------------------------------------------------------------------


def test_the_same_dedupe_key_is_stored_once_per_recipient(users: dict[str, Any], locations: Any) -> None:
    first = notify("rejected", recipient=users["ba"], dedupe_key="dispatch-1-rejected")
    again = notify("rejected", recipient=users["ba"], dedupe_key="dispatch-1-rejected")
    assert len(first) == 1 and again == []
    notify("rejected", recipient=users["wa"], dedupe_key="dispatch-1-rejected")  # another person: fine
    notify("rejected", recipient=users["ba"], dedupe_key="dispatch-2-rejected")  # another key: fine
    assert Notification.objects.count() == 3
    # a role address repeated adds nothing for holders who already have it
    a = notify("assigned", role="branch_admin", location=locations["a"], dedupe_key="k")
    b = notify("assigned", role="branch_admin", location=locations["a"], dedupe_key="k")
    assert len(a) == 1 and b == []


def test_without_a_dedupe_key_every_call_stores_a_row(users: dict[str, Any]) -> None:
    notify("note", recipient=users["ba"])
    notify("note", recipient=users["ba"])
    assert inbox(users["ba"]).count() == 2


@pytest.mark.django_db(transaction=True)
def test_concurrent_sends_of_one_key_store_exactly_one_row(users: dict[str, Any]) -> None:
    outcomes: list[int] = []

    def send() -> None:
        try:
            outcomes.append(len(notify("race", recipient=users["ba"], dedupe_key="same")))
        finally:
            connection.close()

    threads = [threading.Thread(target=send) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(outcomes) == 1 and Notification.objects.filter(dedupe_key="same").count() == 1


def test_a_failed_notification_never_rolls_back_the_caller(users: dict[str, Any]) -> None:
    from branches.models import Location

    with transaction.atomic():
        Location.objects.create(kind="branch", code="KEEP", name="Kept")
        with mock.patch("notifications.services.notify", side_effect=RuntimeError("boom")):
            assert notify_safe("x", recipient=users["ba"]) == []
        assert Location.objects.filter(code="KEEP").exists()
    assert Location.objects.filter(code="KEEP").exists()
    assert len(notify_safe("fine", recipient=users["ba"])) == 1


# ---- API: scope-safe, paginated -------------------------------------------------------------------


@pytest.mark.parametrize("key", ["sa", "wa", "ba", "fs", "cw"])
def test_every_role_reads_only_its_own_notifications(key: str, users: dict[str, Any]) -> None:
    for k, user in users.items():
        notify("hello", recipient=user, payload={"for": k})
    body = call(client_as(users[key]), "GET", URL).json()
    assert body["count"] == 1 and body["results"][0]["payload"] == {"for": key}
    assert set(body["results"][0]) == {"id", "type", "payload", "created_at", "read_at", "is_read"}
    assert body["results"][0]["is_read"] is False


def test_anonymous_is_refused_and_pending_password_change_too(
    users: dict[str, Any], make_user: Callable[..., Any]
) -> None:
    from rest_framework.test import APIClient

    assert APIClient().get(URL).status_code == 401
    pending = make_user("branch_admin", "a", status=UserStatus.PENDING_ACTIVATION, must_change_password=True)
    client = APIClient()
    from tests.conftest import login

    login(client, pending)
    assert client.get(URL).status_code == 403


def test_another_users_notification_is_a_404_and_stays_unread(users: dict[str, Any]) -> None:
    row = notify("secret", recipient=users["sa"])[0]
    other = client_as(users["ba"])
    assert call(other, "POST", f"{URL}{row.pk}/read/").status_code == 404
    assert call(other, "POST", f"{URL}999999/read/").status_code == 404
    row.refresh_from_db()
    assert row.read_at is None


def test_mark_read_keeps_the_first_read_time_and_is_idempotent(users: dict[str, Any]) -> None:
    row = notify("n", recipient=users["ba"])[0]
    ba = client_as(users["ba"])
    first = call(ba, "POST", f"{URL}{row.pk}/read/", key="11111111-1111-4111-8111-111111111111")
    assert first.status_code == 200 and first.json()["is_read"] is True
    stamp = first.json()["read_at"]
    replay = call(ba, "POST", f"{URL}{row.pk}/read/", key="11111111-1111-4111-8111-111111111111")
    assert replay.json() == first.json()
    again = call(ba, "POST", f"{URL}{row.pk}/read/")  # a new key on an already-read row
    assert again.status_code == 200 and again.json()["read_at"] == stamp
    assert call(ba, "POST", f"{URL}{row.pk}/read/", key=False).status_code == 400  # a key is required


def test_unread_and_type_filters_and_read_all(users: dict[str, Any]) -> None:
    ba = client_as(users["ba"])
    for i in range(3):
        notify("a" if i < 2 else "b", recipient=users["ba"], payload={"i": i})
    notify("a", recipient=users["wa"])
    mine = call(ba, "GET", URL).json()
    assert [r["payload"]["i"] for r in mine["results"]] == [2, 1, 0]  # newest first
    call(ba, "POST", f"{URL}{mine['results'][0]['id']}/read/")
    assert call(ba, "GET", URL, {"unread": "true"}).json()["count"] == 2
    assert call(ba, "GET", URL, {"unread": "false"}).json()["count"] == 1
    assert call(ba, "GET", URL, {"type": "a"}).json()["count"] == 2
    done = call(ba, "POST", f"{URL}read-all/")
    assert done.status_code == 200 and done.json() == {"marked": 2}
    assert call(ba, "GET", URL, {"unread": "true"}).json()["count"] == 0
    assert call(client_as(users["wa"]), "GET", URL, {"unread": "true"}).json()["count"] == 1  # untouched
    assert call(ba, "GET", URL, {"unread": "maybe"}).status_code == 400


def test_the_list_is_paginated(users: dict[str, Any]) -> None:
    for i in range(30):
        notify("bulk", recipient=users["fs"], payload={"i": i})
    body = call(client_as(users["fs"]), "GET", URL, {"page_size": 10}).json()
    assert body["count"] == 30 and len(body["results"]) == 10 and body["next"]


# ---- one mechanism only ---------------------------------------------------------------------------


def test_there_is_no_second_notification_mechanism() -> None:
    """No other app defines a notification model or table, and nothing sends email or messages directly."""
    offenders: list[str] = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith((".venv", "tests/", "notifications/")) or "/migrations/" in rel:
            continue
        if rel == "sales/sharing.py":  # B15.2: e-mail of a receipt link to a CUSTOMER, not a notification
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"class \w*Notif\w*\(", text) or re.search(r"\bsend_mail\(|\bEmailMessage\(", text):
            offenders.append(rel)
    assert offenders == []

# ruff: noqa: F811 (fixtures are imported by name and used as arguments)
"""B17.1: overdue assignment and transfer reminders, once per overdue item, on the scheduler."""

from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.utils import timezone

from inventory.models import Item
from notifications.models import Notification
from tests.api import call, client_as
from tests.test_b5_stock_flow import TRF, items, make_dispatch  # noqa: F401
from transfers.models import Dispatch
from transfers.reminders import send_overdue_reminders

pytestmark = pytest.mark.django_db
TYPE = "dispatch_overdue"


def age(d: dict[str, Any], hours: int) -> Dispatch:
    row = Dispatch.objects.get(pk=d["id"])
    row.dispatched_at = timezone.now() - timedelta(hours=hours)
    row.save(update_fields=["dispatched_at"])
    return row


def reminders() -> list[Notification]:
    return list(Notification.objects.filter(type=TYPE).order_by("recipient_id"))


def test_a_dispatch_inside_the_window_is_not_reminded(
    users: dict[str, Any], locations: Any, items: dict[str, Item]
) -> None:
    d = make_dispatch(users, locations, items)
    age(d, 47)
    assert send_overdue_reminders() == 0
    assert reminders() == []


def test_an_overdue_dispatch_tells_the_receiving_branch_admin_and_the_sending_warehouse_admin(
    users: dict[str, Any], locations: Any, items: dict[str, Item]
) -> None:
    d = make_dispatch(users, locations, items)
    age(d, 49)
    assert send_overdue_reminders() == 1
    rows = reminders()
    assert {n.recipient_id for n in rows} == {users["ba"].pk, users["wa"].pk}
    for n in rows:
        assert n.payload["reference"] == d["reference"] and n.payload["hours"] >= 48
        assert n.payload["origin"] == "Central Warehouse" and n.payload["destination"] == "Branch A"
        assert not any(k in n.payload for k in ("cost", "customer", "min_price"))
    feed = call(client_as(users["ba"]), "GET", "/api/v1/notifications/").json()["results"]
    assert TYPE in {n["type"] for n in feed}
    for role in ("sa", "fs", "cw"):
        assert Notification.objects.filter(type=TYPE, recipient=users[role]).count() == 0


def test_each_overdue_item_is_reminded_once_however_often_the_job_runs(
    users: dict[str, Any], locations: Any, items: dict[str, Item]
) -> None:
    d = make_dispatch(users, locations, items)
    age(d, 100)
    assert send_overdue_reminders() == 1
    assert send_overdue_reminders() == 0
    out = StringIO()
    call_command("send_overdue_reminders", stdout=out)
    assert len(reminders()) == 2
    assert "reminded 0" in out.getvalue()


def test_a_received_or_rejected_dispatch_is_never_reminded(
    users: dict[str, Any], locations: Any, items: dict[str, Item]
) -> None:
    d = make_dispatch(users, locations, items)
    age(d, 100)
    resp = call(
        client_as(users["ba"]), "POST", f"{TRF}{d['id']}/receive/", {"decision": "reject", "reason": "wrong"}
    )
    assert resp.status_code == 200
    assert send_overdue_reminders() == 0
    assert reminders() == []


def test_the_window_is_configurable(
    users: dict[str, Any], locations: Any, items: dict[str, Item], settings: Any
) -> None:
    settings.DISPATCH_OVERDUE_HOURS = 6
    d = make_dispatch(users, locations, items)
    age(d, 7)
    assert send_overdue_reminders() == 1


def test_a_warehouse_destination_reminds_the_super_admin(
    users: dict[str, Any], locations: Any, items: dict[str, Item]
) -> None:
    from branches.models import Location, LocationKind

    d = make_dispatch(users, locations, items)
    wh2 = Location.objects.create(kind=LocationKind.WAREHOUSE, code="W2", name="Second Warehouse")
    row = age(d, 60)
    row.destination_location = wh2
    row.save(update_fields=["destination_location"])
    assert send_overdue_reminders() == 1
    assert {n.recipient_id for n in reminders()} == {users["sa"].pk, users["wa"].pk}


def test_a_failed_reminder_does_not_stop_the_job_and_is_retried_next_run(
    users: dict[str, Any], locations: Any, items: dict[str, Item], monkeypatch: pytest.MonkeyPatch
) -> None:
    import transfers.reminders as mod

    d = make_dispatch(users, locations, items)
    age(d, 60)
    monkeypatch.setattr(mod, "notify_safe", lambda *a, **k: [])
    assert send_overdue_reminders() == 0
    monkeypatch.undo()
    assert send_overdue_reminders() == 1


def test_the_command_reports_the_count(users: dict[str, Any], locations: Any, items: dict[str, Item]) -> None:
    d = make_dispatch(users, locations, items)
    age(d, 60)
    out = StringIO()
    call_command("send_overdue_reminders", stdout=out)
    assert "reminded 1" in out.getvalue()

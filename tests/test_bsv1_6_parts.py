"""BSV1.6 (CR16): parts from stock to a service job, only through the stock service.

New movement reasons `service_job_issue` and `service_job_return`; short stock blocks the issue; a return can
never exceed what was issued; every change has a ledger row and an audit row; stock never goes negative.
Written from docs/SERVICES_MODULE_PLAN.md sections 3.6 and 5.5."""

import random
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from typing import Any

import pytest
from django.db import connection
from rest_framework.test import APIClient

from audit.models import AuditEvent
from inventory.models import Item, ItemCost, ItemStatus, StockBalance
from services.models import JobStatus, ServiceJob, ServiceJobPart, ServicePartReturn, ServiceTimelineEntry
from stock_ledger.models import Bucket, MovementType, SourceType, StockMovement
from stock_ledger.services import StockChange, post_stock_changes
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock
from tests.test_bsv1_2_customers import as_role
from tests.test_bsv1_3_jobs import JOBS, at, make_customer, make_job, move

pytestmark = pytest.mark.django_db
OPEN_STATES = ["diagnosing", "quoted", "approved", "in_progress", "at_vendor"]


def parts_url(job: ServiceJob, part_id: int | None = None, action: str = "") -> str:
    base = f"{JOBS}{job.pk}/parts/"
    if part_id is not None:
        base += f"{part_id}/"
    return base + (f"{action}/" if action else "")


def field_of(response: Any) -> str | None:
    errors = response.json()["errors"]
    return str(errors[0]["field"]) if errors and errors[0]["field"] else None


@pytest.fixture
def screen(locations: dict[str, Any]) -> Item:
    """A 15 inch screen: 5 at branch A (average cost 80.0000), 2 at branch B."""
    item = Item.objects.create(
        sku="PART-SCR", name="Screen 15in", category=factories.category("Parts"), status=ItemStatus.ACTIVE
    )
    stock(locations["a"], item, 5, "80.0000")
    stock(locations["b"], item, 2, "80.0000")
    return item


@pytest.fixture
def job(users: dict[str, Any], locations: dict[str, Any]) -> ServiceJob:
    return at(make_job(locations, users), JobStatus.IN_PROGRESS)


@pytest.fixture
def ba(users: dict[str, Any]) -> APIClient:
    return client_as(users["ba"])


def issue(client: APIClient, job: ServiceJob, item: Item, quantity: int = 1, **extra: Any) -> Any:
    return call(client, "post", parts_url(job), {"item_id": item.pk, "quantity": quantity, **extra})


def give_back(client: APIClient, job: ServiceJob, part_id: int, quantity: int = 1, **extra: Any) -> Any:
    return call(client, "post", parts_url(job, part_id, "return"), {"quantity": quantity, **extra})


def on_hand(location: Any, item: Item) -> int:
    row = StockBalance.objects.filter(location=location, item=item).first()
    return row.on_hand if row else 0


# ---- permissions and scope -------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["sa", "wa", "ba", "fs"])
def test_every_services_role_can_issue_and_return_in_scope(
    role: str, users: dict[str, Any], locations: dict[str, Any], job: ServiceJob, screen: Item
) -> None:
    client = as_role(users, locations, role)
    r = issue(client, job, screen, 2)
    assert r.status_code == 201, r.content
    assert call(client, "get", parts_url(job)).status_code == 200
    assert give_back(client, job, r.json()["id"], 1).status_code == 200


def test_roles_without_services_are_refused_and_nothing_moves(
    users: dict[str, Any], job: ServiceJob, screen: Item, make_user: Any, locations: dict[str, Any]
) -> None:
    for client in (client_as(users["cw"]), client_as(make_user("website_admin"))):
        assert call(client, "get", parts_url(job)).status_code == 403
        assert issue(client, job, screen).status_code == 403
        assert give_back(client, job, 1).status_code == 403
        assert call(client, "post", parts_url(job, 1, "write-off"), {"reason": "x"}).status_code == 403
    assert on_hand(locations["a"], screen) == 5 and not ServiceJobPart.objects.exists()
    assert not StockMovement.objects.filter(movement_type=MovementType.SERVICE_JOB_ISSUE).exists()


def test_a_job_in_another_branch_is_404_and_stock_is_untouched(
    users: dict[str, Any], locations: dict[str, Any], screen: Item
) -> None:
    far = at(make_job(locations, users, branch="b", customer=make_customer("+233244100888")), "in_progress")
    for who in ("ba", "fs"):
        client = as_role(users, locations, who)
        assert call(client, "get", parts_url(far)).status_code == 404
        assert issue(client, far, screen).status_code == 404
        assert give_back(client, far, 1).status_code == 404
    assert on_hand(locations["b"], screen) == 2 and on_hand(locations["a"], screen) == 5


def test_anonymous_and_flag_off(settings: Any, ba: APIClient, job: ServiceJob, screen: Item) -> None:
    anon = APIClient()
    assert call(anon, "get", parts_url(job)).status_code in (401, 403)
    assert call(
        anon, "post", parts_url(job), {"item_id": screen.pk, "quantity": 1}, key=False
    ).status_code in (401, 403)
    settings.SERVICES_ENABLED = False
    assert call(ba, "get", parts_url(job)).status_code == 404
    assert issue(ba, job, screen).status_code == 404
    assert give_back(ba, job, 1).status_code == 404


# ---- issue ------------------------------------------------------------------------------------------------


def test_issuing_a_part_takes_it_from_the_jobs_branch_through_the_stock_service(
    ba: APIClient, job: ServiceJob, screen: Item, locations: dict[str, Any], users: dict[str, Any]
) -> None:
    r = issue(ba, job, screen, 2)
    body = r.json()
    assert r.status_code == 201, r.content
    assert body["quantity"] == 2 and body["returned_quantity"] == 0 and body["outstanding_quantity"] == 2
    assert body["sku"] == "PART-SCR" and body["location_id"] == locations["a"].pk
    assert on_hand(locations["a"], screen) == 3 and on_hand(locations["b"], screen) == 2
    movement = StockMovement.objects.get(movement_type=MovementType.SERVICE_JOB_ISSUE)
    assert (movement.bucket, movement.quantity_delta, movement.balance_after) == (Bucket.ON_HAND, -2, 3)
    assert (movement.source_type, movement.source_id, movement.source_line_id) == (
        SourceType.SERVICE_JOB,
        job.pk,
        body["id"],
    )
    assert movement.location_id == locations["a"].pk and movement.actor_id == users["ba"].pk
    assert movement.source_ref == job.reference
    # one stock audit row (same operation) and one service audit row with the job
    assert AuditEvent.objects.filter(action="stock_posted", operation_id=movement.operation_id).count() == 1
    event = AuditEvent.objects.get(action="service_part_issued")
    assert event.after_values is not None
    assert event.target_ref == job.reference and event.after_values["sku"] == "PART-SCR"
    assert event.after_values["quantity"] == 2
    assert ServiceTimelineEntry.objects.filter(job=job, kind="part").count() == 1


def test_the_cost_is_a_snapshot_of_the_average_cost_at_issue(
    ba: APIClient, job: ServiceJob, screen: Item
) -> None:
    first = issue(ba, job, screen, 1).json()
    ItemCost.objects.filter(item=screen).update(average_cost=Decimal("95.5000"))
    second = issue(ba, job, screen, 2).json()
    assert first["unit_cost"] == "80.00" and first["line_cost"] == "80.00"
    assert second["unit_cost"] == "95.50" and second["line_cost"] == "191.00"
    assert ServiceJobPart.objects.get(pk=first["id"]).unit_cost == Decimal("80.0000")  # 4 dp kept


def test_a_part_with_no_cost_row_is_issued_at_zero_cost(
    ba: APIClient, job: ServiceJob, locations: dict[str, Any]
) -> None:
    item = Item.objects.create(
        sku="PART-FREE", name="Free", category=factories.category("Parts"), status=ItemStatus.ACTIVE
    )
    post_stock_changes(
        [
            StockChange(
                location=locations["a"],
                item=item,
                bucket=Bucket.ON_HAND,
                delta=3,
                movement_type=MovementType.OPENING_BALANCE,
                source_type=SourceType.CSV_IMPORT,
                source_id=777,
                source_line_id=1,
            )
        ],
        actor=None,
    )
    r = issue(ba, job, item, 1)
    assert r.status_code == 201 and r.json()["unit_cost"] == "0.00"
    assert r.json()["cost_known"] is False  # 0.00 is "unknown", not a real cost
    listed = call(ba, "get", parts_url(job)).json()["results"]
    assert [p["cost_known"] for p in listed] == [False]


def test_a_part_with_a_cost_row_says_the_cost_is_known(ba: APIClient, job: ServiceJob, screen: Item) -> None:
    assert issue(ba, job, screen, 1).json()["cost_known"] is True


def test_front_staff_get_no_cost_known_key(
    users: dict[str, Any], locations: dict[str, Any], job: ServiceJob, screen: Item
) -> None:
    issue(client_as(users["ba"]), job, screen, 1)
    fs = as_role(users, locations, "fs")
    body = call(fs, "get", parts_url(job)).json()["results"]
    assert body and all("cost_known" not in p and "unit_cost" not in p for p in body)


def test_short_stock_blocks_the_issue_and_writes_nothing(
    ba: APIClient, job: ServiceJob, screen: Item, locations: dict[str, Any]
) -> None:
    r = issue(ba, job, screen, 6)
    assert r.status_code == 409 and r.json()["code"] == "insufficient_stock", r.content
    assert on_hand(locations["a"], screen) == 5
    assert not ServiceJobPart.objects.exists()
    assert not StockMovement.objects.filter(movement_type=MovementType.SERVICE_JOB_ISSUE).exists()
    assert not AuditEvent.objects.filter(action="service_part_issued").exists()
    assert not ServiceTimelineEntry.objects.filter(kind="part").exists()
    assert issue(ba, job, screen, 5).status_code == 201  # exactly what is there is fine
    assert on_hand(locations["a"], screen) == 0
    assert issue(ba, job, screen, 1).status_code == 409  # and never below zero


def test_stock_held_for_something_else_is_not_available(
    ba: APIClient, job: ServiceJob, screen: Item, locations: dict[str, Any]
) -> None:
    post_stock_changes(
        [
            StockChange(
                location=locations["a"],
                item=screen,
                bucket=Bucket.RESERVED,
                delta=3,
                movement_type=MovementType.DISPATCH,
                source_type=SourceType.DISPATCH,
                source_id=1,
                source_line_id=1,
            )
        ],
        actor=None,
    )
    assert issue(ba, job, screen, 3).status_code == 409  # available is 5 - 3 = 2
    assert issue(ba, job, screen, 2).status_code == 201
    row = StockBalance.objects.get(location=locations["a"], item=screen)
    assert (row.on_hand, row.reserved) == (3, 3)


def test_the_branch_with_no_stock_cannot_borrow_another_branchs(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    item = Item.objects.create(
        sku="PART-ONLY-B", name="Only at B", category=factories.category("Parts"), status=ItemStatus.ACTIVE
    )
    stock(locations["b"], item, 4)
    mine = at(make_job(locations, users), "in_progress")
    assert issue(client_as(users["ba"]), mine, item, 1).status_code == 409


@pytest.mark.parametrize("status", OPEN_STATES)
def test_parts_can_be_issued_while_work_is_open(
    status: str, ba: APIClient, users: dict[str, Any], locations: dict[str, Any], screen: Item
) -> None:
    other = at(
        make_job(locations, users, customer=make_customer(f"+2332441{abs(hash(status)) % 90000 + 10000}")),
        status,
    )
    assert issue(ba, other, screen).status_code == 201


@pytest.mark.parametrize(
    "status", ["received", "ready", "collected", "declined", "cancelled", "abandoned", "unrepairable"]
)
def test_parts_cannot_be_issued_outside_open_work(
    status: str, ba: APIClient, users: dict[str, Any], locations: dict[str, Any], screen: Item
) -> None:
    other = at(
        make_job(locations, users, customer=make_customer(f"+2332442{abs(hash(status)) % 90000 + 10000}")),
        status,
    )
    r = issue(ba, other, screen)
    assert r.status_code == 409 and r.json()["code"] == "parts_not_allowed", r.content
    assert on_hand(locations["a"], screen) == 5 and not ServiceJobPart.objects.exists()


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"quantity": 1},
        {"item_id": 1},
        {"item_id": "x", "quantity": 1},
        {"item_id": 1, "quantity": 0},
        {"item_id": 1, "quantity": -2},
        {"item_id": 1, "quantity": 1.5},
        {"item_id": 1, "quantity": "two"},
        {"item_id": 1, "quantity": 100001},
        {"item_id": 999999, "quantity": 1},
    ],
)
def test_bad_issue_input_is_400_and_moves_nothing(
    body: dict[str, Any], ba: APIClient, job: ServiceJob, screen: Item, locations: dict[str, Any]
) -> None:
    if body.get("item_id") == 1:
        body = {**body, "item_id": screen.pk}
    r = call(ba, "post", parts_url(job), body)
    assert r.status_code == 400 and r.json()["code"] == "validation_error", r.content
    assert on_hand(locations["a"], screen) == 5 and not ServiceJobPart.objects.exists()


def test_a_draft_item_cannot_be_issued(ba: APIClient, job: ServiceJob, locations: dict[str, Any]) -> None:
    item = Item.objects.create(
        sku="PART-DRAFT", name="Draft", category=factories.category("Parts"), status=ItemStatus.DRAFT
    )
    r = issue(ba, job, item)
    assert r.status_code == 400 and field_of(r) == "item_id"


def test_a_retried_issue_takes_the_part_once(
    ba: APIClient, job: ServiceJob, screen: Item, locations: dict[str, Any]
) -> None:
    key = "6d9c1b0e-0f8d-4bb0-9a43-5f7f3b1a0066"
    a = call(ba, "post", parts_url(job), {"item_id": screen.pk, "quantity": 2}, key=key)
    b = call(ba, "post", parts_url(job), {"item_id": screen.pk, "quantity": 2}, key=key)
    assert a.status_code == b.status_code == 201 and a.json() == b.json()
    assert on_hand(locations["a"], screen) == 3
    assert ServiceJobPart.objects.count() == 1
    assert StockMovement.objects.filter(movement_type=MovementType.SERVICE_JOB_ISSUE).count() == 1
    other = call(ba, "post", parts_url(job), {"item_id": screen.pk, "quantity": 3}, key=key)
    assert other.status_code == 409 and other.json()["code"] == "idempotency_conflict"


# ---- return -----------------------------------------------------------------------------------------------


def test_a_return_puts_the_stock_back_and_links_to_the_issue(
    ba: APIClient, job: ServiceJob, screen: Item, locations: dict[str, Any]
) -> None:
    part = issue(ba, job, screen, 3).json()
    r = give_back(ba, job, part["id"], 2, reason="Wrong model")
    body = r.json()
    assert r.status_code == 200, r.content
    assert body["returned_quantity"] == 2 and body["outstanding_quantity"] == 1
    assert body["returns"][0]["quantity"] == 2 and body["returns"][0]["reason"] == "Wrong model"
    assert on_hand(locations["a"], screen) == 4
    issue_row = StockMovement.objects.get(movement_type=MovementType.SERVICE_JOB_ISSUE)
    back = StockMovement.objects.get(movement_type=MovementType.SERVICE_JOB_RETURN)
    assert (back.bucket, back.quantity_delta, back.balance_after) == (Bucket.ON_HAND, 2, 4)
    assert back.reverses_movement_id == issue_row.pk and back.source_type == SourceType.SERVICE_JOB
    assert back.location_id == locations["a"].pk and back.note == "Wrong model"
    assert AuditEvent.objects.filter(action="stock_posted", operation_id=back.operation_id).count() == 1
    returned_event = AuditEvent.objects.get(action="service_part_returned")
    assert returned_event.after_values is not None and returned_event.after_values["quantity"] == 2
    assert ServiceTimelineEntry.objects.filter(job=job, kind="part").count() == 2


def test_parts_come_back_in_several_returns_up_to_the_issued_quantity(
    ba: APIClient, job: ServiceJob, screen: Item, locations: dict[str, Any]
) -> None:
    part = issue(ba, job, screen, 3).json()
    assert give_back(ba, job, part["id"], 1).status_code == 200
    assert give_back(ba, job, part["id"], 1).status_code == 200
    over = give_back(ba, job, part["id"], 2)
    assert over.status_code == 409 and over.json()["code"] == "return_exceeds_issue"
    assert give_back(ba, job, part["id"], 1).status_code == 200
    assert on_hand(locations["a"], screen) == 5
    done = give_back(ba, job, part["id"], 1)
    assert done.status_code == 409  # nothing left to return
    row = ServiceJobPart.objects.get()
    assert row.returned_quantity == 3 and ServicePartReturn.objects.filter(part=row).count() == 3
    assert StockMovement.objects.filter(movement_type=MovementType.SERVICE_JOB_RETURN).count() == 3


@pytest.mark.parametrize("quantity", [0, -1, "x", 1.5])
def test_a_bad_return_quantity_is_400(quantity: Any, ba: APIClient, job: ServiceJob, screen: Item) -> None:
    part = issue(ba, job, screen, 2).json()
    r = give_back(ba, job, part["id"], quantity)
    assert r.status_code == 400 and r.json()["code"] == "validation_error"
    assert ServiceJobPart.objects.get().returned_quantity == 0


def test_a_part_of_another_job_or_an_unknown_part_is_404(
    ba: APIClient, job: ServiceJob, screen: Item, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    part = issue(ba, job, screen, 2).json()
    other = at(make_job(locations, users, customer=make_customer("+233244100555")), "in_progress")
    assert give_back(ba, other, part["id"]).status_code == 404
    assert give_back(ba, job, 999999).status_code == 404
    assert call(ba, "post", parts_url(other, part["id"], "write-off"), {"reason": "x"}).status_code == 404
    assert ServiceJobPart.objects.get().returned_quantity == 0


def test_a_collected_job_takes_no_returns_but_other_closed_jobs_do(
    ba: APIClient, job: ServiceJob, screen: Item, locations: dict[str, Any]
) -> None:
    part = issue(ba, job, screen, 4).json()
    at(job, "collected")
    r = give_back(ba, job, part["id"])
    assert r.status_code == 409 and r.json()["code"] == "job_closed"
    assert on_hand(locations["a"], screen) == 1
    for status in ("declined", "cancelled", "unrepairable", "abandoned"):
        at(job, status)
        assert give_back(ba, job, part["id"]).status_code == 200, status
    assert on_hand(locations["a"], screen) == 5


def test_a_retried_return_puts_the_stock_back_once(
    ba: APIClient, job: ServiceJob, screen: Item, locations: dict[str, Any]
) -> None:
    part = issue(ba, job, screen, 3).json()
    key = "6d9c1b0e-0f8d-4bb0-9a43-5f7f3b1a0077"
    a = call(ba, "post", parts_url(job, part["id"], "return"), {"quantity": 2}, key=key)
    b = call(ba, "post", parts_url(job, part["id"], "return"), {"quantity": 2}, key=key)
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert on_hand(locations["a"], screen) == 4
    assert StockMovement.objects.filter(movement_type=MovementType.SERVICE_JOB_RETURN).count() == 1


# ---- write-off --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["sa", "wa", "ba"])
def test_admins_write_off_what_is_not_coming_back(
    role: str, users: dict[str, Any], locations: dict[str, Any], job: ServiceJob, screen: Item
) -> None:
    client = as_role(users, locations, role)
    part = issue(client, job, screen, 3).json()
    give_back(client, job, part["id"], 1)
    before = StockMovement.objects.count()
    r = call(client, "post", parts_url(job, part["id"], "write-off"), {"reason": "Damaged during fitting"})
    body = r.json()
    assert r.status_code == 200, r.content
    assert body["written_off"] is True and body["written_off_reason"] == "Damaged during fitting"
    assert body["outstanding_quantity"] == 0
    assert StockMovement.objects.count() == before  # the stock already left on issue: nothing moves
    assert AuditEvent.objects.filter(action="service_part_written_off").count() == 1
    assert give_back(client, job, part["id"]).status_code == 409  # a written-off part cannot be returned


def test_a_collected_job_takes_no_write_off_and_writes_nothing(
    ba: APIClient, job: ServiceJob, screen: Item
) -> None:
    part = issue(ba, job, screen, 2).json()
    at(job, "collected")
    timeline = ServiceTimelineEntry.objects.count()
    audits = AuditEvent.objects.filter(action="service_part_written_off").count()
    r = call(ba, "post", parts_url(job, part["id"], "write-off"), {"reason": "Damaged"})
    assert r.status_code == 409 and r.json()["code"] == "job_closed", r.content
    assert ServiceJobPart.objects.get(pk=part["id"]).written_off_reason == ""
    assert ServiceTimelineEntry.objects.count() == timeline
    assert AuditEvent.objects.filter(action="service_part_written_off").count() == audits


def test_front_staff_cannot_write_off_and_a_reason_is_required(
    users: dict[str, Any], locations: dict[str, Any], job: ServiceJob, screen: Item
) -> None:
    fs = as_role(users, locations, "fs")
    part = issue(fs, job, screen, 1).json()
    assert call(fs, "post", parts_url(job, part["id"], "write-off"), {"reason": "x"}).status_code == 403
    ba = client_as(users["ba"])
    assert call(ba, "post", parts_url(job, part["id"], "write-off"), {}).status_code == 400
    assert call(ba, "post", parts_url(job, part["id"], "write-off"), {"reason": "  "}).status_code == 400
    assert ServiceJobPart.objects.get().written_off_reason == ""


def test_nothing_to_write_off_when_it_all_came_back_or_was_written_off(
    ba: APIClient, job: ServiceJob, screen: Item
) -> None:
    part = issue(ba, job, screen, 1).json()
    give_back(ba, job, part["id"], 1)
    assert call(ba, "post", parts_url(job, part["id"], "write-off"), {"reason": "x"}).status_code == 409
    other = issue(ba, job, screen, 1).json()
    assert call(ba, "post", parts_url(job, other["id"], "write-off"), {"reason": "x"}).status_code == 200
    assert call(ba, "post", parts_url(job, other["id"], "write-off"), {"reason": "x"}).status_code == 409


# ---- the job rules that read parts -----------------------------------------------------------------------


def test_cancelling_waits_for_the_parts_to_be_returned_or_written_off(
    ba: APIClient, job: ServiceJob, screen: Item
) -> None:
    part = issue(ba, job, screen, 2).json()
    blocked = move(ba, job, "cancelled", reason="Customer left", payload={})
    assert blocked.status_code == 409 and "parts" in blocked.json()["message"].lower()
    give_back(ba, job, part["id"], 2)
    assert move(ba, job, "cancelled", reason="Customer left", payload={}).status_code == 200


def test_cancelling_after_a_write_off_passes_the_parts_guard(
    ba: APIClient, job: ServiceJob, screen: Item
) -> None:
    part = issue(ba, job, screen, 2).json()
    call(ba, "post", parts_url(job, part["id"], "write-off"), {"reason": "Fitted and failed"})
    assert move(ba, job, "cancelled", reason="Customer left", payload={}).status_code == 200


# ---- role-gated cost --------------------------------------------------------------------------------------


@pytest.mark.parametrize(("role", "sees_cost"), [("sa", True), ("wa", True), ("ba", True), ("fs", False)])
def test_cost_shows_to_super_admin_warehouse_admin_and_branch_admin_only(
    role: str,
    sees_cost: bool,
    users: dict[str, Any],
    locations: dict[str, Any],
    job: ServiceJob,
    screen: Item,
) -> None:
    client = as_role(users, locations, role)
    made = issue(client, job, screen, 2)
    listed = call(client, "get", parts_url(job)).json()["results"][0]
    returned = give_back(client, job, made.json()["id"], 1)
    for body in (made.json(), listed, returned.json()):
        assert ("unit_cost" in body) is sees_cost and ("line_cost" in body) is sees_cost
        assert "average_cost" not in body


def test_front_staff_never_see_cost_anywhere_in_the_response_text(
    users: dict[str, Any], locations: dict[str, Any], job: ServiceJob, screen: Item
) -> None:
    fs = as_role(users, locations, "fs")
    texts = [issue(fs, job, screen, 1).text, call(fs, "get", parts_url(job)).text]
    for text in texts:
        assert "cost" not in text.lower() and "80.0" not in text


# ---- the ledger holds under any sequence ------------------------------------------------------------------


def test_any_sequence_of_issues_and_returns_keeps_stock_equal_to_the_ledger(
    ba: APIClient, job: ServiceJob, screen: Item, locations: dict[str, Any]
) -> None:
    rng = random.Random(1912)  # noqa: S311  (a fixed seed for a repeatable test)
    parts: list[dict[str, Any]] = []
    for _ in range(40):
        if parts and rng.random() < 0.5:
            part = rng.choice(parts)
            r = give_back(ba, job, part["id"], rng.randint(1, 3))
            assert r.status_code in (200, 409)
            if r.status_code == 200:
                part.update(r.json())
        else:
            r = issue(ba, job, screen, rng.randint(1, 3))
            assert r.status_code in (201, 409)
            if r.status_code == 201:
                parts.append(r.json())
        level = on_hand(locations["a"], screen)
        assert level >= 0
        moved = sum(
            StockMovement.objects.filter(location=locations["a"], item=screen).values_list(
                "quantity_delta", flat=True
            )
        )
        assert level == moved  # opening 5 + issues (negative) + returns
        taken = sum(p.quantity - p.returned_quantity for p in ServiceJobPart.objects.all())
        assert level == 5 - taken


# ---- concurrency ------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_the_last_unit_goes_to_exactly_one_of_two_jobs(
    users: dict[str, Any], locations: dict[str, Any], screen: Item
) -> None:
    StockBalance.objects.filter(location=locations["a"], item=screen).update(on_hand=1)
    jobs = [
        at(make_job(locations, users, customer=make_customer(f"+23324411{n:04d}")), "in_progress")
        for n in range(2)
    ]
    barrier = threading.Barrier(2)

    def run(target: ServiceJob) -> int:
        try:
            client = client_as(users["ba"])
            barrier.wait(timeout=10)
            return int(issue(client, target, screen, 1).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(run, jobs))
    assert results == [201, 409]
    assert on_hand(locations["a"], screen) == 0
    assert ServiceJobPart.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_returns_that_together_exceed_the_issue_let_exactly_one_through(
    users: dict[str, Any], locations: dict[str, Any], job: ServiceJob, screen: Item
) -> None:
    client = client_as(users["ba"])
    part = issue(client, job, screen, 2).json()
    barrier = threading.Barrier(2)

    def run(_: int) -> int:
        try:
            c = client_as(users["ba"])
            barrier.wait(timeout=10)
            return int(give_back(c, job, part["id"], 2).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(run, [1, 2]))
    assert results == [200, 409]
    assert on_hand(locations["a"], screen) == 5
    assert ServiceJobPart.objects.get().returned_quantity == 2


@pytest.mark.django_db(transaction=True)
def test_a_return_racing_a_write_off_resolves_to_one(
    users: dict[str, Any], locations: dict[str, Any], job: ServiceJob, screen: Item
) -> None:
    client = client_as(users["ba"])
    part = issue(client, job, screen, 2).json()
    barrier = threading.Barrier(2)

    def run(kind: str) -> int:
        try:
            c = client_as(users["ba"])
            barrier.wait(timeout=10)
            if kind == "return":
                return int(give_back(c, job, part["id"], 2).status_code)
            return int(call(c, "post", parts_url(job, part["id"], "write-off"), {"reason": "x"}).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(run, ["return", "write"]))
    assert results == [200, 409]
    row = ServiceJobPart.objects.get()
    assert (row.returned_quantity == 2) != bool(row.written_off_reason)  # one or the other, never both


def test_a_part_issue_is_all_or_nothing_when_the_audit_step_fails(
    ba: APIClient, job: ServiceJob, screen: Item, locations: dict[str, Any], monkeypatch: Any
) -> None:
    from services import parts

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(parts, "record_event", boom)
    ba.raise_request_exception = False
    r = issue(ba, job, screen, 1)
    assert r.status_code == 500
    assert on_hand(locations["a"], screen) == 5
    assert (
        not ServiceJobPart.objects.exists()
        and not StockMovement.objects.filter(movement_type=MovementType.SERVICE_JOB_ISSUE).exists()
    )


def test_the_operation_id_is_a_uuid_per_action(ba: APIClient, job: ServiceJob, screen: Item) -> None:
    issue(ba, job, screen, 1)
    issue(ba, job, screen, 1)
    ids = list(
        StockMovement.objects.filter(movement_type="service_job_issue").values_list("operation_id", flat=True)
    )
    assert len(ids) == len(set(ids)) == 2 and all(isinstance(i, uuid.UUID) for i in ids)

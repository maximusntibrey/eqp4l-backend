"""BSV1.3 (CR16): jobs, the optimistic version, the timeline and the state machine.

The allowed moves and the role sets below are written from docs/SERVICES_MODULE_PLAN.md sections 4 and 6, not
read from the code under test. Quotes are written through their endpoints (BSV1.4) in the two guard tests that
read them first; the remaining quote rows (expired, superseded, mid-state) and the payments (BSV1.5), parts
(BSV1.6) and vendor handoffs (BSV2.1) are made through the ORM because their endpoints arrive later or cannot
produce those states; the guards read the same tables the endpoints write.
"""

import itertools
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from typing import Any

import pytest
from django.db import connection, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditEvent
from config.errors import ApiError
from customers.models import Customer
from sales.models import PaymentMethod
from services import state_machine
from services.models import (
    TERMINAL_STATUSES,
    JobStatus,
    PaymentKind,
    QuoteState,
    Series,
    ServiceJob,
    ServiceJobPart,
    ServicePayment,
    ServiceQuote,
    ServiceQuoteLine,
    ServiceTimelineEntry,
    ServiceType,
    Vendor,
    VendorHandoff,
    VendorPayment,
    VendorPaymentAllocation,
)
from services.numbering import next_number
from tests import factories
from tests.api import call, client_as
from tests.test_bsv1_2_customers import as_role

pytestmark = pytest.mark.django_db
JOBS = "/api/v1/service-jobs/"
ALL = [s.value for s in JobStatus]
ALLOWED = {
    ("received", "diagnosing"),
    ("diagnosing", "quoted"),
    ("quoted", "approved"),
    ("quoted", "declined"),
    ("approved", "in_progress"),
    ("approved", "at_vendor"),
    ("in_progress", "quoted"),
    ("at_vendor", "quoted"),
    ("in_progress", "ready"),
    ("at_vendor", "ready"),
    ("in_progress", "unrepairable"),
    ("at_vendor", "unrepairable"),
    ("ready", "collected"),
    ("ready", "abandoned"),
    *{(s, "cancelled") for s in ALL if s not in {t.value for t in TERMINAL_STATUSES}},
}
FRONT_STAFF_MOVES = {
    ("received", "diagnosing"),
    ("diagnosing", "quoted"),
    ("quoted", "approved"),
    ("quoted", "declined"),
    ("in_progress", "quoted"),
    ("at_vendor", "quoted"),
    ("ready", "collected"),
}


# ---- builders ---------------------------------------------------------------------------------------------


def make_customer(phone: str = "+233244100100") -> Customer:
    return Customer.objects.create(phone=phone, name="Kofi Boateng")


def make_job(
    locations: dict[str, Any], users: dict[str, Any], *, branch: str = "a", **extra: Any
) -> ServiceJob:
    customer = extra.pop("customer", None) or make_customer()
    with transaction.atomic():
        number, _ = next_number(Series.JOB)
    fields: dict[str, Any] = {
        "number": number,
        "location": locations[branch],
        "customer": customer,
        "service_type": ServiceType.objects.get(name="Repair"),
        "created_by": users["ba"],
        "device_description": "Dell Latitude 5420",
        "fault_reported": "No power",
        "provider_type": "in_house",
        "technician": users["ba"],
    }
    fields.update(extra)
    if fields.get("provider_type") == "vendor":
        fields["technician"] = None
    return ServiceJob.objects.create(**fields)


def make_quote(
    job: ServiceJob, state: str = QuoteState.ISSUED, total: str = "500.00", **extra: Any
) -> ServiceQuote:
    revision = job.quotes.count() + 1
    quote = ServiceQuote.objects.create(
        job=job,
        revision=revision,
        state=state,
        total=Decimal(total),
        subtotal=Decimal(total),
        created_by=job.created_by,
        **extra,
    )
    ServiceQuoteLine.objects.create(
        quote=quote,
        line_type="labour",
        description="Repair",
        quantity=1,
        unit_price=Decimal(total),
        line_total=Decimal(total),
    )
    return quote


def pay(job: ServiceJob, amount: str, kind: str = PaymentKind.DEPOSIT, **extra: Any) -> ServicePayment:
    _, number = next_number(Series.RECEIPT)
    return ServicePayment.objects.create(
        job=job,
        kind=kind,
        method=PaymentMethod.objects.get(code="cash"),
        amount=Decimal(amount),
        received_by=job.created_by,
        receipt_number=number,
        **extra,
    )


def move(client: APIClient, job: ServiceJob, target: str, **body: Any) -> Any:
    job.refresh_from_db()
    return call(
        client, "post", f"{JOBS}{job.pk}/transition/", {"target": target, "version": job.version, **body}
    )


def at(job: ServiceJob, status: str) -> ServiceJob:
    ServiceJob.objects.filter(pk=job.pk).update(status=status)
    job.refresh_from_db()
    return job


@pytest.fixture
def stage(users: dict[str, Any], locations: dict[str, Any]) -> dict[str, Any]:
    return {"users": users, "loc": locations, "sa": client_as(users["sa"]), "ba": client_as(users["ba"])}


# ---- create -----------------------------------------------------------------------------------------------


def create_body(customer: Customer, **over: Any) -> dict[str, Any]:
    stype = ServiceType.objects.get(name="Repair")
    return {
        "customer_id": customer.pk,
        "service_type_id": stype.pk,
        "device_description": "HP Pavilion",
        "device_brand": "HP",
        "fault_reported": "Screen cracked",
        "accessories": "Charger",
        **over,
    }


def link(customer: Customer, location: Any) -> None:
    from services.models import ServiceCustomerBranch

    ServiceCustomerBranch.objects.get_or_create(customer=customer, location=location)


@pytest.mark.parametrize("role", ["ba", "fs"])
def test_branch_staff_create_a_job_in_their_branch(
    role: str, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    customer = make_customer()
    link(customer, locations["a"])
    r = call(as_role(users, locations, role), "post", JOBS, create_body(customer))
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["reference"] == "SJ-0001" and body["status"] == "received" and body["version"] == 1
    assert (
        body["location_id"] == locations["a"].pk and body["provider_type"] == "" and body["charge"] == "0.00"
    )
    assert [t["kind"] for t in body["timeline"]] == ["created"]
    assert AuditEvent.objects.filter(action="service_job_created", target_ref="SJ-0001").count() == 1


@pytest.mark.parametrize("role", ["sa", "wa"])
def test_admins_must_name_the_branch(role: str, users: dict[str, Any], locations: dict[str, Any]) -> None:
    customer = make_customer()
    client = client_as(users[role])
    assert call(client, "post", JOBS, create_body(customer)).status_code == 400
    ok = call(client, "post", JOBS, create_body(customer, location_id=locations["b"].pk))
    assert ok.status_code == 201 and ok.json()["location_id"] == locations["b"].pk


def test_numbers_are_sequential_and_the_customer_is_linked_to_the_branch(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    c1, c2 = make_customer(), make_customer("+233244100101")
    for c in (c1, c2):
        link(c, locations["a"])
    refs = [call(ba, "post", JOBS, create_body(c)).json()["reference"] for c in (c1, c2)]
    assert refs == ["SJ-0001", "SJ-0002"]


def test_a_customer_from_another_branch_is_refused_and_a_foreign_branch_too(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    stranger = make_customer()
    link(stranger, locations["b"])
    assert call(ba, "post", JOBS, create_body(stranger)).status_code == 400
    mine = make_customer("+233244100102")
    link(mine, locations["a"])
    r = call(ba, "post", JOBS, create_body(mine, location_id=locations["b"].pk))
    assert r.status_code == 403 and r.json()["code"] == "wrong_branch"
    assert ServiceJob.objects.count() == 0


@pytest.mark.parametrize("who", ["cw", "wsa"])
def test_roles_without_services_cannot_create_or_list(
    who: str, users: dict[str, Any], make_user: Any
) -> None:
    client = client_as(make_user("website_admin") if who == "wsa" else users[who])
    assert call(client, "post", JOBS, {}).status_code == 403
    assert client.get(JOBS).status_code == 403


def test_bad_create_input_is_400_and_creates_nothing(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    customer = make_customer()
    link(customer, locations["a"])
    inactive = ServiceType.objects.create(name="Old", is_active=False)
    bad: list[dict[str, Any]] = [
        {},
        {"device_description": ""},
        {"fault_reported": ""},
        {"service_type_id": 999999},
        {"service_type_id": inactive.pk},
        {"customer_id": 999999},
        {"priority": "huge"},
        {"device_description": "x" * 301},
        {"expected_ready_date": "yesterday"},
        {"item_id": 999999},
        {"provider_type": "in_house"},
        {"provider_type": "vendor", "technician_id": users["ba"].pk},
    ]
    for over in bad:
        body = create_body(customer)
        body.update(over)
        for key in [k for k, v in over.items() if v == ""]:
            body[key] = ""
        if over == {}:
            body = {}
        assert call(ba, "post", JOBS, body).status_code == 400, over
    assert ServiceJob.objects.count() == 0


def test_a_warehouse_is_not_a_branch_for_a_job(users: dict[str, Any], locations: dict[str, Any]) -> None:
    customer = make_customer()
    r = call(client_as(users["sa"]), "post", JOBS, create_body(customer, location_id=locations["wh"].pk))
    assert r.status_code == 400


def test_the_provider_can_be_set_at_create_by_those_who_may_assign(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    customer = make_customer()
    link(customer, locations["a"])
    body = create_body(customer, provider_type="in_house", technician_id=users["ba"].pk)
    assert call(as_role(users, locations, "fs"), "post", JOBS, body).status_code == 403
    r = call(client_as(users["ba"]), "post", JOBS, body)
    assert (
        r.status_code == 201
        and r.json()["provider_type"] == "in_house"
        and r.json()["technician_id"] == users["ba"].pk
    )
    assert AuditEvent.objects.filter(action="service_provider_assigned").count() == 1


def test_an_archived_customer_cannot_get_a_job(users: dict[str, Any], locations: dict[str, Any]) -> None:
    from django.utils import timezone as tz

    from services.models import ServiceCustomerProfile

    customer = make_customer()
    link(customer, locations["a"])
    ServiceCustomerProfile.objects.create(customer=customer, archived_at=tz.now())
    assert call(client_as(users["ba"]), "post", JOBS, create_body(customer)).status_code == 409


def test_a_retried_create_makes_one_job(users: dict[str, Any], locations: dict[str, Any]) -> None:
    customer = make_customer()
    link(customer, locations["a"])
    ba, key = client_as(users["ba"]), uuid.uuid4()
    a = call(ba, "post", JOBS, create_body(customer), key=key)
    b = call(ba, "post", JOBS, create_body(customer), key=key)
    assert a.json() == b.json() and ServiceJob.objects.count() == 1


def test_flag_off_everything_is_404(settings: Any, users: dict[str, Any], stage: dict[str, Any]) -> None:
    job = make_job(stage["loc"], users)
    settings.SERVICES_ENABLED = False
    ba = client_as(users["ba"])
    assert ba.get(JOBS).status_code == 404 and ba.get(f"{JOBS}{job.pk}/").status_code == 404
    assert (
        call(ba, "post", f"{JOBS}{job.pk}/transition/", {"target": "diagnosing", "version": 1}).status_code
        == 404
    )


# ---- read scope -------------------------------------------------------------------------------------------


def test_branch_staff_see_only_their_branch_and_admins_all(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ja, jb = (
        make_job(locations, users),
        make_job(locations, users, branch="b", customer=make_customer("+233244100103")),
    )
    ba, fs_b = client_as(users["ba"]), as_role(users, locations, "fs", "b")

    def refs(c: APIClient) -> set[str]:
        return {r["reference"] for r in c.get(JOBS).json()["results"]}

    assert refs(ba) == {ja.reference} and refs(fs_b) == {jb.reference}
    assert refs(client_as(users["sa"])) == refs(client_as(users["wa"])) == {ja.reference, jb.reference}
    assert ba.get(f"{JOBS}{jb.pk}/").status_code == 404
    assert ba.get(f"{JOBS}999999/").json() == ba.get(f"{JOBS}{jb.pk}/").json()
    assert call(ba, "patch", f"{JOBS}{jb.pk}/", {"version": 1, "diagnosis": "x"}).status_code == 404
    assert (
        call(ba, "post", f"{JOBS}{jb.pk}/transition/", {"target": "diagnosing", "version": 1}).status_code
        == 404
    )
    assert (
        fs_b.get(JOBS, {"location_id": locations["a"].pk}).json()["count"] == 0
    )  # a filter cannot widen the scope


def test_filters_search_and_paging(users: dict[str, Any], locations: dict[str, Any]) -> None:
    a = make_job(locations, users, device_description="MacBook Air", priority="urgent")
    b = make_job(locations, users, device_description="Lenovo", customer=make_customer("+233244100104"))
    at(b, "ready")
    vendor = Vendor.objects.create(name="FixIt")
    c = make_job(
        locations, users, provider_type="vendor", vendor=vendor, customer=make_customer("+233244100105")
    )
    sa = client_as(users["sa"])

    def refs(**params: Any) -> list[str]:
        return sorted(r["reference"] for r in sa.get(JOBS, params).json()["results"])

    assert refs(status="ready") == [b.reference]
    assert refs(priority="urgent") == [a.reference]
    assert refs(provider_type="vendor") == [c.reference] and refs(vendor_id=vendor.pk) == [c.reference]
    assert refs(customer_id=a.customer_id) == [a.reference]
    assert refs(location_id=locations["a"].pk) == sorted([a.reference, b.reference, c.reference])
    assert refs(search="macbook") == [a.reference] and refs(search=a.reference) == [a.reference]
    assert refs(search="0244100104") == [b.reference]
    at(c, "cancelled")
    assert refs(open="true") == sorted([a.reference, b.reference]) and refs(open="false") == [c.reference]
    assert sa.get(JOBS, {"page_size": 2}).json()["count"] == 3
    assert sa.get(JOBS, {"vendor_id": "x"}).status_code == 400


def test_detail_shows_the_timeline_money_and_the_moves_this_role_may_try(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = make_job(locations, users)
    make_quote(job, QuoteState.APPROVED, "500.00")
    pay(job, "200.00")
    at(job, "quoted")
    body = client_as(users["sa"]).get(f"{JOBS}{job.pk}/").json()
    assert (body["charge"], body["paid_total"], body["balance"]) == ("500.00", "200.00", "300.00")
    assert sorted(body["allowed_transitions"]) == ["approved", "cancelled", "declined"]
    fs = as_role(users, locations, "fs").get(f"{JOBS}{job.pk}/").json()
    assert sorted(fs["allowed_transitions"]) == ["approved", "declined"]  # Front Staff: no cancel
    assert "cost" in body  # BSV1.7: Super Admin sees the cost block; Front Staff never do
    assert "cost" not in json.dumps(fs) and "margin" not in json.dumps(fs)


# ---- edit -------------------------------------------------------------------------------------------------


def patch(client: APIClient, job: ServiceJob, **body: Any) -> Any:
    job.refresh_from_db()
    return call(client, "patch", f"{JOBS}{job.pk}/", {"version": job.version, **body})


def test_a_job_can_be_edited_and_the_version_moves(users: dict[str, Any], locations: dict[str, Any]) -> None:
    job = make_job(locations, users)
    r = patch(client_as(users["ba"]), job, diagnosis="Dead board", priority="urgent")
    assert r.status_code == 200 and r.json()["diagnosis"] == "Dead board" and r.json()["version"] == 2
    entry = ServiceTimelineEntry.objects.get(job=job, kind="edit")
    assert sorted(entry.data["fields"]) == ["diagnosis", "priority"]
    event = AuditEvent.objects.get(action="service_job_updated")
    assert "Dead board" not in json.dumps([event.before_values, event.after_values])


def test_a_stale_version_is_409_and_changes_nothing(users: dict[str, Any], locations: dict[str, Any]) -> None:
    job = make_job(locations, users)
    ba = client_as(users["ba"])
    r = call(ba, "patch", f"{JOBS}{job.pk}/", {"version": 5, "diagnosis": "x"})
    assert r.json()["code"] == "version_conflict"
    job.refresh_from_db()
    assert job.diagnosis == "" and job.version == 1
    assert call(ba, "patch", f"{JOBS}{job.pk}/", {"diagnosis": "x"}).status_code == 400  # version is required


def test_an_edit_that_changes_nothing_does_not_bump_the_version(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = make_job(locations, users)
    r = patch(client_as(users["ba"]), job, fault_reported=job.fault_reported)
    assert r.status_code == 200 and r.json()["version"] == 1
    assert not AuditEvent.objects.filter(action="service_job_updated").exists()


@pytest.mark.parametrize(
    "bad",
    [{}, {"priority": "huge"}, {"fault_reported": "x" * 2001}, {"expected_ready_date": "x"}],
)
def test_bad_edits_are_400(bad: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]) -> None:
    job = make_job(locations, users)
    assert patch(client_as(users["ba"]), job, **bad).status_code == 400


@pytest.mark.parametrize("status", ["collected", "declined", "cancelled", "abandoned", "unrepairable"])
def test_a_closed_job_is_read_only(status: str, users: dict[str, Any], locations: dict[str, Any]) -> None:
    job = at(make_job(locations, users), status)
    r = patch(client_as(users["sa"]), job, diagnosis="late")
    assert r.status_code == 409 and r.json()["code"] == "job_closed"


def test_the_provider_rules(users: dict[str, Any], locations: dict[str, Any]) -> None:
    job = make_job(locations, users, provider_type="", technician=None)
    vendor = Vendor.objects.create(name="FixIt")
    ba, fs = client_as(users["ba"]), as_role(users, locations, "fs")
    assert (
        patch(fs, job, provider_type="vendor", vendor_id=vendor.pk).status_code == 403
    )  # no services.assign
    assert patch(ba, job, provider_type="vendor", vendor_id=vendor.pk).status_code == 200
    assert AuditEvent.objects.filter(action="service_provider_assigned").count() == 1
    no_reason = patch(ba, job, provider_type="in_house", technician_id=users["wa"].pk)
    assert no_reason.json()["code"] == "validation_error"
    changed = patch(
        ba, job, provider_type="in_house", technician_id=users["wa"].pk, provider_reason="Vendor busy"
    )
    assert changed.status_code == 200 and changed.json()["vendor_id"] is None
    assert AuditEvent.objects.filter(action="service_provider_changed").count() == 1
    assert ServiceTimelineEntry.objects.filter(job=job, kind="provider").count() == 2


@pytest.mark.parametrize(
    "body",
    [
        {"provider_type": "in_house"},
        {"provider_type": "in_house", "technician_id": 999999},
        {"provider_type": "vendor", "vendor_id": 999999},
        {"provider_type": "vendor"},
        {"technician_id": 1},
        {"provider_type": "in_house", "technician_id": 1, "vendor_id": 1},
    ],
)
def test_bad_provider_input_is_400(
    body: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = make_job(locations, users, provider_type="", technician=None)
    assert patch(client_as(users["ba"]), job, **body).status_code == 400


def test_a_deactivated_vendor_or_a_website_admin_is_not_a_provider(
    users: dict[str, Any], locations: dict[str, Any], make_user: Any
) -> None:
    job = make_job(locations, users, provider_type="", technician=None)
    gone = Vendor.objects.create(name="Gone", is_active=False)
    ba = client_as(users["ba"])
    assert patch(ba, job, provider_type="vendor", vendor_id=gone.pk).status_code == 400
    web = make_user("website_admin")
    assert patch(ba, job, provider_type="in_house", technician_id=web.pk).status_code == 400


def test_the_provider_is_locked_while_the_device_is_out_or_vendor_money_is_paid(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    from sales.models import PaymentMethod

    vendor = Vendor.objects.create(name="FixIt")
    job = make_job(locations, users, provider_type="vendor", vendor=vendor)
    handoff = VendorHandoff.objects.create(job=job, vendor=vendor, sent_by=users["ba"])
    ba = client_as(users["ba"])
    to_house = {"provider_type": "in_house", "technician_id": users["ba"].pk, "provider_reason": "x"}
    r = patch(ba, job, **to_house)
    assert r.status_code == 409 and r.json()["code"] == "transition_blocked"
    VendorHandoff.objects.filter(pk=handoff.pk).update(received_back_at=timezone.now(), outcome="repaired")
    assert patch(ba, job, provider_type="vendor", vendor_id=vendor.pk).status_code == 200  # unchanged: fine
    _, number = next_number(Series.VENDOR_PAYMENT)
    payment = VendorPayment.objects.create(
        number=number,
        vendor=vendor,
        method=PaymentMethod.objects.get(code="cash"),
        amount=Decimal("10.00"),
        paid_by=users["ba"],
    )
    VendorPaymentAllocation.objects.create(payment=payment, handoff=handoff, amount=Decimal("10.00"))
    assert patch(ba, job, **to_house).status_code == 409


def test_the_provider_cannot_change_once_the_work_is_ready(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = at(make_job(locations, users), "ready")
    vendor = Vendor.objects.create(name="V")
    r = patch(client_as(users["ba"]), job, provider_type="vendor", vendor_id=vendor.pk)
    assert r.status_code == 409


# ---- the state machine: shape -----------------------------------------------------------------------------


@pytest.mark.parametrize(("frm", "to"), [p for p in itertools.product(ALL, ALL) if p not in ALLOWED])
def test_every_forbidden_move_is_refused_and_changes_nothing(
    frm: str, to: str, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = at(make_job(locations, users), frm)
    r = move(client_as(users["sa"]), job, to, reason="x")
    assert r.status_code == 409 and r.json()["code"] == "invalid_status_transition", (frm, to)
    job.refresh_from_db()
    assert job.status == frm and job.version == 1
    assert not ServiceTimelineEntry.objects.filter(job=job, kind="status").exists()
    assert not AuditEvent.objects.filter(action="service_job_status_changed").exists()


def test_the_state_machine_table_is_exactly_the_plan() -> None:
    assert set(state_machine.TRANSITIONS) == ALLOWED


@pytest.mark.parametrize(("frm", "to"), sorted(ALLOWED))
@pytest.mark.parametrize("role", ["fs", "cw", "wsa"])
def test_roles_outside_the_rule_are_refused_403(
    frm: str, to: str, role: str, users: dict[str, Any], locations: dict[str, Any], make_user: Any
) -> None:
    job = at(make_job(locations, users), frm)
    if role == "fs":
        client = as_role(users, locations, "fs")
        expect_forbidden = (frm, to) not in FRONT_STAFF_MOVES
    else:
        client = client_as(make_user("website_admin") if role == "wsa" else users[role])
        expect_forbidden = True
    r = move(client, job, to, reason="x")
    if expect_forbidden:
        assert r.status_code == 403, (frm, to, role, r.content)
        job.refresh_from_db()
        assert job.status == frm
    else:
        assert r.status_code != 403, (frm, to)


def test_a_stale_version_and_a_wrong_branch_are_refused(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = make_job(locations, users)
    ba = client_as(users["ba"])
    r = call(ba, "post", f"{JOBS}{job.pk}/transition/", {"target": "diagnosing", "version": 9})
    assert r.status_code == 409 and r.json()["code"] == "version_conflict"
    other = make_job(locations, users, branch="b", customer=make_customer("+233244100111"))
    assert move(ba, other, "diagnosing").status_code == 404


def test_bad_transition_bodies_are_400(users: dict[str, Any], locations: dict[str, Any]) -> None:
    job = make_job(locations, users)
    ba = client_as(users["ba"])
    bodies: tuple[dict[str, Any], ...] = (
        {},
        {"target": "flying", "version": 1},
        {"target": "diagnosing"},
        {"target": "diagnosing", "version": 0},
    )
    for body in bodies:
        assert call(ba, "post", f"{JOBS}{job.pk}/transition/", body).status_code == 400
    missing = call(ba, "post", f"{JOBS}999999/transition/", {"target": "diagnosing", "version": 1})
    assert missing.status_code == 404


def test_there_is_no_generic_status_patch(users: dict[str, Any], locations: dict[str, Any]) -> None:
    job = make_job(locations, users)
    patch(client_as(users["sa"]), job, status="collected")
    job.refresh_from_db()
    assert job.status == "received"


# ---- the state machine: each allowed move and its guards ---------------------------------------------------


def test_received_to_diagnosing_needs_a_provider(users: dict[str, Any], locations: dict[str, Any]) -> None:
    ba = client_as(users["ba"])
    bare = make_job(locations, users, provider_type="", technician=None)
    r = move(ba, bare, "diagnosing")
    assert r.status_code == 409 and r.json()["code"] == "transition_blocked"
    ok = make_job(locations, users, customer=make_customer("+233244100120"))
    body = move(ba, ok, "diagnosing").json()
    assert body["status"] == "diagnosing" and body["version"] == 2
    last = body["timeline"][-1]
    assert (last["kind"], last["from_status"], last["to_status"]) == ("status", "received", "diagnosing")
    event = AuditEvent.objects.get(action="service_job_status_changed")
    assert event.after_values is not None
    assert event.before_values == {"status": "received"} and event.after_values["status"] == "diagnosing"


def test_diagnosing_to_quoted_needs_an_issued_quote_with_lines(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    """Written through the quote endpoints (BSV1.4), the rows the guard reads."""
    ba = client_as(users["ba"])
    job = at(make_job(locations, users), "diagnosing")
    quotes = f"{JOBS}{job.pk}/quotes/"
    assert move(ba, job, "quoted").status_code == 409  # no quote at all
    assert call(ba, "post", quotes, {}).status_code == 201  # an empty draft
    assert move(ba, job, "quoted").status_code == 409  # a draft is not issued
    assert call(ba, "post", f"{quotes}1/issue/", {}).status_code == 400  # and cannot be issued without lines
    assert move(ba, job, "quoted").status_code == 409
    line = {"line_type": "labour", "description": "x", "quantity": 1, "unit_price": "1.00"}
    assert call(ba, "patch", f"{quotes}1/", {"lines": [line]}).status_code == 200
    assert call(ba, "post", f"{quotes}1/issue/", {}).status_code == 200
    assert move(ba, job, "quoted").json()["status"] == "quoted"


def test_quoted_to_approved_needs_a_recorded_approval(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    job = at(make_job(locations, users), "diagnosing")
    quotes = f"{JOBS}{job.pk}/quotes/"
    line = {"line_type": "labour", "description": "x", "quantity": 1, "unit_price": "10.00"}
    call(ba, "post", quotes, {"lines": [line]})
    call(ba, "post", f"{quotes}1/issue/", {})
    assert move(ba, job, "quoted").status_code == 200
    assert move(ba, job, "approved").status_code == 409  # issued, not approved
    ok = call(ba, "post", f"{quotes}1/approve/", {"approved_by_name": "Ama", "method": "phone"})
    assert ok.status_code == 200
    assert move(ba, job, "approved").json()["status"] == "approved"


def test_an_approval_after_the_quote_expired_does_not_count(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = at(make_job(locations, users), "quoted")
    today = timezone.localdate()
    make_quote(job, QuoteState.APPROVED, valid_until=today - timedelta(days=3), approved_at=timezone.now())
    r = move(client_as(users["ba"]), job, "approved")
    assert r.status_code == 409 and "expired" in r.json()["message"]


def test_a_superseded_quote_is_ignored_for_the_guards(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = at(make_job(locations, users), "quoted")
    make_quote(job, QuoteState.SUPERSEDED)
    make_quote(job, QuoteState.APPROVED, "700.00", approved_at=timezone.now())
    assert move(client_as(users["ba"]), job, "approved").status_code == 200


def test_declining_needs_a_reason_and_the_diagnostic_fee_decision(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    job = at(make_job(locations, users), "quoted")
    assert move(ba, job, "declined").status_code == 400
    assert move(ba, job, "declined", reason="Too dear").status_code == 400  # no fee decision
    assert (
        move(ba, job, "declined", reason="Too dear", payload={"diagnostic_fee": "maybe"}).status_code == 400
    )
    assert move(ba, job, "declined", reason="r", payload={"diagnostic_fee": "waived"}).status_code == 400
    assert move(ba, job, "declined", reason="r", payload={"diagnostic_fee": "charged"}).status_code == 409
    pay(job, "30.00", PaymentKind.PART_PAYMENT)
    assert move(ba, job, "declined", reason="r", payload={"diagnostic_fee": "charged"}).status_code == 200


def test_declining_with_a_waived_fee(users: dict[str, Any], locations: dict[str, Any]) -> None:
    job = at(make_job(locations, users), "quoted")
    payload = {"diagnostic_fee": "waived", "waiver_reason": "Goodwill"}
    r = move(client_as(users["ba"]), job, "declined", reason="r", payload=payload)
    assert r.status_code == 200 and r.json()["status"] == "declined"
    assert "Goodwill" not in json.dumps(r.json()["timeline"][-1]["data"])  # free text stays out of the data


def test_starting_in_house_work_needs_the_deposit_unless_an_admin_overrides(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    ServiceType.objects.filter(name="Repair").update(min_deposit_percent=Decimal("20.00"))
    job = at(make_job(locations, users), "approved")
    make_quote(job, QuoteState.APPROVED, "500.00")
    r = move(ba, job, "in_progress")
    assert r.status_code == 409 and "100.00" in r.json()["message"]
    assert (
        move(ba, job, "in_progress", payload={"override_deposit": True}).status_code == 400
    )  # needs a reason
    done = move(ba, job, "in_progress", reason="Regular customer", payload={"override_deposit": True})
    assert done.status_code == 200
    other = at(make_job(locations, users, customer=make_customer("+233244100121")), "approved")
    make_quote(other, QuoteState.APPROVED, "500.00")
    pay(other, "100.00")
    assert move(ba, other, "in_progress").status_code == 200


def test_a_vendor_job_cannot_be_started_in_house_and_vice_versa(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    vendor = Vendor.objects.create(name="FixIt")
    vjob = at(make_job(locations, users, provider_type="vendor", vendor=vendor), "approved")
    assert move(ba, vjob, "in_progress").status_code == 409
    ijob = at(make_job(locations, users, customer=make_customer("+233244100122")), "approved")
    assert move(ba, ijob, "at_vendor", payload={"expected_back_on": "2099-01-01"}).status_code == 409


def test_sending_to_a_vendor_creates_the_handoff(users: dict[str, Any], locations: dict[str, Any]) -> None:
    ba = client_as(users["ba"])
    vendor = Vendor.objects.create(name="FixIt")
    job = at(make_job(locations, users, provider_type="vendor", vendor=vendor), "approved")
    assert move(ba, job, "at_vendor").status_code == 400
    assert move(ba, job, "at_vendor", payload={"expected_back_on": "2001-01-01"}).status_code == 400
    assert move(ba, job, "at_vendor", payload={"expected_back_on": "soon"}).status_code == 400
    Vendor.objects.filter(pk=vendor.pk).update(is_active=False)
    assert move(ba, job, "at_vendor", payload={"expected_back_on": "2099-01-01"}).status_code == 409
    Vendor.objects.filter(pk=vendor.pk).update(is_active=True)
    r = move(ba, job, "at_vendor", payload={"expected_back_on": "2099-01-01"})
    assert r.status_code == 200 and r.json()["status"] == "at_vendor"
    handoff = VendorHandoff.objects.get(job=job)
    assert handoff.vendor_id == vendor.pk and str(handoff.expected_back_on) == "2099-01-01"
    assert handoff.sent_by_id == users["ba"].pk and handoff.received_back_at is None


@pytest.mark.parametrize("frm", ["in_progress", "at_vendor"])
def test_a_new_revision_is_needed_goes_back_to_quoted_with_a_reason(
    frm: str, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    job = at(make_job(locations, users), frm)
    assert move(ba, job, "quoted").status_code == 400
    assert move(ba, job, "quoted", reason="Cost went up").json()["status"] == "quoted"


def vendor_job_back(
    locations: dict[str, Any], users: dict[str, Any], *, back: bool, outcome: str, **kw: Any
) -> ServiceJob:
    vendor = Vendor.objects.create(name=f"V{uuid.uuid4().hex[:6]}")
    job = at(make_job(locations, users, provider_type="vendor", vendor=vendor, **kw), "at_vendor")
    VendorHandoff.objects.create(
        job=job,
        vendor=vendor,
        sent_by=users["ba"],
        received_back_at=timezone.now() if back else None,
        outcome=outcome,
    )
    return job


def test_ready_from_a_vendor_needs_the_device_back_and_an_outcome(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    out = vendor_job_back(locations, users, back=False, outcome="")
    assert move(ba, out, "ready").status_code == 409
    no_outcome = vendor_job_back(
        locations, users, back=True, outcome="", customer=make_customer("+233244100130")
    )
    assert move(ba, no_outcome, "ready").status_code == 409
    ok = vendor_job_back(
        locations, users, back=True, outcome="repaired", customer=make_customer("+233244100131")
    )
    assert move(ba, ok, "ready").json()["status"] == "ready"


def test_ready_stamps_the_time_and_the_warranty_days(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    default = at(make_job(locations, users), "in_progress")
    body = move(ba, default, "ready").json()
    assert body["ready_at"] is not None and body["warranty_days"] == 30  # the Repair type default
    custom = at(make_job(locations, users, customer=make_customer("+233244100132")), "in_progress")
    assert move(ba, custom, "ready", payload={"warranty_days": 90}).json()["warranty_days"] == 90
    bad = at(make_job(locations, users, customer=make_customer("+233244100133")), "in_progress")
    for value in (-1, 99999, "x", True):
        assert move(ba, bad, "ready", payload={"warranty_days": value}).status_code == 400


def test_unrepairable_needs_a_reason_and_for_a_vendor_job_the_device_back(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    mine = at(make_job(locations, users), "in_progress")
    assert move(ba, mine, "unrepairable").status_code == 400
    assert move(ba, mine, "unrepairable", reason="Board is dead").json()["status"] == "unrepairable"
    out = vendor_job_back(locations, users, back=False, outcome="", customer=make_customer("+233244100135"))
    assert move(ba, out, "unrepairable", reason="r").status_code == 409
    back = vendor_job_back(
        locations, users, back=True, outcome="unrepairable", customer=make_customer("+233244100134")
    )
    assert move(ba, back, "unrepairable", reason="r").status_code == 200


def ready_job(
    locations: dict[str, Any], users: dict[str, Any], total: str = "500.00", **kw: Any
) -> ServiceJob:
    job = at(make_job(locations, users, **kw), "ready")
    make_quote(job, QuoteState.APPROVED, total)
    ServiceJob.objects.filter(pk=job.pk).update(ready_at=timezone.now(), warranty_days=30)
    job.refresh_from_db()
    return job


def test_collection_needs_the_collector_and_a_zero_balance(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    fs = as_role(users, locations, "fs")
    job = ready_job(locations, users)
    assert move(fs, job, "collected").status_code == 400  # collector name
    r = move(fs, job, "collected", payload={"collector_name": "Kofi"})
    assert r.status_code == 409 and "500.00" in r.json()["message"]
    pay(job, "500.00", PaymentKind.FINAL_PAYMENT)
    body = move(fs, job, "collected", payload={"collector_name": "Kofi"}).json()
    assert body["status"] == "collected" and body["collector_name"] == "Kofi" and body["balance"] == "0.00"
    expected = timezone.localdate() + timedelta(days=30)
    assert body["warranty_expires_on"] == expected.isoformat() and body["collected_at"] is not None


def test_only_an_admin_with_a_reason_may_override_the_balance(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = ready_job(locations, users)
    payload = {"collector_name": "Kofi", "override_balance": True}
    fs = as_role(users, locations, "fs")
    assert move(fs, job, "collected", reason="Trust me", payload=payload).status_code == 403
    ba = client_as(users["ba"])
    assert move(ba, job, "collected", payload=payload).status_code == 400  # no reason
    assert move(ba, job, "collected", reason="Owner approved", payload=payload).status_code == 200


def test_cancelling_needs_a_reason_returned_parts_and_a_decision_about_money(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    from inventory.models import Item

    ba = client_as(users["ba"])
    job = at(make_job(locations, users), "in_progress")
    assert move(ba, job, "cancelled").status_code == 400
    item = Item.objects.create(sku="CX-1", name="Part", category=factories.category("Laptop"))
    part = ServiceJobPart.objects.create(
        job=job,
        item=item,
        location=locations["a"],
        quantity=2,
        unit_cost=Decimal("5.0000"),
        issued_by=users["ba"],
    )
    r = move(ba, job, "cancelled", reason="Customer left")
    assert r.status_code == 409 and "parts" in r.json()["message"]
    ServiceJobPart.objects.filter(pk=part.pk).update(returned_quantity=2)
    pay(job, "100.00")
    assert move(ba, job, "cancelled", reason="x").status_code == 409  # money paid: decide
    assert move(ba, job, "cancelled", reason="x", payload={"deposit_decision": "refunded"}).status_code == 409
    assert move(ba, job, "cancelled", reason="x", payload={"deposit_decision": "keep"}).status_code == 400
    ok = move(ba, job, "cancelled", reason="Deposit kept as agreed", payload={"deposit_decision": "retained"})
    assert ok.status_code == 200 and ok.json()["status"] == "cancelled"


def test_a_written_off_part_does_not_block_cancelling(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    from inventory.models import Item

    job = at(make_job(locations, users), "in_progress")
    item = Item.objects.create(sku="CX-2", name="Part", category=factories.category("Laptop"))
    ServiceJobPart.objects.create(
        job=job,
        item=item,
        location=locations["a"],
        quantity=1,
        unit_cost=Decimal("5.0000"),
        issued_by=users["ba"],
        written_off_reason="Damaged in repair",
    )
    assert move(client_as(users["ba"]), job, "cancelled", reason="r").status_code == 200


def test_refunded_money_lets_the_cancel_through(users: dict[str, Any], locations: dict[str, Any]) -> None:
    job = at(make_job(locations, users), "approved")
    pay(job, "100.00")
    pay(job, "100.00", PaymentKind.REFUND, reason="Cancelled")
    r = move(client_as(users["ba"]), job, "cancelled", reason="r", payload={"deposit_decision": "refunded"})
    assert r.status_code == 200


def test_cancelling_is_blocked_while_the_device_is_at_a_vendor(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    out = vendor_job_back(locations, users, back=False, outcome="")
    assert move(client_as(users["ba"]), out, "cancelled", reason="r").status_code == 409


def test_every_open_state_can_be_cancelled(users: dict[str, Any], locations: dict[str, Any]) -> None:
    ba = client_as(users["ba"])
    for i, status in enumerate(["received", "diagnosing", "quoted", "approved", "in_progress", "ready"]):
        job = at(make_job(locations, users, customer=make_customer(f"+2332441009{i}0")), status)
        assert move(ba, job, "cancelled", reason="r").status_code == 200, status


def test_abandoning_needs_the_waiting_period_and_contact_notes(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    job = ready_job(locations, users)
    assert move(ba, job, "abandoned").status_code == 400
    r = move(ba, job, "abandoned", payload={"contact_notes": "Called 3 times"})
    assert r.status_code == 409 and "90 days" in r.json()["message"]
    ServiceJob.objects.filter(pk=job.pk).update(ready_at=timezone.now() - timedelta(days=91))
    assert move(ba, job, "abandoned", payload={"contact_notes": "Called 3 times"}).status_code == 200


def test_the_waiting_period_follows_the_setting(users: dict[str, Any], locations: dict[str, Any]) -> None:
    call(client_as(users["sa"]), "patch", "/api/v1/service-settings/", {"abandoned_days": 10})
    job = ready_job(locations, users)
    ServiceJob.objects.filter(pk=job.pk).update(ready_at=timezone.now() - timedelta(days=11))
    assert move(client_as(users["ba"]), job, "abandoned", payload={"contact_notes": "x"}).status_code == 200


@pytest.mark.parametrize("status", ["collected", "declined", "cancelled", "abandoned", "unrepairable"])
def test_nothing_leaves_a_closed_state(status: str, users: dict[str, Any], locations: dict[str, Any]) -> None:
    job = at(make_job(locations, users), status)
    for target in ALL:
        assert move(client_as(users["sa"]), job, target, reason="x").status_code == 409


# ---- idempotency and concurrency -------------------------------------------------------------------------


def test_a_retried_transition_moves_once(users: dict[str, Any], locations: dict[str, Any]) -> None:
    job = make_job(locations, users)
    ba, key = client_as(users["ba"]), uuid.uuid4()
    body = {"target": "diagnosing", "version": 1}
    a = call(ba, "post", f"{JOBS}{job.pk}/transition/", body, key=key)
    b = call(ba, "post", f"{JOBS}{job.pk}/transition/", body, key=key)
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert ServiceTimelineEntry.objects.filter(job=job, kind="status").count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_clerks_on_the_same_version_exactly_one_wins(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = make_job(locations, users)
    barrier = Barrier(2)

    def go(_: int) -> str:
        try:
            barrier.wait()
            state_machine.transition_job(None, users["ba"], None, job.pk, target="diagnosing", version=1)
            return "ok"
        except ApiError as exc:
            return exc.code
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(go, range(2)))
    assert results == ["ok", "version_conflict"]
    job.refresh_from_db()
    assert job.status == "diagnosing" and job.version == 2
    assert ServiceTimelineEntry.objects.filter(job=job, kind="status").count() == 1


def test_a_failed_guard_leaves_no_partial_rows(users: dict[str, Any], locations: dict[str, Any]) -> None:
    vendor = Vendor.objects.create(name="Inactive", is_active=False)
    job = at(make_job(locations, users, provider_type="vendor", vendor=vendor), "approved")
    move(client_as(users["ba"]), job, "at_vendor", payload={"expected_back_on": "2099-01-01"})
    job.refresh_from_db()
    assert job.status == "approved" and job.version == 1
    assert not VendorHandoff.objects.filter(job=job).exists()
    assert not ServiceTimelineEntry.objects.filter(job=job, kind="status").exists()


def test_money_derives_from_the_ledger_with_reversals(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    from services import money

    job = make_job(locations, users)
    make_quote(job, QuoteState.APPROVED, "300.00")
    first = pay(job, "100.00")
    pay(job, "50.00", PaymentKind.PART_PAYMENT)
    pay(job, "20.00", PaymentKind.REFUND, reason="Overpaid")
    assert money.net_paid(job) == Decimal("130.00") and money.balance(job) == Decimal("170.00")
    pay(job, "100.00", PaymentKind.DEPOSIT, reversed_of=first, reason="Wrong job")
    assert money.net_paid(job) == Decimal("30.00") and money.charge(job) == Decimal("300.00")

"""BSV1.7 (CR16): services permissions, role-gated cost and margin, the job's audit trail, a leak test on
every services endpoint and a permission matrix with wrong-branch cases.

Expected role sets are written from docs/SERVICES_MODULE_PLAN.md section 6 and docs/design/PERMISSION_TABLE.md
section D (rows V1 to V9), not read from the code under test."""

from decimal import Decimal
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditEvent
from inventory.models import Item, ItemCost, ItemStatus
from services import money
from services.models import (
    JobStatus,
    QuoteState,
    ServiceJob,
    ServiceJobCost,
    ServiceJobPart,
    ServiceQuote,
    ServiceQuoteLine,
    Vendor,
    VendorHandoff,
)
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock
from tests.test_bsv1_2_customers import as_role
from tests.test_bsv1_3_jobs import JOBS, at, link, make_customer, make_job

pytestmark = pytest.mark.django_db
SECRETS = ("123.45", "77.77", "80.00", "160.00", "361.22", "638.78")  # the cost figures built below
COST_WORDS = ("cost", "margin", "agreed_fee", "vendor_fee", "average")


@pytest.fixture
def world(users: dict[str, Any], locations: dict[str, Any], make_user: Any) -> dict[str, Any]:
    """A job at branch A with an approved quote of 1000.00, two parts at 80.00 (cost 160.00), a vendor fee of
    123.45 and a courier cost of 77.77: total cost 361.22, margin 638.78."""
    customer = make_customer()
    link(customer, locations["a"])
    job = at(make_job(locations, users, customer=customer), JobStatus.IN_PROGRESS)
    quote = ServiceQuote.objects.create(
        job=job,
        revision=1,
        state=QuoteState.APPROVED,
        subtotal=Decimal("1000.00"),
        total=Decimal("1000.00"),
        created_by=users["ba"],
        approved_at=job.created_at,
    )
    ServiceQuoteLine.objects.create(
        quote=quote,
        line_type="labour",
        description="Repair",
        quantity=1,
        unit_price=Decimal("1000.00"),
        line_total=Decimal("1000.00"),
    )
    item = Item.objects.create(
        sku="PART-W", name="Board", category=factories.category("Parts"), status=ItemStatus.ACTIVE
    )
    stock(locations["a"], item, 10, "80.0000")
    ServiceJobPart.objects.create(
        job=job,
        item=item,
        location=locations["a"],
        quantity=2,
        unit_cost=Decimal("80.0000"),
        issued_by=users["ba"],
    )
    vendor = Vendor.objects.create(name="Fix-It Ltd")
    VendorHandoff.objects.create(
        job=job,
        vendor=vendor,
        sent_by=users["ba"],
        agreed_fee=Decimal("123.45"),
        fee_status="agreed",
        received_back_at=timezone.now(),
        outcome="repaired",
    )
    ServiceJobCost.objects.create(
        job=job, description="Courier", amount=Decimal("77.77"), recorded_by=users["ba"]
    )
    return {
        "job": job,
        "customer": customer,
        "item": item,
        "wsa": make_user("website_admin"),
        "ba_b": make_user("branch_admin", "b"),
        "users": users,
        "loc": locations,
    }


def detail(client: APIClient, job: ServiceJob) -> dict[str, Any]:
    r = call(client, "get", f"{JOBS}{job.pk}/")
    assert r.status_code == 200, r.content
    return dict(r.json())


# ---- the cost block ---------------------------------------------------------------------------------------


def test_the_money_functions_add_up_by_hand(world: dict[str, Any]) -> None:
    summary = money.cost_summary(world["job"])
    assert summary == {
        "parts_cost": Decimal("160.00"),
        "vendor_fee": Decimal("123.45"),
        "other_costs": Decimal("77.77"),
        "total_cost": Decimal("361.22"),
        "margin": Decimal("638.78"),
    }


def test_returned_and_written_off_and_waived_amounts_follow_the_rules(world: dict[str, Any]) -> None:
    job = world["job"]
    ServiceJobPart.objects.filter(job=job).update(returned_quantity=1)  # one of two came back
    VendorHandoff.objects.filter(job=job).update(fee_status="waived")  # a waived fee costs nothing
    summary = money.cost_summary(job)
    assert summary["parts_cost"] == Decimal("80.00") and summary["vendor_fee"] == Decimal("0.00")
    assert summary["total_cost"] == Decimal("157.77") and summary["margin"] == Decimal("842.23")
    ServiceJobPart.objects.filter(job=job).update(written_off_reason="Fitted and failed")
    assert money.cost_summary(job)["parts_cost"] == Decimal("80.00")  # the unreturned remainder stays a cost


def test_a_job_with_no_cost_rows_has_zero_cost_and_margin_equals_the_charge(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = at(make_job(locations, users), "in_progress")
    assert money.cost_summary(job)["total_cost"] == Decimal("0.00")
    assert money.cost_summary(job)["margin"] == Decimal("0.00")  # no approved quote, no charge


def test_a_free_job_shows_a_negative_margin(world: dict[str, Any]) -> None:
    ServiceQuote.objects.filter(job=world["job"]).update(
        total=Decimal("0.00"), no_charge=True, reason="Warranty"
    )
    assert money.cost_summary(world["job"])["margin"] == Decimal("-361.22")


@pytest.mark.parametrize("role", ["sa", "wa"])
def test_super_admin_and_warehouse_admin_see_every_cost_figure(
    role: str, world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    body = detail(as_role(users, locations, role), world["job"])
    assert body["cost"] == {
        "parts_cost": "160.00",
        "vendor_fee": "123.45",
        "other_costs": "77.77",
        "total_cost": "361.22",
        "margin": "638.78",
    }


def test_branch_admin_sees_own_branch_cost_without_the_job_cost_lines(
    world: dict[str, Any], users: dict[str, Any]
) -> None:
    body = detail(client_as(users["ba"]), world["job"])
    assert body["cost"] == {
        "parts_cost": "160.00",
        "vendor_fee": "123.45",
        "total_cost": "361.22",
        "margin": "638.78",
    }
    assert "other_costs" not in body["cost"] and "77.77" not in str(body["cost"])


def test_front_staff_get_no_cost_key_at_all(
    world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    body = detail(as_role(users, locations, "fs"), world["job"])
    assert "cost" not in body
    assert not any(word in str(body).lower() for word in ("margin", "agreed_fee", "vendor_fee"))


def test_another_branchs_admin_cannot_reach_the_job_or_its_cost(world: dict[str, Any]) -> None:
    other = client_as(world["ba_b"])
    assert call(other, "get", f"{JOBS}{world['job'].pk}/").status_code == 404


def test_the_job_list_never_carries_cost_for_anyone(
    world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    for role in ("sa", "wa", "ba", "fs"):
        r = call(as_role(users, locations, role), "get", JOBS)
        assert r.status_code == 200 and "cost" not in r.json()["results"][0], role
        assert not any(secret in r.text for secret in SECRETS), role


def test_the_cost_block_follows_the_ledgers_live(world: dict[str, Any], users: dict[str, Any]) -> None:
    ba = client_as(users["ba"])
    ServiceJobPart.objects.filter(job=world["job"]).update(returned_quantity=2)
    assert detail(ba, world["job"])["cost"]["parts_cost"] == "0.00"
    ItemCost.objects.filter(item=world["item"]).update(average_cost=Decimal("999.0000"))
    assert (
        detail(ba, world["job"])["cost"]["parts_cost"] == "0.00"
    )  # the snapshot on the part, not today's cost


# ---- the audit trail of a job -----------------------------------------------------------------------------


def make_events(world: dict[str, Any]) -> None:
    ba = client_as(world["users"]["ba"])
    call(ba, "patch", f"{JOBS}{world['job'].pk}/", {"version": 1, "diagnosis": "Dead board"})
    call(ba, "post", f"{JOBS}{world['job'].pk}/parts/", {"item_id": world["item"].pk, "quantity": 1})


@pytest.mark.parametrize("role", ["sa", "wa", "ba"])
def test_admins_read_a_jobs_audit_trail_metadata_only(
    role: str, world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    make_events(world)
    r = call(as_role(users, locations, role), "get", f"{JOBS}{world['job'].pk}/events/")
    assert r.status_code == 200, r.content
    rows = r.json()["results"]
    actions = [row["action"] for row in rows]
    assert "service_job_updated" in actions and "service_part_issued" in actions and "stock_posted" in actions
    assert rows[0]["occurred_at"] >= rows[-1]["occurred_at"]  # newest first
    for row in rows:
        assert set(row) >= {"id", "occurred_at", "user_login_id", "user_role", "action", "target_ref"}
        assert "before_values" not in row and "after_values" not in row
    assert not any(secret in r.text for secret in SECRETS)


def test_front_staff_central_and_website_admin_get_403_on_the_trail(
    world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    url = f"{JOBS}{world['job'].pk}/events/"
    assert call(as_role(users, locations, "fs"), "get", url).status_code == 403
    assert call(client_as(users["cw"]), "get", url).status_code == 403
    assert call(client_as(world["wsa"]), "get", url).status_code == 403
    assert call(APIClient(), "get", url).status_code in (401, 403)


def test_the_trail_of_a_job_in_another_branch_is_404_and_unrelated_events_are_not_listed(
    world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    make_events(world)
    assert call(client_as(world["ba_b"]), "get", f"{JOBS}{world['job'].pk}/events/").status_code == 404
    other = at(make_job(locations, users, customer=make_customer("+233244100321")), "in_progress")
    r = call(client_as(users["ba"]), "get", f"{JOBS}{other.pk}/events/")
    assert r.status_code == 200 and r.json()["results"] == []
    assert AuditEvent.objects.filter(action="service_part_issued").exists()  # the first job's events exist


def test_the_trail_includes_quote_events_of_this_job_only(
    world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    diag = at(make_job(locations, users, customer=make_customer("+233244100322")), "diagnosing")
    line = {"line_type": "labour", "description": "x", "quantity": 1, "unit_price": "10.00"}
    call(ba, "post", f"{JOBS}{diag.pk}/quotes/", {"lines": [line]})
    call(ba, "post", f"{JOBS}{diag.pk}/quotes/1/issue/", {})
    mine = [r["action"] for r in call(ba, "get", f"{JOBS}{diag.pk}/events/").json()["results"]]
    assert "service_quote_issued" in mine and "service_quote_drafted" in mine
    theirs = [r["action"] for r in call(ba, "get", f"{JOBS}{world['job'].pk}/events/").json()["results"]]
    assert "service_quote_issued" not in theirs


def test_the_trail_is_paginated(world: dict[str, Any], users: dict[str, Any]) -> None:
    ba = client_as(users["ba"])
    for _ in range(3):
        call(ba, "post", f"{JOBS}{world['job'].pk}/parts/", {"item_id": world["item"].pk, "quantity": 1})
    r = call(ba, "get", f"{JOBS}{world['job'].pk}/events/", {"page_size": 2})
    body = r.json()
    assert len(body["results"]) == 2 and body["count"] >= 6 and body["next"] is not None


# ---- the leak test: every services endpoint, every role ---------------------------------------------------

READ_NAMES = {
    "service-settings",
    "service-customers",
    "service-customer",
    "service-types",
    "service-type",
    "service-jobs",
    "service-job",
    "service-quotes",
    "service-quote",
    "service-parts",
    "service-job-events",
    "service-payments",  # BSV1.5: the ledger (GET) and recording a payment (POST)
    "service-payment-receipt",  # BSV1.5: PDF, checked for cost words in tests/test_bsv1_5_payments.py
    "service-job-intake-receipt",  # BSV1.5: PDF, same
}
WRITE_NAMES = {
    "service-payment-reverse",
    "service-job-transition",
    "service-quote-issue",
    "service-quote-approve",
    "service-quote-decline",
    "service-part-return",
    "service-part-write-off",
}


def test_every_services_route_is_covered_by_the_leak_test() -> None:
    """A new services route cannot slip in without a leak case: its URL name must be listed above."""
    from services.urls import urlpatterns

    names = {p.name for p in urlpatterns}
    assert names == READ_NAMES | WRITE_NAMES, names ^ (READ_NAMES | WRITE_NAMES)


def reads(world: dict[str, Any]) -> list[str]:
    job, cust = world["job"], world["customer"]
    return [
        "/api/v1/service-settings/",
        "/api/v1/service-customers/",
        f"/api/v1/service-customers/{cust.pk}/",
        "/api/v1/service-types/",
        f"/api/v1/service-types/{job.service_type_id}/",
        JOBS,
        f"{JOBS}?search=Dell",
        f"{JOBS}{job.pk}/",
        f"{JOBS}{job.pk}/quotes/",
        f"{JOBS}{job.pk}/quotes/1/",
        f"{JOBS}{job.pk}/parts/",
        f"{JOBS}{job.pk}/events/",
        f"{JOBS}{job.pk}/payments/",
    ]


@pytest.mark.parametrize("role", ["fs", "ba", "wa", "sa"])
def test_no_cost_leaks_through_any_services_read(
    role: str, world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = as_role(users, locations, role)
    for url in reads(world):
        r = call(client, "get", url)
        assert r.status_code in (200, 403), (role, url, r.status_code)
        text = r.text
        assert "average_cost" not in text and "unit_cost_snapshot" not in text, (role, url)
        if role == "sa" or role == "wa":
            continue
        if role == "ba":
            assert "77.77" not in text and "other_costs" not in text, (role, url)
            continue
        assert not any(word in text.lower() for word in COST_WORDS), (role, url)
        assert not any(secret in text for secret in SECRETS), (role, url)


@pytest.mark.parametrize("role", ["fs", "ba"])
def test_no_cost_leaks_through_any_services_write(
    role: str, world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    """Every write answers with a job, quote or part body: none may carry what the role must not see."""
    client = as_role(users, locations, role)
    job = world["job"]
    results: list[Any] = []
    line = {"line_type": "labour", "description": "Fix", "quantity": 1, "unit_price": "10.00"}
    results.append(call(client, "patch", f"{JOBS}{job.pk}/", {"version": job.version, "diagnosis": "x"}))
    results.append(
        call(client, "post", f"{JOBS}{job.pk}/parts/", {"item_id": world["item"].pk, "quantity": 1})
    )
    part_id = ServiceJobPart.objects.filter(job=job).order_by("-id").first().pk  # type: ignore[union-attr]
    results.append(call(client, "post", f"{JOBS}{job.pk}/parts/{part_id}/return/", {"quantity": 1}))
    if role == "ba":
        results.append(call(client, "post", f"{JOBS}{job.pk}/parts/{part_id}/write-off/", {"reason": "x"}))
    paid = call(
        client,
        "post",
        f"{JOBS}{job.pk}/payments/",
        {"kind": "deposit", "payment_method": "cash", "amount": "5.00"},
    )
    results.append(paid)
    if paid.status_code == 201:
        results.append(
            call(client, "post", f"{JOBS}{job.pk}/payments/{paid.json()['id']}/reverse/", {"reason": "x"})
        )
    job.refresh_from_db()
    results.append(
        call(client, "post", f"{JOBS}{job.pk}/transition/", {"target": "ready", "version": job.version})
    )
    new = at(make_job(locations, users, customer=make_customer("+233244100323")), "diagnosing")
    results.append(call(client, "post", f"{JOBS}{new.pk}/quotes/", {"lines": [line]}))
    results.append(call(client, "post", f"{JOBS}{new.pk}/quotes/1/issue/", {}))
    at(new, "quoted")
    results.append(
        call(
            client, "post", f"{JOBS}{new.pk}/quotes/1/approve/", {"approved_by_name": "A", "method": "phone"}
        )
    )
    for r in results:
        assert r.status_code < 500
        text = r.text
        if role == "ba":
            assert "77.77" not in text and "other_costs" not in text and "average_cost" not in text, r.content
        else:
            assert not any(word in text.lower() for word in COST_WORDS), r.content
            assert not any(secret in text for secret in SECRETS), r.content


def test_a_validation_error_on_a_cost_endpoint_never_echoes_cost(
    world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    fs = as_role(users, locations, "fs")
    r = call(fs, "post", f"{JOBS}{world['job'].pk}/parts/", {"item_id": world["item"].pk, "quantity": 9999})
    assert r.status_code == 409
    assert not any(word in r.text.lower() for word in ("unit_cost", "average", "margin"))


# ---- the permission matrix: every services operation, every role, wrong branch ----------------------------

SA, WA, BA, FS = "sa", "wa", "ba", "fs"
ANY = {SA, WA, BA, FS}


def _quote_ready(w: dict[str, Any], state: str, job_status: str, *, keep: bool = True) -> ServiceJob:
    job = w["job"]
    ServiceQuoteLine.objects.filter(quote__job=job).delete()
    ServiceQuote.objects.filter(job=job).delete()
    ServiceJob.objects.filter(pk=job.pk).update(status=job_status)
    if not keep:  # a job with no quote at all
        job.refresh_from_db()
        return job
    quote = ServiceQuote.objects.create(
        job=job,
        revision=1,
        state=state,
        total=Decimal("100.00"),
        subtotal=Decimal("100.00"),
        created_by=w["users"]["ba"],
    )
    ServiceQuoteLine.objects.create(
        quote=quote,
        line_type="labour",
        description="x",
        quantity=1,
        unit_price=Decimal("100.00"),
        line_total=Decimal("100.00"),
    )
    job.refresh_from_db()
    return job


def _part(w: dict[str, Any]) -> ServiceJobPart:
    return ServiceJobPart.objects.filter(job=w["job"]).first()  # type: ignore[return-value]


# name -> (method, allowed roles, builder(world) -> (url, body))
MATRIX: dict[str, tuple[str, set[str], Any]] = {
    "settings read": ("get", ANY, lambda w: ("/api/v1/service-settings/", None)),
    "settings change": ("patch", {SA}, lambda w: ("/api/v1/service-settings/", {"quote_validity_days": 20})),
    "customers list": ("get", ANY, lambda w: ("/api/v1/service-customers/", None)),
    "customer read": ("get", ANY, lambda w: (f"/api/v1/service-customers/{w['customer'].pk}/", None)),
    "customer edit": (
        "patch",
        ANY,
        lambda w: (f"/api/v1/service-customers/{w['customer'].pk}/", {"notes": "n"}),
    ),
    "types list": ("get", ANY, lambda w: ("/api/v1/service-types/", None)),
    "type create": ("post", {SA, WA}, lambda w: ("/api/v1/service-types/", {"name": "Matrix type"})),
    "jobs list": ("get", ANY, lambda w: (JOBS, None)),
    "job read": ("get", ANY, lambda w: (f"{JOBS}{w['job'].pk}/", None)),
    "job edit": (
        "patch",
        ANY,
        lambda w: (f"{JOBS}{w['job'].pk}/", {"version": w["job"].version, "diagnosis": "d"}),
    ),
    "job assign provider": (
        "patch",
        {SA, WA, BA},
        lambda w: (
            f"{JOBS}{w['job'].pk}/",
            {
                "version": w["job"].version,
                "provider_type": "in_house",
                "technician_id": w["users"]["wa"].pk,
                "provider_reason": "swap",
            },
        ),
    ),
    "job transition": (
        "post",
        ANY,
        lambda w: (
            f"{JOBS}{w['job'].pk}/transition/",
            {"target": "quoted", "version": w["job"].version, "reason": "The price changed"},
        ),
    ),
    "quotes list": (
        "get",
        ANY,
        lambda w: (f"{JOBS}{_quote_ready(w, 'draft', 'diagnosing').pk}/quotes/", None),
    ),
    "quote create": (
        "post",
        ANY,
        lambda w: (
            f"{JOBS}{_quote_ready(w, 'draft', 'diagnosing', keep=False).pk}/quotes/",
            {"lines": [{"line_type": "labour", "description": "x", "quantity": 1, "unit_price": "5.00"}]},
        ),
    ),
    "quote read": (
        "get",
        ANY,
        lambda w: (f"{JOBS}{_quote_ready(w, 'draft', 'diagnosing').pk}/quotes/1/", None),
    ),
    "quote edit": (
        "patch",
        ANY,
        lambda w: (f"{JOBS}{_quote_ready(w, 'draft', 'diagnosing').pk}/quotes/1/", {"reason": "r"}),
    ),
    "quote issue": (
        "post",
        ANY,
        lambda w: (f"{JOBS}{_quote_ready(w, 'draft', 'diagnosing').pk}/quotes/1/issue/", {}),
    ),
    "quote approve": (
        "post",
        ANY,
        lambda w: (
            f"{JOBS}{_quote_ready(w, 'issued', 'quoted').pk}/quotes/1/approve/",
            {"approved_by_name": "A", "method": "phone"},
        ),
    ),
    "quote decline": (
        "post",
        ANY,
        lambda w: (f"{JOBS}{_quote_ready(w, 'issued', 'quoted').pk}/quotes/1/decline/", {"reason": "r"}),
    ),
    "parts list": ("get", ANY, lambda w: (f"{JOBS}{w['job'].pk}/parts/", None)),
    "part issue": (
        "post",
        ANY,
        lambda w: (f"{JOBS}{w['job'].pk}/parts/", {"item_id": w["item"].pk, "quantity": 1}),
    ),
    "part return": (
        "post",
        ANY,
        lambda w: (f"{JOBS}{w['job'].pk}/parts/{_part(w).pk}/return/", {"quantity": 1}),
    ),
    "part write-off": (
        "post",
        {SA, WA, BA},
        lambda w: (f"{JOBS}{w['job'].pk}/parts/{_part(w).pk}/write-off/", {"reason": "r"}),
    ),
    "job events": ("get", {SA, WA, BA}, lambda w: (f"{JOBS}{w['job'].pk}/events/", None)),
}
# Job-bound operations: Branch Admin or Front Staff of ANOTHER branch must get 404 (record invisible).
JOB_BOUND = {
    n
    for n, (_m, _a, build) in MATRIX.items()
    if n
    not in {
        "settings read",
        "settings change",
        "customers list",
        "customer read",
        "customer edit",
        "types list",
        "type create",
        "jobs list",
    }
}
CASES = [(name, role) for name in MATRIX for role in ("sa", "wa", "ba", "fs", "cw", "wsa")]


def client_for(
    role: str, world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> APIClient:
    if role == "wsa":
        return client_as(world["wsa"])
    return as_role(users, locations, role)


@pytest.mark.parametrize(("name", "role"), CASES, ids=[f"{n} | {r}" for n, r in CASES])
def test_services_operation_per_role(
    name: str, role: str, world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    method, allowed, build = MATRIX[name]
    url, body = build(world)
    client = client_for(role, world, users, locations)
    r = call(client, method, url, body)
    assert r.status_code < 500, (name, role, r.content)
    if role in allowed:
        assert 200 <= r.status_code < 300, (name, role, r.status_code, r.content)
    else:
        assert r.status_code == 403 and r.json()["code"] == "permission_denied", (name, role, r.content)


@pytest.mark.parametrize("name", sorted(JOB_BOUND))
@pytest.mark.parametrize("who", ["ba_b", "fs_b"])
def test_a_job_of_another_branch_is_invisible_to_branch_staff(
    name: str, who: str, world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    method, allowed, build = MATRIX[name]
    url, body = build(world)
    if who == "ba_b":
        client = client_as(world["ba_b"])
        if BA not in allowed:
            pytest.skip("Branch Admin is refused by role first")
    else:
        client = as_role(users, locations, "fs", "b")  # Front Staff working at branch B
        if FS not in allowed:
            pytest.skip("Front Staff is refused by role first")
    r = call(client, method, url, body)
    assert r.status_code == 404, (name, who, r.status_code, r.content)
    # and nothing changed in branch A's job
    assert ServiceJob.objects.get(pk=world["job"].pk).location_id == locations["a"].pk


@pytest.mark.parametrize("name", sorted(MATRIX))
def test_anonymous_callers_get_401_or_403(name: str, world: dict[str, Any]) -> None:
    method, _allowed, build = MATRIX[name]
    url, body = build(world)
    r = call(APIClient(), method, url, body, key=False if method == "get" else None)
    assert r.status_code in (401, 403), (name, r.status_code)

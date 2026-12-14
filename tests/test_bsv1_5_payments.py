"""BSV1.5 (CR16): the customer payments ledger, deposit rules, refunds by role, idempotency, PDF receipts.

Written from docs/SERVICES_MODULE_PLAN.md sections 3.9, 5.4, 5.9 and 13 (scenario 8) and the build
decisions in tasks.md OQ-BSV1-7, not from the code under test."""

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
from services import money
from services.models import (
    JobStatus,
    QuoteState,
    ServiceCounter,
    ServiceJob,
    ServiceJobPart,
    ServicePayment,
    ServiceTimelineEntry,
    Vendor,
    VendorHandoff,
)
from tests.api import call, client_as
from tests.test_bsv1_2_customers import as_role
from tests.test_bsv1_3_jobs import JOBS, at, make_customer, make_job, make_quote, move

pytestmark = pytest.mark.django_db


def pay_url(job: ServiceJob, tail: str = "") -> str:
    return f"{JOBS}{job.pk}/payments/{tail}"


def body(kind: str = "deposit", amount: str = "100.00", **over: Any) -> dict[str, Any]:
    return {"kind": kind, "payment_method": "cash", "amount": amount, **over}


def record(
    client: APIClient, job: ServiceJob, kind: str = "deposit", amount: str = "100.00", **over: Any
) -> Any:
    return call(client, "post", pay_url(job), body(kind, amount, **over))


def reverse(client: APIClient, job: ServiceJob, payment_id: int, reason: str = "Entered in error") -> Any:
    return call(client, "post", pay_url(job, f"{payment_id}/reverse/"), {"reason": reason})


@pytest.fixture
def job(users: dict[str, Any], locations: dict[str, Any]) -> ServiceJob:
    """A job at branch A, approved, quote total 1000.00, no work started."""
    made = at(make_job(locations, users), JobStatus.APPROVED)
    make_quote(made, QuoteState.APPROVED, "1000.00")
    return made


@pytest.fixture
def ba(users: dict[str, Any]) -> APIClient:
    return client_as(users["ba"])


def paid(job: ServiceJob) -> Decimal:
    return money.net_paid(job)


# ---- permissions and scope ---------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["sa", "wa", "ba", "fs"])
def test_every_services_role_records_a_payment_in_scope(
    role: str, users: dict[str, Any], locations: dict[str, Any], job: ServiceJob
) -> None:
    r = record(as_role(users, locations, role), job)
    assert r.status_code == 201, r.content
    data = r.json()
    assert data["receipt_number"] == "SR-0001" and data["entry"] == "payment"
    assert data["summary"] == {
        "charge": "1000.00",
        "paid_total": "100.00",
        "balance": "900.00",
        "deposit_required": "0.00",
    }
    assert data["received_by_name"] == users[role].full_name


def test_roles_without_services_are_refused_and_nothing_is_written(
    users: dict[str, Any], job: ServiceJob, make_user: Any
) -> None:
    for client in (client_as(users["cw"]), client_as(make_user("website_admin"))):
        assert call(client, "get", pay_url(job)).status_code == 403
        assert record(client, job).status_code == 403
        assert reverse(client, job, 1).status_code == 403
        assert call(client, "get", pay_url(job, "1/receipt/")).status_code == 403
        assert call(client, "get", f"{JOBS}{job.pk}/intake-receipt/").status_code == 403
    assert not ServicePayment.objects.exists()


def test_a_job_in_another_branch_is_404_for_branch_staff(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    far = at(make_job(locations, users, branch="b", customer=make_customer("+233244100777")), "approved")
    make_quote(far, QuoteState.APPROVED, "300.00")
    first = ServicePayment.objects.count()
    for who in ("ba", "fs"):
        client = as_role(users, locations, who)
        assert call(client, "get", pay_url(far)).status_code == 404
        assert record(client, far).status_code == 404
        assert reverse(client, far, 1).status_code == 404
        assert call(client, "get", f"{JOBS}{far.pk}/intake-receipt/").status_code == 404
    assert ServicePayment.objects.count() == first
    # Warehouse Admin sees every branch
    assert record(client_as(users["wa"]), far).status_code == 201


def test_anonymous_and_flag_off(settings: Any, ba: APIClient, job: ServiceJob) -> None:
    anon = APIClient()
    assert call(anon, "get", pay_url(job)).status_code in (401, 403)
    assert call(anon, "post", pay_url(job), body(), key=False).status_code in (401, 403)
    settings.SERVICES_ENABLED = False
    assert call(ba, "get", pay_url(job)).status_code == 404
    assert record(ba, job).status_code == 404
    assert call(ba, "get", f"{JOBS}{job.pk}/intake-receipt/").status_code == 404
    assert not ServicePayment.objects.exists()


# ---- input ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("over", "field"),
    [
        ({"amount": "0"}, "amount"),
        ({"amount": "-5.00"}, "amount"),
        ({"amount": "10.005"}, "amount"),
        ({"amount": "abc"}, "amount"),
        ({"amount": "NaN"}, "amount"),
        ({"kind": "gift"}, "kind"),
        ({"payment_method": "barter"}, "payment_method"),
        ({"payment_method": ""}, "payment_method"),
        ({"reference": "x" * 81}, "reference"),
    ],
)
def test_bad_input_is_400_in_the_standard_error_shape(
    over: dict[str, Any], field: str, ba: APIClient, job: ServiceJob
) -> None:
    r = call(ba, "post", pay_url(job), {**body(), **over})
    assert r.status_code == 400, r.content
    assert r.json()["code"] == "validation_error" and r.json()["errors"][0]["field"] == field
    assert not ServicePayment.objects.exists()


def test_a_missing_idempotency_key_is_400(ba: APIClient, job: ServiceJob) -> None:
    assert call(ba, "post", pay_url(job), body(), key=False).status_code == 400
    assert not ServicePayment.objects.exists()


def test_an_inactive_method_is_refused(ba: APIClient, job: ServiceJob) -> None:
    from sales.models import PaymentMethod

    PaymentMethod.objects.filter(code="card").update(is_active=False)
    assert record(ba, job, payment_method="card").status_code == 400


# ---- deposit and charge rules -----------------------------------------------------------------------------


def test_no_quote_no_payment(users: dict[str, Any], locations: dict[str, Any], ba: APIClient) -> None:
    bare = at(make_job(locations, users, customer=make_customer("+233244100555")), "diagnosing")
    r = record(ba, bare)
    assert r.status_code == 409 and r.json()["code"] == "no_quote"
    make_quote(bare, QuoteState.DRAFT, "200.00")
    assert record(ba, bare).json()["code"] == "no_quote"  # a draft is not a quote the customer has seen


def test_a_deposit_on_an_issued_quote_is_capped_by_the_quote_total(
    users: dict[str, Any], locations: dict[str, Any], ba: APIClient
) -> None:
    quoted = at(make_job(locations, users, customer=make_customer("+233244100556")), "quoted")
    make_quote(quoted, QuoteState.ISSUED, "300.00")
    assert record(ba, quoted, "deposit", "300.00").status_code == 201
    r = record(ba, quoted, "deposit", "0.01")
    assert r.status_code == 409 and r.json()["code"] == "overpayment"
    assert paid(quoted) == Decimal("300.00")


def test_part_and_final_payments_need_an_approved_quote(
    users: dict[str, Any], locations: dict[str, Any], ba: APIClient
) -> None:
    quoted = at(make_job(locations, users, customer=make_customer("+233244100557")), "quoted")
    make_quote(quoted, QuoteState.ISSUED, "300.00")
    for kind in ("part_payment", "final_payment"):
        r = record(ba, quoted, kind, "100.00")
        assert r.status_code == 409 and r.json()["code"] == "quote_not_approved"
    assert not ServicePayment.objects.exists()


def test_overpayment_is_blocked_not_warned(ba: APIClient, job: ServiceJob) -> None:
    assert record(ba, job, "deposit", "600.00").status_code == 201
    r = record(ba, job, "part_payment", "400.01")
    assert r.status_code == 409 and r.json()["code"] == "overpayment"
    assert r.json()["errors"][0]["field"] == "amount" and "400.00" in r.json()["message"]
    assert record(ba, job, "part_payment", "400.00").status_code == 201
    assert paid(job) == Decimal("1000.00") and money.balance(job) == Decimal("0.00")


def test_a_final_payment_must_settle_the_balance_exactly(ba: APIClient, job: ServiceJob) -> None:
    record(ba, job, "deposit", "250.00")
    low = record(ba, job, "final_payment", "700.00")
    assert low.status_code == 409 and low.json()["code"] == "final_payment_not_balance"
    assert record(ba, job, "final_payment", "750.00").status_code == 201
    assert money.balance(job) == Decimal("0.00")


def test_a_no_charge_quote_takes_no_payment(
    users: dict[str, Any], locations: dict[str, Any], ba: APIClient
) -> None:
    free = at(make_job(locations, users, customer=make_customer("+233244100558")), "approved")
    make_quote(free, QuoteState.APPROVED, "0.00", no_charge=True, reason="Goodwill")
    assert record(ba, free, "deposit", "1.00").json()["code"] == "overpayment"


@pytest.mark.parametrize("status", ["collected", "cancelled", "abandoned"])
def test_no_new_money_on_a_closed_job(
    status: str, users: dict[str, Any], locations: dict[str, Any], ba: APIClient
) -> None:
    done = at(make_job(locations, users, customer=make_customer("+233244100559")), status)
    make_quote(done, QuoteState.APPROVED, "300.00")
    r = record(ba, done, "deposit", "10.00")
    assert r.status_code == 409 and r.json()["code"] == "job_closed"


def test_a_deposit_lets_the_job_start_when_the_type_asks_for_one(
    users: dict[str, Any], locations: dict[str, Any], ba: APIClient, job: ServiceJob
) -> None:
    from services.models import ServiceType

    ServiceType.objects.filter(pk=job.service_type_id).update(min_deposit_percent=Decimal("30.00"))
    blocked = move(ba, job, "in_progress")
    assert blocked.status_code == 409
    listing = call(ba, "get", pay_url(job)).json()
    assert listing["summary"]["deposit_required"] == "300.00"
    assert record(ba, job, "deposit", "300.00").status_code == 201
    assert move(ba, job, "in_progress").status_code == 200


def test_the_job_detail_shows_the_new_balance(ba: APIClient, job: ServiceJob) -> None:
    record(ba, job, "deposit", "400.00")
    detail = call(ba, "get", f"{JOBS}{job.pk}/").json()
    assert (detail["paid_total"], detail["balance"], detail["charge"]) == ("400.00", "600.00", "1000.00")


# ---- refunds by role --------------------------------------------------------------------------------------


def test_front_staff_cannot_refund(users: dict[str, Any], locations: dict[str, Any], job: ServiceJob) -> None:
    record(client_as(users["ba"]), job, "deposit", "200.00")
    fs = as_role(users, locations, "fs")
    r = record(fs, job, "refund", "50.00", reason="Customer changed mind")
    assert r.status_code == 403
    assert paid(job) == Decimal("200.00")


def test_front_staff_refund_with_an_empty_reason_is_403_not_400(
    users: dict[str, Any], locations: dict[str, Any], job: ServiceJob
) -> None:
    """FIX-2: the role is checked before the reason."""
    record(client_as(users["ba"]), job, "deposit", "200.00")
    fs = as_role(users, locations, "fs")
    assert record(fs, job, "refund", "50.00", reason="").status_code == 403
    assert paid(job) == Decimal("200.00")


def test_recording_a_payment_reads_the_reversal_with_the_row(ba: APIClient, job: ServiceJob) -> None:
    """FIX-3: the answer loads the payment together with its reversal (no separate lookup per row)."""
    from django.test.utils import CaptureQueriesContext

    with CaptureQueriesContext(connection) as ctx:
        assert record(ba, job, "deposit", "100.00").status_code == 201
    lookups = [
        q["sql"]
        for q in ctx.captured_queries
        if 'WHERE "services_servicepayment"."reversed_of_id" =' in q["sql"]
    ]
    assert lookups == []
    assert len(ctx.captured_queries) < 60  # guard against a per-row query explosion


def test_a_refund_needs_a_reason_and_cannot_exceed_what_was_paid(ba: APIClient, job: ServiceJob) -> None:
    record(ba, job, "deposit", "200.00")
    assert record(ba, job, "refund", "50.00").status_code == 400
    assert record(ba, job, "refund", "50.00", reason="   ").status_code == 400
    r = record(ba, job, "refund", "200.01", reason="Too much")
    assert r.status_code == 409 and r.json()["code"] == "refund_exceeds_paid"
    ok = record(ba, job, "refund", "200.00", reason="Customer changed mind")
    assert (
        ok.status_code == 201 and ok.json()["entry"] == "refund" and ok.json()["signed_amount"] == "-200.00"
    )
    assert paid(job) == Decimal("0.00")


def test_a_branch_admin_refunds_only_before_work_starts(
    users: dict[str, Any], locations: dict[str, Any], job: ServiceJob
) -> None:
    ba, wa = client_as(users["ba"]), client_as(users["wa"])
    record(ba, job, "deposit", "500.00")
    assert record(ba, job, "refund", "10.00", reason="Overpaid deposit").status_code == 201
    at(job, JobStatus.IN_PROGRESS)
    r = record(ba, job, "refund", "10.00", reason="Work started")
    assert r.status_code == 403 and r.json()["code"] == "refund_needs_admin"
    assert record(wa, job, "refund", "10.00", reason="Approved by warehouse").status_code == 201
    assert record(client_as(users["sa"]), job, "refund", "10.00", reason="SA").status_code == 201
    assert paid(job) == Decimal("470.00")


def test_parts_or_a_vendor_count_as_work_started_for_a_branch_admin(
    users: dict[str, Any], locations: dict[str, Any], job: ServiceJob
) -> None:
    from inventory.models import Item, ItemStatus
    from tests import factories

    ba = client_as(users["ba"])
    record(ba, job, "deposit", "500.00")
    item = Item.objects.create(
        sku="P1", name="Part", category=factories.category("Parts"), status=ItemStatus.ACTIVE
    )
    part = ServiceJobPart.objects.create(
        job=job,
        item=item,
        location=locations["a"],
        quantity=1,
        returned_quantity=1,
        unit_cost=Decimal("1.0000"),
        issued_by=users["ba"],
    )
    assert record(ba, job, "refund", "10.00", reason="x").status_code == 403
    part.delete()
    assert record(ba, job, "refund", "10.00", reason="x").status_code == 201
    VendorHandoff.objects.create(job=job, vendor=Vendor.objects.create(name="V"), sent_by=users["ba"])
    assert record(ba, job, "refund", "10.00", reason="x").status_code == 403


# ---- reversals --------------------------------------------------------------------------------------------


def test_a_reversal_is_a_new_entry_that_counts_the_other_way(ba: APIClient, job: ServiceJob) -> None:
    first = record(ba, job, "deposit", "300.00").json()
    r = reverse(ba, job, first["id"], "Wrong amount typed")
    assert r.status_code == 201, r.content
    rev = r.json()
    assert rev["entry"] == "reversal" and rev["reverses_receipt_number"] == first["receipt_number"]
    assert rev["signed_amount"] == "-300.00" and rev["receipt_number"] == "SR-0002"
    assert paid(job) == Decimal("0.00") and ServicePayment.objects.count() == 2
    original = ServicePayment.objects.get(pk=first["id"])
    assert original.amount == Decimal("300.00") and original.reason == ""  # the original is untouched
    listing = call(ba, "get", pay_url(job)).json()["results"]
    assert [x["reversed"] for x in listing] == [True, False]


def test_a_reversal_needs_a_reason_and_works_once_and_not_on_a_reversal(
    ba: APIClient, job: ServiceJob
) -> None:
    first = record(ba, job, "deposit", "300.00").json()
    assert call(ba, "post", pay_url(job, f"{first['id']}/reverse/"), {}).status_code == 400
    assert call(ba, "post", pay_url(job, f"{first['id']}/reverse/"), {"reason": "  "}).status_code == 400
    rev = reverse(ba, job, first["id"]).json()
    again = reverse(ba, job, first["id"])
    assert again.status_code == 409 and again.json()["code"] == "already_reversed"
    nested = reverse(ba, job, rev["id"])
    assert nested.status_code == 409 and nested.json()["code"] == "already_a_reversal"
    assert reverse(ba, job, 99999).status_code == 404
    assert ServicePayment.objects.count() == 2


def test_reversing_a_refund_brings_the_money_back_within_the_cap(ba: APIClient, job: ServiceJob) -> None:
    record(ba, job, "deposit", "400.00")
    refund = record(ba, job, "refund", "150.00", reason="Mistake").json()
    assert paid(job) == Decimal("250.00")
    back = reverse(ba, job, refund["id"], "Refund was wrong")
    assert back.status_code == 201 and back.json()["signed_amount"] == "150.00"
    assert paid(job) == Decimal("400.00")


def test_a_reversal_cannot_leave_less_than_nothing_paid(ba: APIClient, job: ServiceJob) -> None:
    deposit = record(ba, job, "deposit", "300.00").json()
    record(ba, job, "refund", "300.00", reason="Customer left")
    r = reverse(ba, job, deposit["id"])
    assert r.status_code == 409 and r.json()["code"] == "reversal_exceeds_paid"
    assert paid(job) == Decimal("0.00")


def test_a_payment_of_another_job_cannot_be_reversed_here(
    users: dict[str, Any], locations: dict[str, Any], ba: APIClient, job: ServiceJob
) -> None:
    other = at(make_job(locations, users, customer=make_customer("+233244100560")), "approved")
    make_quote(other, QuoteState.APPROVED, "300.00")
    theirs = record(ba, other, "deposit", "50.00").json()
    assert reverse(ba, job, theirs["id"]).status_code == 404
    assert paid(other) == Decimal("50.00")


def test_reversals_follow_the_refund_role_rule(
    users: dict[str, Any], locations: dict[str, Any], job: ServiceJob
) -> None:
    ba, fs = client_as(users["ba"]), as_role(users, locations, "fs")
    first = record(ba, job, "deposit", "300.00").json()
    assert reverse(fs, job, first["id"]).status_code == 403
    at(job, JobStatus.IN_PROGRESS)
    assert reverse(ba, job, first["id"]).status_code == 403
    assert reverse(client_as(users["wa"]), job, first["id"]).status_code == 201


def test_a_collected_job_can_have_a_payment_reversed_by_an_admin_only(
    users: dict[str, Any], job: ServiceJob
) -> None:
    ba = client_as(users["ba"])
    first = record(ba, job, "deposit", "300.00").json()
    at(job, JobStatus.COLLECTED)
    assert reverse(ba, job, first["id"]).status_code == 403
    assert reverse(client_as(users["sa"]), job, first["id"]).status_code == 201


# ---- idempotency and numbering ----------------------------------------------------------------------------


def test_a_retry_with_the_same_key_does_not_charge_twice(ba: APIClient, job: ServiceJob) -> None:
    key = uuid.uuid4()
    one = call(ba, "post", pay_url(job), body(amount="100.00"), key=key)
    two = call(ba, "post", pay_url(job), body(amount="100.00"), key=key)
    assert (one.status_code, two.status_code) == (201, 201)
    assert one.json() == two.json()
    assert ServicePayment.objects.count() == 1 and paid(job) == Decimal("100.00")
    assert ServiceCounter.objects.get(series="receipt").last_number >= 1
    assert AuditEvent.objects.filter(action="service_payment_recorded").count() == 1


def test_the_same_key_with_another_amount_is_a_conflict(ba: APIClient, job: ServiceJob) -> None:
    key = uuid.uuid4()
    assert call(ba, "post", pay_url(job), body(amount="100.00"), key=key).status_code == 201
    r = call(ba, "post", pay_url(job), body(amount="200.00"), key=key)
    assert r.status_code == 409 and r.json()["code"] == "idempotency_conflict"
    assert paid(job) == Decimal("100.00")


def test_a_retried_reversal_reverses_once(ba: APIClient, job: ServiceJob) -> None:
    first = record(ba, job, "deposit", "300.00").json()
    key = uuid.uuid4()
    a = call(ba, "post", pay_url(job, f"{first['id']}/reverse/"), {"reason": "x"}, key=key)
    b = call(ba, "post", pay_url(job, f"{first['id']}/reverse/"), {"reason": "x"}, key=key)
    assert (a.status_code, b.status_code) == (201, 201) and a.json() == b.json()
    assert ServicePayment.objects.count() == 2


def test_the_service_replays_by_operation_id_even_without_a_stored_response(
    users: dict[str, Any], job: ServiceJob
) -> None:
    """The ledger row itself carries the operation id, so a lost response cannot double-charge."""
    from services import payments

    op = uuid.uuid4()
    kwargs: dict[str, Any] = {
        "kind": "deposit",
        "method_code": "cash",
        "amount": Decimal("10.00"),
        "reference": "",
        "reason": "",
        "operation_id": op,
    }
    a = payments.record_payment(None, users["ba"], None, job.pk, **kwargs)
    b = payments.record_payment(None, users["ba"], None, job.pk, **kwargs)
    assert a.pk == b.pk and ServicePayment.objects.count() == 1


def test_receipt_numbers_are_gap_free_and_unique(ba: APIClient, job: ServiceJob) -> None:
    for _ in range(3):
        record(ba, job, "deposit", "10.00")
    record(ba, job, "deposit", "5000.00")  # refused: consumes no number
    record(ba, job, "refund", "5.00", reason="x")
    numbers = list(ServicePayment.objects.order_by("id").values_list("receipt_number", flat=True))
    assert numbers == ["SR-0001", "SR-0002", "SR-0003", "SR-0004"]
    assert ServiceCounter.objects.get(series="receipt").last_number == 4


# ---- ledger, audit, timeline ------------------------------------------------------------------------------


def test_every_entry_has_a_timeline_and_an_audit_row_without_personal_data(
    ba: APIClient, job: ServiceJob
) -> None:
    record(ba, job, "deposit", "300.00", reference="MOMO-123")
    refund = record(ba, job, "refund", "50.00", reason="Customer changed mind").json()
    assert reverse(ba, job, refund["id"], "Typo").status_code == 201
    events = AuditEvent.objects.filter(target_ref=job.reference, action__startswith="service_")
    assert sorted(events.values_list("action", flat=True)) == [
        "service_payment_recorded",
        "service_payment_reversed",
        "service_refund_recorded",
    ]
    for event in events:
        text = str(event.after_values) + str(event.before_values)
        assert "Kofi" not in text and "+233" not in text
    entries = ServiceTimelineEntry.objects.filter(job=job, kind="payment").order_by("id")
    assert [e.data["event"] for e in entries] == [
        "service_payment_recorded",
        "service_refund_recorded",
        "service_payment_reversed",
    ]
    assert "Kofi" not in str([e.data for e in entries])


def test_a_ledger_row_cannot_be_updated_or_deleted(job: ServiceJob) -> None:
    from django.db import DatabaseError, connection, transaction

    from config.append_only import AppendOnlyError
    from tests.test_bsv1_3_jobs import pay

    row = pay(job, "10.00")
    row.amount = Decimal("99.00")
    with pytest.raises(AppendOnlyError):
        row.save()
    with pytest.raises(AppendOnlyError):
        row.delete()
    with pytest.raises(AppendOnlyError):
        ServicePayment.objects.filter(pk=row.pk).update(amount=Decimal("99.00"))
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:  # the trigger
        cursor.execute("UPDATE services_servicepayment SET amount = 99 WHERE id = %s", [row.pk])
    assert ServicePayment.objects.get(pk=row.pk).amount == Decimal("10.00")


def test_a_failure_after_the_row_is_written_leaves_nothing(
    ba: APIClient, job: ServiceJob, monkeypatch: Any
) -> None:
    from services import payments

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(payments, "record_event", boom)
    ba.raise_request_exception = False
    assert record(ba, job).status_code == 500
    assert (
        not ServicePayment.objects.exists()
        and not ServiceTimelineEntry.objects.filter(kind="payment").exists()
    )
    assert not ServiceCounter.objects.filter(
        series="receipt", last_number__gt=0
    ).exists()  # the number came back
    monkeypatch.undo()
    assert record(ba, job).json()["receipt_number"] == "SR-0001"


# ---- PDF receipts -----------------------------------------------------------------------------------------


def test_the_receipt_pdf_comes_from_the_frozen_snapshot(ba: APIClient, job: ServiceJob) -> None:
    made = record(ba, job, "deposit", "300.00", reference="MOMO-9").json()
    row = ServicePayment.objects.get(pk=made["id"])
    assert row.snapshot["amount"] == "300.00" and row.snapshot["customer"]["name"] == "Kofi Boateng"
    assert (row.snapshot["charge"], row.snapshot["paid_total"], row.snapshot["balance"]) == (
        "1000.00",
        "300.00",
        "700.00",
    )
    r = call(ba, "get", pay_url(job, f"{made['id']}/receipt/"))
    assert r.status_code == 200 and r["Content-Type"] == "application/pdf"
    assert r.content.startswith(b"%PDF") and "SR-0001.pdf" in r["Content-Disposition"]
    assert r["Cache-Control"] == "no-store"
    # later changes never rewrite what was printed
    record(ba, job, "part_payment", "100.00")
    again = ServicePayment.objects.get(pk=made["id"])
    assert again.snapshot["paid_total"] == "300.00"
    assert AuditEvent.objects.filter(action="service_receipt_downloaded").count() == 1


def test_a_refund_and_a_reversal_get_their_own_documents(ba: APIClient, job: ServiceJob) -> None:
    first = record(ba, job, "deposit", "300.00").json()
    refund = record(ba, job, "refund", "20.00", reason="Discount given").json()
    rev = reverse(ba, job, first["id"], "Typo")
    assert rev.status_code == 409  # the refund left 280.00 and the reversal would take 300.00 away
    undo = reverse(ba, job, refund["id"], "Not needed").json()
    ok = reverse(ba, job, first["id"], "Typo").json()
    for made in (refund, undo, ok):
        r = call(ba, "get", pay_url(job, f"{made['id']}/receipt/"))
        assert r.status_code == 200 and r.content.startswith(b"%PDF")
    snap = ServicePayment.objects.get(pk=ok["id"]).snapshot
    assert snap["entry"] == "reversal" and snap["reverses"] == first["receipt_number"]


def test_a_receipt_of_another_branch_or_job_is_404(
    users: dict[str, Any], locations: dict[str, Any], ba: APIClient, job: ServiceJob
) -> None:
    made = record(ba, job, "deposit", "30.00").json()
    far = at(make_job(locations, users, branch="b", customer=make_customer("+233244100778")), "approved")
    make_quote(far, QuoteState.APPROVED, "100.00")
    assert call(ba, "get", pay_url(far, f"{made['id']}/receipt/")).status_code == 404
    other = at(make_job(locations, users, customer=make_customer("+233244100779")), "approved")
    assert call(ba, "get", pay_url(other, f"{made['id']}/receipt/")).status_code == 404
    fs_b = as_role(users, locations, "fs", "b")
    assert call(fs_b, "get", pay_url(job, f"{made['id']}/receipt/")).status_code == 404


def test_the_pdf_works_for_an_entry_with_no_stored_snapshot(ba: APIClient, job: ServiceJob) -> None:
    from tests.test_bsv1_3_jobs import pay

    row = pay(job, "10.00")
    assert row.snapshot == {}
    assert call(ba, "get", pay_url(job, f"{row.pk}/receipt/")).content.startswith(b"%PDF")


def test_the_intake_receipt_shows_the_terms_and_never_a_password(
    users: dict[str, Any], locations: dict[str, Any], ba: APIClient
) -> None:
    job = make_job(
        locations,
        users,
        accessories="Charger, bag",
        intake_condition="Scratched lid",
        password_held=True,
        device_brand="Dell",
        device_model="5420",
    )
    r = call(ba, "get", f"{JOBS}{job.pk}/intake-receipt/")
    assert (
        r.status_code == 200
        and r.content.startswith(b"%PDF")
        and f"{job.reference}-intake.pdf" in r["Content-Disposition"]
    )
    from services import documents

    snap = documents.intake_snapshot(job, 90)
    assert "90 days" in snap["terms"] and snap["password_held"] is True
    assert not any("password" in k and isinstance(v, str) and v for k, v in snap.items())
    assert "cost" not in " ".join(snap) and "vendor" not in " ".join(snap)
    assert AuditEvent.objects.filter(action="service_receipt_downloaded", target_ref=job.reference).exists()


def test_the_abandoned_days_setting_reaches_the_terms(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    from services import documents
    from services.flag import get_settings

    job = make_job(locations, users)
    get_settings(create=True)
    assert "60 days" in documents.intake_snapshot(job, 60)["terms"]


# ---- property test ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(6))
def test_any_sequence_keeps_paid_between_zero_and_the_cap_and_equal_to_the_entries(
    seed: int, users: dict[str, Any], locations: dict[str, Any], job: ServiceJob
) -> None:
    rng = random.Random(seed)  # noqa: S311  (a repeatable test sequence, not security)
    sa = client_as(users["sa"])
    cap_total = Decimal("1000.00")
    for _ in range(40):
        choice = rng.choice(["deposit", "part_payment", "final_payment", "refund", "reverse", "reverse"])
        amount = f"{rng.randint(1, 40000) / 100:.2f}"
        if choice == "reverse":
            rows = list(ServicePayment.objects.filter(job=job).order_by("id"))
            target = rng.choice(rows) if rows else None
            r = reverse(sa, job, target.pk if target else 99999)
        elif choice == "refund":
            r = record(sa, job, "refund", amount, reason="prop")
        elif choice == "final_payment" and rng.random() < 0.5:
            r = record(
                sa, job, "final_payment", str(money.balance(job)) if money.balance(job) > 0 else amount
            )
        else:
            r = record(sa, job, choice, amount)
        assert r.status_code in (201, 400, 404, 409), (seed, choice, r.content)
        total = paid(job)
        assert Decimal("0.00") <= total <= cap_total, (seed, choice, total)
        assert money.balance(job) == cap_total - total >= 0
        by_hand = sum(
            (
                (e.amount if e.kind != "refund" else -e.amount) * (-1 if e.reversed_of_id else 1)
                for e in ServicePayment.objects.filter(job=job)
            ),
            Decimal("0.00"),
        )
        assert by_hand == total
    numbers = list(ServicePayment.objects.order_by("id").values_list("receipt_number", flat=True))
    assert numbers == [f"SR-{n:04d}" for n in range(1, len(numbers) + 1)]


# ---- concurrency ------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_clerks_cannot_overpay_the_last_amount(
    users: dict[str, Any], locations: dict[str, Any], job: ServiceJob
) -> None:
    barrier = threading.Barrier(2)

    def run(who: str) -> int:
        try:
            client = client_as(users[who])
            barrier.wait(timeout=10)
            return int(record(client, job, "deposit", "600.00").status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(run, ["ba", "wa"]))
    assert results == [201, 409]
    assert paid(job) == Decimal("600.00") and ServicePayment.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_a_double_click_with_one_key_charges_once(users: dict[str, Any], job: ServiceJob) -> None:
    key = uuid.uuid4()
    barrier = threading.Barrier(2)

    def run(_: int) -> int:
        try:
            client = client_as(users["ba"])
            barrier.wait(timeout=10)
            return int(call(client, "post", pay_url(job), body(amount="200.00"), key=key).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(run, [1, 2]))
    assert results == [201, 201]
    assert ServicePayment.objects.count() == 1 and paid(job) == Decimal("200.00")


@pytest.mark.django_db(transaction=True)
def test_two_reversals_of_one_payment_resolve_to_one(users: dict[str, Any], job: ServiceJob) -> None:
    first = record(client_as(users["ba"]), job, "deposit", "300.00").json()
    barrier = threading.Barrier(2)

    def run(_: int) -> int:
        try:
            client = client_as(users["ba"])
            barrier.wait(timeout=10)
            return int(reverse(client, job, first["id"]).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(run, [1, 2]))
    assert results == [201, 409]
    assert paid(job) == Decimal("0.00") and ServicePayment.objects.count() == 2


@pytest.mark.django_db(transaction=True)
def test_numbers_stay_gap_free_when_clerks_pay_on_different_jobs_at_once(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    jobs = []
    for n in range(4):
        j = at(make_job(locations, users, customer=make_customer(f"+23324412{n:04d}")), "approved")
        make_quote(j, QuoteState.APPROVED, "100.00")
        jobs.append(j)
    barrier = threading.Barrier(4)

    def run(target: ServiceJob) -> int:
        try:
            client = client_as(users["ba"])
            barrier.wait(timeout=10)
            return int(record(client, target, "deposit", "10.00").status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(run, jobs)) == [201] * 4
    numbers = sorted(ServicePayment.objects.values_list("receipt_number", flat=True))
    assert numbers == ["SR-0001", "SR-0002", "SR-0003", "SR-0004"]


def test_the_pdfs_never_show_cost_margin_or_vendor_fees(
    users: dict[str, Any], locations: dict[str, Any], settings: Any, ba: APIClient, job: ServiceJob
) -> None:
    from inventory.models import Item, ItemStatus
    from tests import factories

    settings.PDF_COMPRESSION = False  # lets the test read the text of the file
    item = Item.objects.create(
        sku="P-COST", name="Board", category=factories.category("Parts"), status=ItemStatus.ACTIVE
    )
    ServiceJobPart.objects.create(
        job=job,
        item=item,
        location=locations["a"],
        quantity=2,
        unit_cost=Decimal("80.1234"),
        issued_by=users["ba"],
    )
    VendorHandoff.objects.create(
        job=job,
        vendor=Vendor.objects.create(name="Secret Vendor Ltd"),
        sent_by=users["ba"],
        agreed_fee=Decimal("123.45"),
    )
    made = call(client_as(users["wa"]), "post", pay_url(job), body(amount="300.00")).json()
    receipt = call(ba, "get", pay_url(job, f"{made['id']}/receipt/")).content
    intake = call(ba, "get", f"{JOBS}{job.pk}/intake-receipt/").content
    for pdf in (receipt, intake):
        lowered = pdf.lower()
        for word in (b"80.12", b"123.45", b"160.25", b"cost", b"margin", b"vendor", b"secret vendor"):
            assert word not in lowered, word
    assert b"Kofi Boateng" in receipt and b"SR-0001" in receipt

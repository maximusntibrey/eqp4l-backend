"""BSV1.4 (CR16): quote revisions, issue, approval record (verbal under a threshold), expiry, frozen issued
revisions, and the job guards reading the rows these endpoints write.

Rules are written from docs/SERVICES_MODULE_PLAN.md sections 3.5, 5.1, 5.2 and 12 (decisions 3, 8), not read
from the code under test."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditEvent
from inventory.pricing import accra_today
from services.models import (
    JobStatus,
    ServiceJob,
    ServiceQuote,
    ServiceQuoteLine,
    ServiceSettings,
    ServiceTimelineEntry,
)
from tests import factories
from tests.api import call, client_as
from tests.test_bsv1_2_customers import as_role
from tests.test_bsv1_3_jobs import JOBS, at, make_customer, make_job, move

pytestmark = pytest.mark.django_db
LINE = {"line_type": "labour", "description": "Screen replacement", "quantity": 1, "unit_price": "400.00"}


def field_of(response: Any) -> str | None:
    errors = response.json()["errors"]
    return str(errors[0]["field"]) if errors and errors[0]["field"] else None


def quotes_url(job: ServiceJob, revision: int | None = None, action: str = "") -> str:
    base = f"{JOBS}{job.pk}/quotes/"
    if revision is not None:
        base += f"{revision}/"
    return base + (f"{action}/" if action else "")


def new_quote(client: APIClient, job: ServiceJob, lines: Any = None, **extra: Any) -> Any:
    body: dict[str, Any] = {"lines": [LINE] if lines is None else lines, **extra}
    return call(client, "post", quotes_url(job), body)


def issued(client: APIClient, job: ServiceJob, lines: Any = None, **extra: Any) -> dict[str, Any]:
    r = new_quote(client, job, lines, **extra)
    assert r.status_code == 201, r.content
    rev = r.json()["revision"]
    done = call(client, "post", quotes_url(job, rev, "issue"), {})
    assert done.status_code == 200, done.content
    return dict(done.json())


def approve(client: APIClient, job: ServiceJob, revision: int, **over: Any) -> Any:
    body = {"approved_by_name": "Kofi Boateng", "method": "in_person", **over}
    return call(client, "post", quotes_url(job, revision, "approve"), body)


@pytest.fixture
def ba(users: dict[str, Any]) -> APIClient:
    return client_as(users["ba"])


@pytest.fixture
def job(users: dict[str, Any], locations: dict[str, Any]) -> ServiceJob:
    return at(make_job(locations, users), JobStatus.DIAGNOSING)


# ---- permissions and scope -------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["sa", "wa", "ba", "fs"])
def test_every_services_role_can_work_on_quotes_in_scope(
    role: str, users: dict[str, Any], locations: dict[str, Any], job: ServiceJob
) -> None:
    client = as_role(users, locations, role)
    r = new_quote(client, job)
    assert r.status_code == 201, r.content
    assert call(client, "get", quotes_url(job)).status_code == 200
    assert call(client, "get", quotes_url(job, 1)).status_code == 200
    assert call(client, "post", quotes_url(job, 1, "issue"), {}).status_code == 200


@pytest.mark.parametrize("role", ["cw"])
def test_roles_without_services_are_refused(
    role: str, users: dict[str, Any], job: ServiceJob, make_user: Any
) -> None:
    for client in (client_as(users[role]), client_as(make_user("website_admin"))):
        assert call(client, "get", quotes_url(job)).status_code == 403
        assert new_quote(client, job).status_code == 403
        assert call(client, "get", quotes_url(job, 1)).status_code == 403
        for action in ("issue", "approve", "decline"):
            assert call(client, "post", quotes_url(job, 1, action), {}).status_code == 403
        assert call(client, "patch", quotes_url(job, 1), {"reason": "x"}).status_code == 403
    assert not ServiceQuote.objects.exists()


def test_a_job_in_another_branch_is_404_for_branch_staff(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    far = at(make_job(locations, users, branch="b", customer=make_customer("+233244100999")), "diagnosing")
    for who in ("ba", "fs"):
        client = as_role(users, locations, who)
        assert call(client, "get", quotes_url(far)).status_code == 404
        assert new_quote(client, far).status_code == 404
        assert call(client, "get", quotes_url(far, 1)).status_code == 404
    assert call(client_as(users["wa"]), "get", quotes_url(far)).status_code == 200  # admins see every branch


def test_anonymous_callers_are_refused(job: ServiceJob) -> None:
    anon = APIClient()
    assert call(anon, "get", quotes_url(job)).status_code in (401, 403)
    assert call(anon, "post", quotes_url(job), {"lines": [LINE]}, key=False).status_code in (401, 403)


def test_flag_off_everything_is_404(settings: Any, ba: APIClient, job: ServiceJob) -> None:
    settings.SERVICES_ENABLED = False
    assert call(ba, "get", quotes_url(job)).status_code == 404
    assert new_quote(ba, job).status_code == 404
    assert call(ba, "post", quotes_url(job, 1, "issue"), {}).status_code == 404


def test_an_unknown_job_or_revision_is_404(ba: APIClient, job: ServiceJob) -> None:
    assert call(ba, "get", f"{JOBS}999999/quotes/").status_code == 404
    assert call(ba, "get", quotes_url(job, 7)).status_code == 404
    assert call(ba, "post", quotes_url(job, 7, "issue"), {}).status_code == 404
    assert call(ba, "post", quotes_url(job, 7, "decline"), {"reason": "x"}).status_code == 404


# ---- creating and editing a draft ------------------------------------------------------------------------


def test_the_first_revision_is_a_draft_numbered_sq_job_revision(ba: APIClient, job: ServiceJob) -> None:
    r = new_quote(ba, job)
    body = r.json()
    assert r.status_code == 201
    assert body["number"] == f"SQ-{job.number:04d}-1" and body["revision"] == 1 and body["state"] == "draft"
    assert body["total"] == "400.00" and body["subtotal"] == "400.00" and body["tax"] == "0.00"
    assert body["lines"][0]["line_total"] == "400.00" and body["is_current"] is True
    assert AuditEvent.objects.filter(action="service_quote_drafted").count() == 1


def test_a_quote_can_start_empty_and_be_filled(ba: APIClient, job: ServiceJob) -> None:
    r = call(ba, "post", quotes_url(job), {})
    assert r.status_code == 201 and r.json()["lines"] == [] and r.json()["total"] == "0.00"
    filled = call(
        ba,
        "patch",
        quotes_url(job, 1),
        {"lines": [LINE, {**LINE, "description": "Parts", "unit_price": "50.50"}]},
    )
    assert filled.status_code == 200 and filled.json()["total"] == "450.50"


def test_only_one_draft_at_a_time(ba: APIClient, job: ServiceJob) -> None:
    assert new_quote(ba, job).status_code == 201
    again = new_quote(ba, job, reason="Another")
    assert again.status_code == 409 and again.json()["code"] == "draft_exists"
    assert ServiceQuote.objects.filter(job=job).count() == 1


def test_a_later_revision_needs_a_reason_and_copies_the_lines(ba: APIClient, job: ServiceJob) -> None:
    issued(ba, job)
    no_reason = call(ba, "post", quotes_url(job), {})
    assert no_reason.status_code == 400 and field_of(no_reason) == "reason"
    r = call(ba, "post", quotes_url(job), {"reason": "Board also needs replacing"})
    body = r.json()
    assert r.status_code == 201 and body["revision"] == 2 and body["reason"] == "Board also needs replacing"
    assert [ln["description"] for ln in body["lines"]] == ["Screen replacement"]  # copied
    fresh = call(
        ba, "post", quotes_url(job), {"reason": "x", "lines": [{**LINE, "unit_price": "10.00"}]}
    )  # a draft already exists
    assert fresh.status_code == 409


@pytest.mark.parametrize(
    "status", ["received", "approved", "in_progress", "at_vendor", "ready", "collected", "cancelled"]
)
def test_a_revision_can_only_start_while_diagnosing_or_quoted(
    status: str, ba: APIClient, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    other = at(make_job(locations, users, customer=make_customer("+233244100777")), status)
    r = new_quote(ba, other)
    assert r.status_code == 409 and r.json()["code"] == "quote_not_allowed", r.content
    assert not ServiceQuote.objects.filter(job=other).exists()


def test_a_quoted_job_can_get_a_new_revision(ba: APIClient, job: ServiceJob) -> None:
    issued(ba, job)
    at(job, "quoted")
    r = call(ba, "post", quotes_url(job), {"reason": "Customer asked for an upgrade too"})
    assert r.status_code == 201 and r.json()["revision"] == 2


@pytest.mark.parametrize(
    "line",
    [
        {**LINE, "description": ""},
        {**LINE, "description": "x" * 301},
        {**LINE, "quantity": 0},
        {**LINE, "quantity": 100001},
        {**LINE, "quantity": 1.5},
        {**LINE, "unit_price": "-5.00"},  # negative only on a discount line
        {**LINE, "unit_price": "1.005"},
        {**LINE, "unit_price": "abc"},
        {**LINE, "unit_price": "99999999.00"},
        {**LINE, "line_type": "gift"},
        {**LINE, "is_discount": True, "unit_price": "-5.00"},  # a reason is required
        {**LINE, "is_discount": True, "unit_price": "5.00", "discount_reason": "Loyal"},  # must be negative
        {**LINE, "item_id": 999999},
        {"description": "no type", "quantity": 1, "unit_price": "1.00"},
    ],
)
def test_bad_lines_are_400_and_save_nothing(line: dict[str, Any], ba: APIClient, job: ServiceJob) -> None:
    r = new_quote(ba, job, [line])
    assert r.status_code == 400 and r.json()["code"] == "validation_error", r.content
    assert not ServiceQuote.objects.exists() and not ServiceQuoteLine.objects.exists()


def test_too_many_lines_is_400(ba: APIClient, job: ServiceJob) -> None:
    assert new_quote(ba, job, [LINE] * 101).status_code == 400


def test_a_part_line_can_link_to_a_stock_item(ba: APIClient, job: ServiceJob) -> None:
    from inventory.models import Item

    cat = factories.category("Parts")
    item = Item.objects.create(sku="PART-1", name="Screen 15in", category=cat)
    line = {
        "line_type": "part",
        "description": "Screen",
        "quantity": 1,
        "unit_price": "250.00",
        "item_id": item.pk,
    }
    r = new_quote(ba, job, [line])
    assert r.status_code == 201 and r.json()["lines"][0]["item_id"] == item.pk


def test_totals_are_exact_decimals_and_a_discount_line_reduces_them(ba: APIClient, job: ServiceJob) -> None:
    lines = [
        {**LINE, "quantity": 3, "unit_price": "33.33"},
        {
            "line_type": "other",
            "description": "Loyalty",
            "quantity": 1,
            "unit_price": "-9.99",
            "is_discount": True,
            "discount_reason": "Regular customer",
        },
    ]
    body = new_quote(ba, job, lines).json()
    assert [ln["line_total"] for ln in body["lines"]] == ["99.99", "-9.99"]
    assert body["subtotal"] == body["total"] == "90.00"


def test_tax_applies_only_to_taxable_lines_when_switched_on(ba: APIClient, job: ServiceJob) -> None:
    ServiceSettings.objects.update_or_create(
        pk=1, defaults={"tax_enabled": True, "tax_rate": Decimal("12.50")}
    )
    lines = [
        {**LINE, "unit_price": "100.00"},
        {**LINE, "description": "Exempt", "unit_price": "50.00", "taxable": False},
    ]
    body = new_quote(ba, job, lines).json()
    assert body["subtotal"] == "150.00" and body["tax"] == "12.50" and body["total"] == "162.50"


def test_tax_rounds_half_up_to_the_cent(ba: APIClient, job: ServiceJob) -> None:
    ServiceSettings.objects.update_or_create(
        pk=1, defaults={"tax_enabled": True, "tax_rate": Decimal("12.50")}
    )
    body = new_quote(ba, job, [{**LINE, "unit_price": "0.04"}]).json()  # 0.005 -> 0.01
    assert body["tax"] == "0.01" and body["total"] == "0.05"


def test_no_tax_when_switched_off_even_with_a_rate(ba: APIClient, job: ServiceJob) -> None:
    ServiceSettings.objects.update_or_create(
        pk=1, defaults={"tax_enabled": False, "tax_rate": Decimal("15.00")}
    )
    assert new_quote(ba, job).json()["tax"] == "0.00"


def test_a_draft_can_be_edited_and_its_totals_follow(ba: APIClient, job: ServiceJob) -> None:
    new_quote(ba, job)
    r = call(
        ba,
        "patch",
        quotes_url(job, 1),
        {"lines": [{**LINE, "unit_price": "120.00"}], "valid_until": str(accra_today() + timedelta(days=30))},
    )
    assert r.status_code == 200 and r.json()["total"] == "120.00"
    assert ServiceQuoteLine.objects.filter(quote__job=job).count() == 1  # replaced, not appended
    assert call(ba, "patch", quotes_url(job, 1), {}).status_code == 400


def test_editing_a_draft_writes_an_audit_row_with_field_names_only(ba: APIClient, job: ServiceJob) -> None:
    new_quote(ba, job)
    before = AuditEvent.objects.filter(action="service_quote_edited").count()
    r = call(
        ba,
        "patch",
        quotes_url(job, 1),
        {"lines": [{**LINE, "unit_price": "123.45"}], "reason": "Customer asked", "no_charge": False},
    )
    assert r.status_code == 200
    events = AuditEvent.objects.filter(action="service_quote_edited")
    assert events.count() == before + 1
    event = events.latest("pk")
    assert event.target_ref.endswith("-1")
    assert event.after_values is not None
    assert sorted(event.after_values["fields"]) == ["lines", "no_charge", "reason"]
    text = str(event.before_values) + str(event.after_values)
    assert "123.45" not in text and "Customer asked" not in text  # names only, never values
    # a refused edit writes nothing
    call(ba, "patch", quotes_url(job, 1), {"lines": [{**LINE, "quantity": 0}]})
    assert AuditEvent.objects.filter(action="service_quote_edited").count() == before + 1


def test_a_failed_edit_keeps_the_old_lines(ba: APIClient, job: ServiceJob) -> None:
    new_quote(ba, job)
    bad = call(ba, "patch", quotes_url(job, 1), {"lines": [{**LINE, "quantity": 0}]})
    assert bad.status_code == 400
    assert [ln.description for ln in ServiceQuoteLine.objects.filter(quote__job=job)] == [
        "Screen replacement"
    ]


def test_a_retried_create_makes_one_revision(ba: APIClient, job: ServiceJob) -> None:
    key = "6d9c1b0e-0f8d-4bb0-9a43-5f7f3b1a0044"
    a = call(ba, "post", quotes_url(job), {"lines": [LINE]}, key=key)
    b = call(ba, "post", quotes_url(job), {"lines": [LINE]}, key=key)
    assert a.status_code == b.status_code == 201 and a.json() == b.json()
    assert ServiceQuote.objects.filter(job=job).count() == 1


# ---- issue -----------------------------------------------------------------------------------------------


def test_issue_freezes_the_revision_and_stamps_the_validity(ba: APIClient, job: ServiceJob) -> None:
    body = issued(ba, job)
    assert body["state"] == "issued" and body["issued_at"] is not None
    assert body["valid_until"] == str(accra_today() + timedelta(days=14))  # the setting's default
    assert body["expired"] is False
    assert AuditEvent.objects.filter(action="service_quote_issued", target_ref=body["number"]).count() == 1
    kinds = list(ServiceTimelineEntry.objects.filter(job=job).values_list("kind", flat=True))
    assert "quote" in kinds


def test_the_default_validity_follows_the_setting(ba: APIClient, job: ServiceJob) -> None:
    ServiceSettings.objects.update_or_create(pk=1, defaults={"quote_validity_days": 3})
    assert issued(ba, job)["valid_until"] == str(accra_today() + timedelta(days=3))


def test_an_explicit_validity_is_kept_and_a_past_one_refused(ba: APIClient, job: ServiceJob) -> None:
    new_quote(ba, job, valid_until=str(accra_today() - timedelta(days=1)))
    r = call(ba, "post", quotes_url(job, 1, "issue"), {})
    assert r.status_code == 400 and field_of(r) == "valid_until"
    call(ba, "patch", quotes_url(job, 1), {"valid_until": str(accra_today() + timedelta(days=5))})
    ok = call(ba, "post", quotes_url(job, 1, "issue"), {})
    assert ok.status_code == 200 and ok.json()["valid_until"] == str(accra_today() + timedelta(days=5))


def test_an_empty_quote_cannot_be_issued(ba: APIClient, job: ServiceJob) -> None:
    call(ba, "post", quotes_url(job), {})
    r = call(ba, "post", quotes_url(job, 1, "issue"), {})
    assert r.status_code == 400 and field_of(r) == "lines"
    assert ServiceQuote.objects.get().state == "draft"


def test_a_zero_total_needs_the_no_charge_flag_and_a_reason(ba: APIClient, job: ServiceJob) -> None:
    free = {**LINE, "unit_price": "0.00"}
    new_quote(ba, job, [free])
    r = call(ba, "post", quotes_url(job, 1, "issue"), {})
    assert r.status_code == 400 and field_of(r) == "no_charge"
    call(ba, "patch", quotes_url(job, 1), {"no_charge": True})
    r = call(ba, "post", quotes_url(job, 1, "issue"), {})
    assert r.status_code == 400 and field_of(r) == "reason"  # goodwill or warranty must say why
    call(ba, "patch", quotes_url(job, 1), {"reason": "Warranty repair"})
    ok = call(ba, "post", quotes_url(job, 1, "issue"), {})
    assert ok.status_code == 200 and ok.json()["total"] == "0.00" and ok.json()["no_charge"] is True


def test_no_charge_with_a_priced_line_is_refused(ba: APIClient, job: ServiceJob) -> None:
    new_quote(ba, job, reason="Goodwill", no_charge=True)
    r = call(ba, "post", quotes_url(job, 1, "issue"), {})
    assert r.status_code == 400 and field_of(r) == "no_charge"


def test_a_negative_total_is_refused_when_saving(ba: APIClient, job: ServiceJob) -> None:
    lines = [
        {**LINE, "unit_price": "10.00"},
        {
            "line_type": "other",
            "description": "Big discount",
            "quantity": 1,
            "unit_price": "-50.00",
            "is_discount": True,
            "discount_reason": "x",
        },
    ]
    r = new_quote(ba, job, lines)
    assert r.status_code == 400 and field_of(r) == "lines"
    assert not ServiceQuote.objects.exists()


def test_an_issued_revision_is_frozen(ba: APIClient, job: ServiceJob) -> None:
    issued(ba, job)
    before = list(ServiceQuoteLine.objects.values_list("pk", "unit_price"))
    edit = call(ba, "patch", quotes_url(job, 1), {"lines": [{**LINE, "unit_price": "1.00"}]})
    assert edit.status_code == 409 and edit.json()["code"] == "quote_frozen"
    assert call(ba, "patch", quotes_url(job, 1), {"reason": "x"}).status_code == 409
    assert call(ba, "post", quotes_url(job, 1, "issue"), {}).status_code == 409  # not issued twice
    assert list(ServiceQuoteLine.objects.values_list("pk", "unit_price")) == before
    assert ServiceQuote.objects.get().total == Decimal("400.00")


def test_a_later_settings_change_does_not_rewrite_an_issued_total(ba: APIClient, job: ServiceJob) -> None:
    ServiceSettings.objects.update_or_create(
        pk=1, defaults={"tax_enabled": True, "tax_rate": Decimal("10.00")}
    )
    issued(ba, job)
    ServiceSettings.objects.filter(pk=1).update(tax_rate=Decimal("20.00"))
    body = call(ba, "get", quotes_url(job, 1)).json()
    assert body["tax"] == "40.00" and body["total"] == "440.00"


def test_issuing_a_new_revision_supersedes_the_previous_one(ba: APIClient, job: ServiceJob) -> None:
    issued(ba, job)
    call(ba, "post", quotes_url(job), {"reason": "More work"})
    call(ba, "patch", quotes_url(job, 2), {"lines": [{**LINE, "unit_price": "550.00"}]})
    assert call(ba, "post", quotes_url(job, 2, "issue"), {}).status_code == 200
    states = dict(ServiceQuote.objects.filter(job=job).values_list("revision", "state"))
    assert states == {1: "superseded", 2: "issued"}
    listing = call(ba, "get", quotes_url(job)).json()["results"]
    assert [q["revision"] for q in listing] == [2, 1] and [q["is_current"] for q in listing] == [True, False]
    assert AuditEvent.objects.filter(action="service_quote_superseded").count() == 1


def test_a_superseded_revision_cannot_be_approved_or_declined(ba: APIClient, job: ServiceJob) -> None:
    issued(ba, job)
    call(ba, "post", quotes_url(job), {"reason": "More work"})
    call(ba, "post", quotes_url(job, 2, "issue"), {})
    at(job, "quoted")
    assert approve(ba, job, 1).status_code == 409
    assert call(ba, "post", quotes_url(job, 1, "decline"), {"reason": "no"}).status_code == 409


# ---- approval --------------------------------------------------------------------------------------------


def quoted_job(ba: APIClient, job: ServiceJob, **extra: Any) -> dict[str, Any]:
    body = issued(ba, job, **extra)
    at(job, "quoted")
    return body


@pytest.mark.parametrize("method", ["in_person", "phone", "message", "written"])
def test_approval_records_who_how_and_when(
    method: str, ba: APIClient, job: ServiceJob, users: dict[str, Any]
) -> None:
    quoted_job(ba, job)
    r = approve(ba, job, 1, method=method, note="Said yes on the call")
    body = r.json()
    assert r.status_code == 200, r.content
    assert body["state"] == "approved" and body["approved_by_name"] == "Kofi Boateng"
    assert body["approval_method"] == method and body["approval_note"] == "Said yes on the call"
    assert body["approved_at"] is not None and body["approval_recorded_by_name"] == users["ba"].full_name
    event = AuditEvent.objects.get(action="service_quote_approved")
    assert event.actor_id == users["ba"].pk
    assert "Kofi" not in str(event.after_values) and "Kofi" not in str(
        event.before_values
    )  # no personal data


def test_bad_approval_input_is_400(ba: APIClient, job: ServiceJob) -> None:
    quoted_job(ba, job)
    assert call(ba, "post", quotes_url(job, 1, "approve"), {"method": "phone"}).status_code == 400
    assert approve(ba, job, 1, approved_by_name="").status_code == 400
    assert approve(ba, job, 1, approved_by_name="x" * 121).status_code == 400
    assert approve(ba, job, 1, method="telepathy").status_code == 400
    assert approve(ba, job, 1, note="n" * 301).status_code == 400
    assert ServiceQuote.objects.get().state == "issued"


def test_approval_needs_an_issued_current_revision_on_a_quoted_job(ba: APIClient, job: ServiceJob) -> None:
    new_quote(ba, job)  # a draft
    at(job, "quoted")
    assert approve(ba, job, 1).status_code == 409
    call(ba, "post", quotes_url(job, 1, "issue"), {})
    at(job, "diagnosing")
    r = approve(ba, job, 1)
    assert r.status_code == 409 and r.json()["code"] == "quote_not_allowed"
    at(job, "quoted")
    assert approve(ba, job, 1).status_code == 200
    again = approve(ba, job, 1)
    assert again.status_code == 409  # already approved


def test_an_expired_quote_cannot_be_approved_but_can_be_replaced(ba: APIClient, job: ServiceJob) -> None:
    quoted_job(ba, job)
    ServiceQuote.objects.update(valid_until=accra_today() - timedelta(days=1))
    shown = call(ba, "get", quotes_url(job, 1)).json()
    assert shown["state"] == "issued" and shown["expired"] is True
    r = approve(ba, job, 1)
    assert r.status_code == 409 and r.json()["code"] == "quote_expired"
    assert ServiceQuote.objects.get().state == "issued"
    # staff re-issue: a new revision supersedes it, and that one can be approved
    assert call(ba, "post", quotes_url(job), {"reason": "Expired, re-issued"}).status_code == 201
    assert call(ba, "post", quotes_url(job, 2, "issue"), {}).status_code == 200
    assert approve(ba, job, 2).status_code == 200


def test_the_last_valid_day_still_counts(ba: APIClient, job: ServiceJob) -> None:
    quoted_job(ba, job)
    ServiceQuote.objects.update(valid_until=accra_today())
    assert approve(ba, job, 1).status_code == 200


def test_verbal_approval_is_off_until_a_threshold_is_set(ba: APIClient, job: ServiceJob) -> None:
    quoted_job(ba, job)
    r = approve(ba, job, 1, method="walk_in_verbal", note="Customer at the counter")
    assert r.status_code == 409 and r.json()["code"] == "verbal_not_allowed"
    assert ServiceQuote.objects.get().state == "issued"


def test_verbal_approval_is_allowed_up_to_the_threshold_with_a_reason(ba: APIClient, job: ServiceJob) -> None:
    ServiceSettings.objects.update_or_create(pk=1, defaults={"verbal_approval_threshold": Decimal("400.00")})
    quoted_job(ba, job)
    no_reason = approve(ba, job, 1, method="walk_in_verbal")
    assert no_reason.status_code == 400 and field_of(no_reason) == "note"
    ok = approve(ba, job, 1, method="walk_in_verbal", note="Small job, customer waiting")
    assert (
        ok.status_code == 200 and ok.json()["approval_method"] == "walk_in_verbal"
    )  # exactly at the threshold


def test_verbal_approval_above_the_threshold_is_refused(ba: APIClient, job: ServiceJob) -> None:
    ServiceSettings.objects.update_or_create(pk=1, defaults={"verbal_approval_threshold": Decimal("399.99")})
    quoted_job(ba, job)
    r = approve(ba, job, 1, method="walk_in_verbal", note="Customer waiting")
    assert r.status_code == 409 and r.json()["code"] == "verbal_not_allowed"
    assert approve(ba, job, 1, method="phone").status_code == 200  # another method is not limited


def test_decline_needs_a_reason_and_an_issued_revision(ba: APIClient, job: ServiceJob) -> None:
    new_quote(ba, job)
    at(job, "quoted")
    assert call(ba, "post", quotes_url(job, 1, "decline"), {"reason": "Too dear"}).status_code == 409  # draft
    call(ba, "post", quotes_url(job, 1, "issue"), {})
    assert call(ba, "post", quotes_url(job, 1, "decline"), {}).status_code == 400
    r = call(ba, "post", quotes_url(job, 1, "decline"), {"reason": "Too dear"})
    assert r.status_code == 200 and r.json()["state"] == "declined"
    assert AuditEvent.objects.filter(action="service_quote_declined").count() == 1
    assert call(ba, "post", quotes_url(job, 1, "decline"), {"reason": "again"}).status_code == 409
    assert approve(ba, job, 1).status_code == 409


def test_a_declined_quote_can_be_followed_by_a_new_revision(ba: APIClient, job: ServiceJob) -> None:
    quoted_job(ba, job)
    call(ba, "post", quotes_url(job, 1, "decline"), {"reason": "Too dear"})
    r = call(
        ba, "post", quotes_url(job), {"reason": "Cheaper option", "lines": [{**LINE, "unit_price": "250.00"}]}
    )
    assert r.status_code == 201 and r.json()["revision"] == 2


# ---- the job guards now read these rows ------------------------------------------------------------------


def test_the_whole_path_to_approval_through_the_api(
    users: dict[str, Any], locations: dict[str, Any], ba: APIClient
) -> None:
    job = make_job(locations, users)  # received, in-house technician assigned
    assert move(ba, job, "diagnosing").status_code == 200
    assert move(ba, job, "quoted").status_code == 409  # no quote yet
    new_quote(ba, job)
    assert move(ba, job, "quoted").status_code == 409  # still a draft
    call(ba, "post", quotes_url(job, 1, "issue"), {})
    assert move(ba, job, "quoted").status_code == 200
    assert move(ba, job, "approved").status_code == 409  # not approved yet
    assert approve(ba, job, 1).status_code == 200
    r = move(ba, job, "approved")
    assert r.status_code == 200 and r.json()["charge"] == "400.00" and r.json()["balance"] == "400.00"
    assert move(ba, job, "in_progress").status_code == 200


def test_work_that_changes_the_price_needs_a_new_approval(
    users: dict[str, Any], locations: dict[str, Any], ba: APIClient
) -> None:
    job = make_job(locations, users)
    move(ba, job, "diagnosing")
    issued(ba, job)
    move(ba, job, "quoted")
    approve(ba, job, 1)
    move(ba, job, "approved")
    move(ba, job, "in_progress")
    assert move(ba, job, "quoted", reason="Board needs replacing").status_code == 200
    stale = move(ba, job, "approved")  # revision 1's approval was given before the price moved
    assert stale.status_code == 409 and stale.json()["code"] == "transition_blocked"
    call(
        ba,
        "post",
        quotes_url(job),
        {"reason": "Board needs replacing", "lines": [{**LINE, "unit_price": "700.00"}]},
    )
    call(ba, "post", quotes_url(job, 2, "issue"), {})
    assert move(ba, job, "approved").status_code == 409  # issued, not approved
    assert approve(ba, job, 2).status_code == 200
    r = move(ba, job, "approved")
    assert r.status_code == 200 and r.json()["charge"] == "700.00"


def test_a_job_cannot_be_approved_on_an_expired_revision_even_if_recorded_earlier(
    users: dict[str, Any], locations: dict[str, Any], ba: APIClient
) -> None:
    job = make_job(locations, users)
    move(ba, job, "diagnosing")
    issued(ba, job)
    move(ba, job, "quoted")
    approve(ba, job, 1)
    # the approval is recorded after the validity ended: the guard from BSV1.3 still refuses it
    ServiceQuote.objects.update(valid_until=accra_today() - timedelta(days=2))
    assert move(ba, job, "approved").status_code == 409


def test_quote_events_appear_on_the_job_timeline(ba: APIClient, job: ServiceJob) -> None:
    quoted_job(ba, job)
    approve(ba, job, 1)
    events = [
        t["data"].get("event")
        for t in call(ba, "get", f"{JOBS}{job.pk}/").json()["timeline"]
        if t["kind"] == "quote"
    ]
    assert events == ["issued", "approved"]


def test_a_quote_never_shows_cost_or_margin(ba: APIClient, job: ServiceJob) -> None:
    body = issued(ba, job)
    text = str(body).lower()
    for word in ("cost", "margin", "vendor_fee"):
        assert word not in text


# ---- concurrency ------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_clerks_approving_one_revision_exactly_one_wins(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = at(make_job(locations, users), JobStatus.DIAGNOSING)
    client = client_as(users["ba"])
    issued(client, job)
    at(job, "quoted")
    barrier = threading.Barrier(2)

    def run(name: str) -> int:
        try:
            c = client_as(users["ba"])
            barrier.wait(timeout=10)
            return int(approve(c, job, 1, approved_by_name=name).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(run, ["Ama", "Kofi"]))
    assert results == [200, 409]
    assert ServiceQuote.objects.get().state == "approved"
    assert AuditEvent.objects.filter(action="service_quote_approved").count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_clerks_starting_a_revision_at_once_make_exactly_one(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    job = at(make_job(locations, users), JobStatus.DIAGNOSING)
    barrier = threading.Barrier(2)

    def run(_: int) -> int:
        try:
            c = client_as(users["ba"])
            barrier.wait(timeout=10)
            return int(new_quote(c, job).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(run, [1, 2]))
    assert results == [201, 409]
    assert list(ServiceQuote.objects.filter(job=job).values_list("revision", flat=True)) == [1]


def test_the_expiry_date_is_in_accra_time(ba: APIClient, job: ServiceJob) -> None:
    """Validity is a calendar day in Africa/Accra, the same day the job and receipts use."""
    quoted_job(ba, job)
    quote = ServiceQuote.objects.get()
    assert quote.issued_at is not None and abs(quote.issued_at - timezone.now()) < timedelta(minutes=1)
    assert quote.valid_until == accra_today() + timedelta(days=14)

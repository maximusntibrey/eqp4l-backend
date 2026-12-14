# mypy: disable-error-code="index, union-attr, arg-type, attr-defined"
# ruff: noqa: F811  (fixtures imported from other test modules)
"""Day 15 reviewer findings FIX-1 to FIX-8."""

import inspect
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.db import connection
from rest_framework.test import APIClient

from audit.models import AuditEvent
from customers import privacy
from customers.models import Customer
from inventory.models import BranchPrice, Item, PriceWindow
from inventory.pricing import accra_today
from reports import render, scheduling
from reports.models import ReportRunLog
from sales import sharing
from sales.models import ReceiptShare
from tests.api import call, client_as
from tests.test_b14_receipt_pdf import item, sold  # noqa: F401
from tests.test_b15_price_requests import URL as PR_URL
from tests.test_b15_price_requests import ask
from tests.test_b15_receipt_shares import PUBLIC, SHARES, share

PUBLIC_PDF = "/api/v1/public/receipts/{}/pdf/"


@pytest.fixture(autouse=True)
def _plain(settings: Any) -> None:
    settings.PDF_COMPRESSION = False


def running_window(item: Item) -> None:
    PriceWindow.objects.create(
        item=item, location=None, min_price=Decimal("50.00"), max_price=Decimal("60.00"),
        starts_on=accra_today(), ends_on=accra_today() + timedelta(days=2), reason="promo",
    )  # fmt: skip


# ---- FIX-1 -------------------------------------------------------------------------------------------------


def test_fix1_submit_ignores_a_running_promotion_minimum(users: dict[str, Any], item: Item) -> None:
    running_window(item)
    ba = client_as(users["ba"])
    # base minimum is 80; a maximum of 70 is below it, whatever the promotion's minimum (50)
    refused = ask(ba, item, proposed_min=None, proposed_max="70.00")
    assert refused.status_code == 400


def test_fix1_approval_without_a_minimum_stores_the_base_minimum(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    running_window(item)
    rid = ask(client_as(users["ba"]), item, proposed_min=None, proposed_max="120.00").json()["id"]
    assert call(client_as(users["sa"]), "POST", f"{PR_URL}{rid}/approve/").status_code == 200
    assert BranchPrice.objects.get(item=item, location=locations["a"]).min_price == Decimal("80.00")


def test_fix1_a_branch_override_is_the_reference_when_there_is_one(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    BranchPrice.objects.create(
        item=item, location=locations["a"], min_price=Decimal("85.00"), max_price=Decimal("99.00"), reason="r"
    )
    running_window(item)
    rid = ask(client_as(users["ba"]), item, proposed_min=None, proposed_max="120.00").json()["id"]
    call(client_as(users["sa"]), "POST", f"{PR_URL}{rid}/approve/")
    assert BranchPrice.objects.get(item=item, location=locations["a"]).min_price == Decimal("85.00")


# ---- FIX-2 / FIX-5 -----------------------------------------------------------------------------------------


WHITELIST = {
    "kind", "shop", "branch", "sale_reference", "sold_at", "staff_name", "customer", "payment_method",
    "lines", "total", "original_receipt",
}  # fmt: skip


def test_fix2_public_view_and_pdf_carry_the_seller_name_but_not_the_login(
    sold: dict[str, Any], users: dict[str, Any]
) -> None:
    token = share(sold["ba"], sold["number"]).json()["token"]
    data = APIClient().get(PUBLIC.format(token)).json()["snapshot"]
    assert set(data) <= WHITELIST and data["staff_name"] == users["ba"].full_name
    login = users["ba"].login_id
    assert login not in json.dumps(data)
    pdf = APIClient().get(PUBLIC_PDF.format(token)).content.replace(rb"\(", b"(").replace(rb"\)", b")")
    assert users["ba"].full_name.encode() in pdf and login.encode() not in pdf


def test_fix2_the_whitelist_drops_unknown_keys_and_internal_fields(db: Any) -> None:
    snap = {"kind": "receipt", "staff": "USR-0009", "staff_name": "Kofi", "secret_note": "x",
            "customer": {"name": "A", "phone": "1", "email": "e"}, "lines": [{"sku": "S", "item_name": "n",
            "category": "c", "attributes": [], "quantity": 1, "unit_price": "1.00", "line_total": "1.00",
            "internal": "z"}], "total": "1.00"}  # fmt: skip
    out = sharing.public_snapshot(snap)
    assert set(out) <= WHITELIST and "internal" not in out["lines"][0] and out["customer"] == {"name": "A"}


def test_fix5_the_renderer_does_no_database_access_and_the_caller_resolves_the_name(
    users: dict[str, Any], db: Any
) -> None:
    assert "accounts.models" not in inspect.getsource(render) and "objects" not in inspect.getsource(
        render.receipt_pdf
    )
    from sales.receipts import with_staff_name

    old = {"kind": "receipt", "staff": users["ba"].login_id, "sold_at": "2026-12-04T10:00:00+00:00"}
    assert with_staff_name(old)["staff_name"] == users["ba"].full_name
    assert "staff_name" not in old  # the frozen snapshot is not rewritten
    assert with_staff_name({"staff": "USR-9999"})["staff_name"] == ""
    # the public view of an old snapshot also gets the looked-up name
    assert sharing.public_snapshot(old)["staff_name"] == users["ba"].full_name


# ---- FIX-3 -------------------------------------------------------------------------------------------------


def test_fix3_erasing_a_customer_revokes_their_receipt_links(
    sold: dict[str, Any], users: dict[str, Any]
) -> None:
    tokens = [share(sold["ba"], sold["number"]).json()["token"] for _ in range(2)]
    assert all(APIClient().get(PUBLIC.format(t)).status_code == 200 for t in tokens)
    customer = Customer.objects.get()
    privacy.erase_customer(customer.pk, reason="request")
    assert all(APIClient().get(PUBLIC.format(t)).status_code == 404 for t in tokens)
    assert all(APIClient().get(PUBLIC_PDF.format(t)).status_code == 404 for t in tokens)
    assert not ReceiptShare.objects.filter(revoked_at__isnull=True).exists()
    event = AuditEvent.objects.get(action="customer_shares_revoked")
    assert event.target_ref == customer.reference and event.after_values["count"] == 2


# ---- FIX-4 -------------------------------------------------------------------------------------------------


def test_fix4_the_miss_counter_is_in_the_database_not_a_per_process_cache(
    sold: dict[str, Any], settings: Any
) -> None:
    from django.core.cache import cache

    from sales.models import PublicMiss

    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "public_miss": "3/min"}
    for i in range(3):
        assert APIClient().get(PUBLIC.format(f"{i:022d}")).status_code == 404
    cache.clear()  # a worker restart or another worker's cache changes nothing
    assert sum(PublicMiss.objects.values_list("count", flat=True)) == 3
    assert APIClient().get(PUBLIC.format("Z" * 22)).status_code == 429


@pytest.mark.django_db(transaction=True)
def test_fix4_parallel_misses_are_all_counted(settings: Any) -> None:
    from sales.models import PublicMiss

    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "public_miss": "1000/min"}
    barrier = threading.Barrier(8)

    def go(i: int) -> int:
        barrier.wait()
        try:
            return int(APIClient().get(PUBLIC.format(f"{i:022d}")).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(8) as pool:
        codes = [f.result() for f in [pool.submit(go, i) for i in range(8)]]
    assert codes == [404] * 8
    assert sum(PublicMiss.objects.values_list("count", flat=True)) == 8


# ---- FIX-7 / FIX-8 -----------------------------------------------------------------------------------------

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


@pytest.mark.django_db(transaction=True)
def test_fix7_two_scheduler_runs_at_once_make_every_report_exactly_once(locations: dict[str, Any]) -> None:
    from reports.models import GeneratedReport

    barrier = threading.Barrier(2)

    def go() -> dict[str, int]:
        barrier.wait()
        try:
            return scheduling.run_due(NOW)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = [f.result() for f in [pool.submit(go), pool.submit(go)]]
    expected = len(scheduling.due_periods(NOW)) * 3
    assert sum(max(r["created"], 0) for r in results) == expected
    assert GeneratedReport.objects.count() == expected * 3
    assert all(r["failed"] == 0 for r in results)


def test_fix7_the_lock_is_transaction_scoped() -> None:
    assert "pg_try_advisory_xact_lock" in inspect.getsource(scheduling)
    assert "pg_try_advisory_lock(" not in inspect.getsource(scheduling)


def test_fix8_a_still_failing_target_has_one_failure_row_per_day(
    locations: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(**kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(scheduling, "build_sales_report", broken)
    first = scheduling.run_due(NOW)["failed"]
    for _ in range(3):
        scheduling.run_due(NOW)
    assert ReportRunLog.objects.filter(status="failed").count() == first  # not 4 x first


# ---- FIX-6 -------------------------------------------------------------------------------------------------


def test_fix6_replaying_a_revoke_and_a_create_after_the_revoke(sold: dict[str, Any]) -> None:
    key = uuid.uuid4()
    created = call(sold["ba"], "POST", SHARES.format(sold["number"]), {"channel": "link"}, key=key)
    token, sid = created.json()["token"], created.json()["id"]
    revoke_key = uuid.uuid4()
    url = SHARES.format(sold["number"]) + f"{sid}/revoke/"
    first = call(sold["ba"], "POST", url, key=revoke_key)
    again = call(sold["ba"], "POST", url, key=revoke_key)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert AuditEvent.objects.filter(action="receipt_share_revoked").count() == 1
    replay = call(sold["ba"], "POST", SHARES.format(sold["number"]), {"channel": "link"}, key=key)
    assert replay.status_code == 201 and replay.json()["token"] == token  # the stored answer
    assert ReceiptShare.objects.count() == 1
    assert APIClient().get(PUBLIC.format(token)).status_code == 404  # but the link stays dead

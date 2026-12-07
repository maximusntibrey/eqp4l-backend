"""X14.2 customer scope and PII; X15.1 customer PII leak test (audit before/after, logs, Sentry, URLs,
exports).

One recognisable customer (name, phone, e-mail) goes through a sale, an edit, a cancel, a receipt download and
share, a report, an erase and an export. Nothing personal may appear anywhere it is not meant to."""

import io
import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connection
from django.urls import get_resolver

from audit.models import AuditEvent
from customers.models import Customer
from inventory.models import Item, ItemPrice
from notifications.models import Notification
from sales.models import Sale
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock
from tests.test_b14_price_audit import at_branch

NAME, PHONE_LOCAL, PHONE_E164, EMAIL = (
    "Zanzibar Quill",
    "0244987654",
    "+233244987654",
    "zanzibar.quill@example.org",
)
SECRETS = (NAME, "Zanzibar", "Quill", PHONE_LOCAL, "244987654", PHONE_E164, EMAIL)
CUSTOMER = {"name": NAME, "phone": PHONE_LOCAL, "email": EMAIL}
CUSTOMERS = "/api/v1/customers/"


@pytest.fixture
def item(locations: dict[str, Any]) -> Item:
    row = Item.objects.create(
        sku="SKU-PII", name="PII item", category=factories.category("Laptop"), status="active"
    )
    ItemPrice.objects.create(item=row, min_price=Decimal("80.00"), max_price=Decimal("100.00"))
    stock(locations["a"], row, 50)
    stock(locations["b"], row, 50)
    return row


def sell(client: Any, item: Item, customer: dict[str, Any] | None = None) -> Any:
    body = {
        "payment_method": "cash",
        "customer": customer or CUSTOMER,
        "lines": [{"item_id": item.pk, "quantity": 1}],
    }
    return call(client, "POST", "/api/v1/sales/", body)


def leaks(text: str) -> list[str]:
    return [s for s in SECRETS if s.lower() in text.lower()]


# ---- X14.2: who may reach a customer -----------------------------------------------------------------------


@pytest.fixture
def world(users: dict[str, Any], locations: dict[str, Any], item: Item, make_user: Any) -> dict[str, Any]:
    ba_a = client_as(users["ba"])
    sale = sell(ba_a, item)
    assert sale.status_code == 201, sale.content
    return {
        "customer_id": sale.json()["customer"]["id"],
        "clients": {
            "sa": client_as(users["sa"]),
            "wa": client_as(users["wa"]),
            "ba_a": ba_a,
            "ba_b": client_as(make_user("branch_admin", "b")),
            "fs_a": at_branch(users, "fs", locations["a"]),
            "fs_b": at_branch(users, "fs", locations["b"]),
            "cw": client_as(users["cw"]),
        },
    }


# role -> (list sees it, detail, history, edit)
EXPECTED = {
    "sa": (True, 200, 200, 200),
    "wa": (True, 200, 200, 200),
    "ba_a": (True, 200, 200, 403),
    "ba_b": (False, 404, 404, 403),
    "fs_a": (True, 200, 200, 403),
    "fs_b": (False, 404, 404, 403),
    "cw": (None, 403, 403, 403),
}


@pytest.mark.parametrize("who", list(EXPECTED))
def test_the_role_by_customer_endpoint_matrix(who: str, world: dict[str, Any]) -> None:
    listed, detail, history, edit = EXPECTED[who]
    client, cid = world["clients"][who], world["customer_id"]
    response = client.get(CUSTOMERS)
    if listed is None:
        assert response.status_code == 403
    else:
        assert response.status_code == 200
        assert (cid in [r["id"] for r in response.json()["results"]]) is listed
    assert client.get(f"{CUSTOMERS}{cid}/").status_code == detail
    assert client.get(f"{CUSTOMERS}{cid}/sales/").status_code == history
    assert call(client, "PATCH", f"{CUSTOMERS}{cid}/", {"name": "Changed"}).status_code == edit


@pytest.mark.parametrize("who", ["ba_b", "fs_b"])
def test_another_branch_gets_no_hint_that_the_customer_exists(who: str, world: dict[str, Any]) -> None:
    client = world["clients"][who]
    missing = client.get(f"{CUSTOMERS}999999/")
    for url in (f"{CUSTOMERS}{world['customer_id']}/", f"{CUSTOMERS}{world['customer_id']}/sales/"):
        answer = client.get(url)
        assert answer.status_code == 404 and not leaks(answer.content.decode())
    assert client.get(f"{CUSTOMERS}{world['customer_id']}/").json() == missing.json()
    for term in (PHONE_LOCAL, NAME, "Quill", EMAIL):  # searching by the person's details finds nothing
        found = client.get(CUSTOMERS, {"search": term})
        assert found.status_code == 200 and found.json()["results"] == []


def test_history_shows_only_the_branchs_own_sales(
    world: dict[str, Any], users: dict[str, Any], item: Item, locations: dict[str, Any]
) -> None:
    assert sell(world["clients"]["fs_b"], item).status_code == 201  # the same person buys at branch B too
    cid = world["customer_id"]
    mine = world["clients"]["ba_a"].get(f"{CUSTOMERS}{cid}/sales/").json()
    theirs = world["clients"]["fs_b"].get(f"{CUSTOMERS}{cid}/sales/").json()
    assert mine["summary"]["sales_count"] == 1 and theirs["summary"]["sales_count"] == 1
    assert world["clients"]["sa"].get(f"{CUSTOMERS}{cid}/sales/").json()["summary"]["sales_count"] == 2
    assert Customer.objects.count() == 1  # one person, one record


@pytest.mark.django_db(transaction=True)
def test_a_burst_of_sales_with_one_new_phone_in_mixed_formats_makes_one_customer(
    users: dict[str, Any], item: Item
) -> None:
    formats = [PHONE_LOCAL, "+233 24 498 7654", "0244 987 654", "00233244987654"]
    barrier = threading.Barrier(len(formats))

    def go(number: str) -> int:
        client = client_as(users["ba"])
        barrier.wait()
        try:
            return int(sell(client, item, {"name": NAME, "phone": number}).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(len(formats)) as pool:
        codes = [f.result() for f in [pool.submit(go, n) for n in formats]]
    assert codes == [201] * len(formats)
    assert Customer.objects.count() == 1 and Sale.objects.count() == len(formats)


# ---- X15.1: where personal data must never appear -----------------------------------------------------


@pytest.fixture
def traffic(
    world: dict[str, Any], users: dict[str, Any], item: Item, caplog: pytest.LogCaptureFixture, settings: Any
) -> dict[str, Any]:
    """The whole life of one customer's data, with every log captured."""
    settings.PDF_COMPRESSION = False
    caplog.set_level(logging.DEBUG)
    ba, sa = world["clients"]["ba_a"], world["clients"]["sa"]
    cid = world["customer_id"]
    sale = sell(ba, item).json()  # a second sale by the same customer
    call(ba, "POST", f"/api/v1/sales/{sale['id']}/cancel/", {"reason": "Customer returned it"})
    call(
        sa,
        "PATCH",
        f"{CUSTOMERS}{cid}/",
        {"name": "Zanzibar Quill-Jones", "email": "new.zanzibar@example.org"},
    )
    number = sale["receipt_number"]
    ba.get(f"/api/v1/receipts/{number}/pdf/")
    shared = call(
        ba, "POST", f"/api/v1/receipts/{number}/shares/", {"channel": "email", "email": EMAIL}
    ).json()
    call(ba, "POST", f"/api/v1/receipts/{number}/shares/", {"channel": "link"})
    # refused and failing requests, which log and answer with messages
    sell(ba, item, {"name": NAME, "phone": "12"})
    sell(ba, item, {"name": NAME, "phone": PHONE_LOCAL, "email": "bad-" + EMAIL.replace("@", "")})
    call(ba, "PATCH", f"{CUSTOMERS}{cid}/", {"name": NAME})
    world["clients"]["ba_b"].get(f"{CUSTOMERS}{cid}/")
    ba.get(f"/api/v1/receipts/{number}/pdf/")
    call_command("run_scheduled_reports", "--now", "2026-12-07T10:00:00+00:00", stdout=io.StringIO())
    call_command("customer_export", "CUS-" + f"{cid:06d}", stdout=io.StringIO())
    call_command(
        "customer_erase", "CUS-" + f"{cid:06d}", "--reason", "Customer request", stdout=io.StringIO()
    )
    return {"share": shared, "number": number}


def test_audit_rows_never_hold_the_customers_details(traffic: dict[str, Any]) -> None:
    assert AuditEvent.objects.count() > 10
    text = " ".join(
        f"{e.action} {e.target_type} {e.target_ref} {e.before_values} {e.after_values} {e.user_agent}"
        for e in AuditEvent.objects.all()
    )
    assert leaks(text) == []
    for event in AuditEvent.objects.filter(
        action__in=["customer_updated", "customer_erased", "receipt_shared"]
    ):
        assert not re.search(r"\+?\d{9,}", json.dumps([event.before_values, event.after_values]))


def test_the_logs_never_hold_the_customers_details(
    traffic: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    records = [*caplog.get_records("setup"), *caplog.records]  # the traffic ran in the fixture setup phase
    assert len(records) > 3  # something was logged
    assert leaks(" ".join(f"{r.name} {r.getMessage()} {r.exc_text or ''}" for r in records)) == []


def test_notifications_hold_no_customer_details(traffic: dict[str, Any]) -> None:
    text = json.dumps(list(Notification.objects.values_list("type", "payload")))
    assert leaks(text) == []


def test_error_messages_do_not_echo_the_details(world: dict[str, Any], item: Item) -> None:
    ba = world["clients"]["ba_a"]
    bad = [
        sell(ba, item, {"name": NAME, "phone": "12" + PHONE_LOCAL[2:5]}),
        sell(ba, item, {"name": NAME, "phone": PHONE_LOCAL, "email": "nope"}),
        sell(ba, item, {"name": "", "phone": PHONE_LOCAL}),
        call(ba, "PATCH", f"{CUSTOMERS}{world['customer_id']}/", {"name": "x"}),
        world["clients"]["cw"].get(f"{CUSTOMERS}{world['customer_id']}/"),
        world["clients"]["ba_b"].get(f"{CUSTOMERS}{world['customer_id']}/"),
    ]
    for response in bad:
        assert response.status_code >= 400
        assert PHONE_LOCAL not in response.content.decode() and PHONE_E164 not in response.content.decode()
        assert NAME not in response.content.decode() and EMAIL not in response.content.decode()


def test_no_url_pattern_carries_a_customers_details() -> None:
    patterns = [str(p.pattern) for p in get_resolver().url_patterns]
    flat = json.dumps(patterns)
    assert "phone" not in flat.lower() and "email" not in flat.lower()
    customer_routes = [p for p in _all_routes() if "customers" in p]
    assert customer_routes and all(
        re.search(r"<int:id>", r) or r.endswith("customers/") for r in customer_routes
    )


def _all_routes() -> list[str]:
    out: list[str] = []

    def walk(resolver: Any, prefix: str) -> None:
        for entry in resolver.url_patterns:
            text = prefix + str(entry.pattern)
            if hasattr(entry, "url_patterns"):
                walk(entry, text)
            else:
                out.append(text)

    walk(get_resolver(), "")
    return out


def test_exports_never_hold_the_customers_details(
    traffic: dict[str, Any], world: dict[str, Any], users: dict[str, Any]
) -> None:
    sa = world["clients"]["sa"]
    params = {"date_from": "2026-01-01", "date_to": "2026-12-31"}
    for fmt in ("json", "csv", "xlsx", "pdf"):
        query = dict(params) if fmt == "json" else {**params, "export": fmt}
        response = sa.get("/api/v1/reports/sales/", query)
        assert response.status_code == 200
        body = response.content
        if fmt == "xlsx":  # a zip: read its text parts
            import zipfile

            body = b" ".join(
                zipfile.ZipFile(io.BytesIO(body)).read(n)
                for n in zipfile.ZipFile(io.BytesIO(body)).namelist()
            )
        assert leaks(body.decode("utf-8", "ignore")) == [], fmt
    from reports.models import GeneratedReport

    for row in GeneratedReport.objects.filter(file_format="csv")[:20]:
        assert leaks(bytes(row.content).decode("utf-8-sig")) == []
    for key in ("ba_a", "sa"):
        listing = world["clients"][key].get("/api/v1/report-history/").content.decode()
        assert leaks(listing) == []
    # the audit log API and its CSV export
    for url in ("/api/v1/activity-log/", "/api/v1/activity-log/export/"):
        assert leaks(sa.get(url).content.decode()) == [], url


def test_the_public_receipt_and_its_pdf_hold_the_name_only(
    world: dict[str, Any], item: Item, settings: Any
) -> None:
    from rest_framework.test import APIClient

    settings.PDF_COMPRESSION = False
    ba = world["clients"]["ba_a"]
    number = sell(ba, item).json()["receipt_number"]
    token = call(ba, "POST", f"/api/v1/receipts/{number}/shares/", {"channel": "link"}).json()["token"]
    public = APIClient().get(f"/api/v1/public/receipts/{token}/")
    pdf = APIClient().get(f"/api/v1/public/receipts/{token}/pdf/")
    assert set(leaks(public.content.decode())) <= {NAME, "Zanzibar", "Quill"}  # the name only
    assert PHONE_LOCAL not in public.content.decode() and EMAIL not in public.content.decode()
    assert b"244987654" not in pdf.content and EMAIL.encode() not in pdf.content


def test_the_error_monitor_is_set_to_collect_no_bodies_user_details_or_variables(settings: Any) -> None:
    config = settings.SENTRY_DATA_COLLECTION
    assert (
        config["http_bodies"] == []
        and config["user_info"] is False
        and config["stack_frame_variables"] is False
    )
    assert config["cookies"] == {"mode": "off"}
    source = (settings.BASE_DIR / "config" / "settings.py").read_text(encoding="utf-8")
    assert "data_collection=SENTRY_DATA_COLLECTION" in source


def test_a_captured_error_event_carries_no_request_body(
    world: dict[str, Any], item: Item, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentry_sdk = pytest.importorskip("sentry_sdk")
    from sentry_sdk.transport import Transport

    events: list[dict[str, Any]] = []

    class Capture(Transport):
        def capture_envelope(self, envelope: Any) -> None:
            for part in envelope.items:
                if part.headers.get("type") == "event":
                    events.append(part.payload.json)

    sentry_sdk.init(
        dsn="http://key@localhost/1", transport=Capture(), data_collection=settings.SENTRY_DATA_COLLECTION
    )
    try:

        def boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("forced failure")

        monkeypatch.setattr("sales.views.services.record_sale", boom)
        client = world["clients"]["ba_a"]
        client.raise_request_exception = False
        response = sell(client, item)
        sentry_sdk.flush()
    finally:
        sentry_sdk.init()  # switch it off again
    assert response.status_code == 500
    assert events, "the error reached the monitor"
    assert leaks(json.dumps(events)) == []

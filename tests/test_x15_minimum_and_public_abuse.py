"""X14.1 (completed) and X15.2: the minimum never leaks through receipts, shares, reports, history, price
requests and the public API; public links and the public API resist abuse (expiry, revoke, brute force,
enumeration)."""

import io
import json
import logging
import zipfile
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditEvent
from inventory.models import BranchPrice, Item, ItemPrice, PriceWindow
from reports.scheduling import run_due
from sales.models import ReceiptShare
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock
from tests.test_b14_price_audit import at_branch

BASE_MIN, A_MIN, B_MIN, PROMO_MIN = "73.17", "68.41", "61.37", "51.29"
ALL_MINS = (BASE_MIN, A_MIN, B_MIN, PROMO_MIN)
PUBLIC = "/api/v1/public/receipts/{}/"


@pytest.fixture(autouse=True)
def _plain(settings: Any) -> None:
    settings.PDF_COMPRESSION = False


@pytest.fixture
def world(users: dict[str, Any], locations: dict[str, Any]) -> dict[str, Any]:
    item = Item.objects.create(
        sku="SKU-LK2",
        name="Leak two",
        category=factories.category("Laptop"),
        status="active",
        show_on_website=True,
    )
    ItemPrice.objects.create(item=item, min_price=Decimal(BASE_MIN), max_price=Decimal("100.00"))
    BranchPrice.objects.create(
        item=item, location=locations["a"], min_price=Decimal(A_MIN), max_price=Decimal("99.00"), reason="r"
    )
    BranchPrice.objects.create(
        item=item, location=locations["b"], min_price=Decimal(B_MIN), max_price=Decimal("98.00"), reason="r"
    )
    stock(locations["a"], item, 30)
    stock(locations["b"], item, 30)
    PriceWindow.objects.create(
        item=item,
        location=locations["b"],
        min_price=Decimal(PROMO_MIN),
        max_price=Decimal("70.00"),
        starts_on=timezone.now().date() + timedelta(days=30),
        ends_on=timezone.now().date() + timedelta(days=31),
        reason="later",
    )
    sale = call(
        at_branch(users, "ba", locations["a"]),
        "POST",
        "/api/v1/sales/",
        {
            "payment_method": "cash",
            "customer": {"name": "Ama Mensah", "phone": "0244123456"},
            "lines": [{"item_id": item.pk, "quantity": 1, "unit_price": "90.00"}],
        },
    )
    assert sale.status_code == 201, sale.content
    return {"item": item, "sale": sale.json(), "number": sale.json()["receipt_number"]}


def text_of(response: Any) -> str:
    body = response.content
    if body[:2] == b"PK":
        archive = zipfile.ZipFile(io.BytesIO(body))
        body = b" ".join(archive.read(n) for n in archive.namelist())
    return body.decode("utf-8", "ignore")


def seen_by(client: Any, world: dict[str, Any], users: dict[str, Any]) -> str:
    """Everything the new Sprint 3 endpoints return to this caller."""
    number = world["number"]
    out = ""
    out += text_of(client.get(f"/api/v1/sales/{world['sale']['id']}/receipts/"))
    out += text_of(client.get(f"/api/v1/receipts/{number}/pdf/"))
    created = call(client, "POST", f"/api/v1/receipts/{number}/shares/", {"channel": "link"})
    out += text_of(created)
    out += text_of(client.get(f"/api/v1/receipts/{number}/shares/"))
    if created.status_code == 201:
        token = created.json()["token"]
        out += text_of(APIClient().get(PUBLIC.format(token))) + text_of(
            APIClient().get(PUBLIC.format(token) + "pdf/")
        )
    return out


@pytest.mark.parametrize("who", ["fs", "ba", "sa"])
def test_receipts_and_shares_never_carry_a_minimum(
    who: str, world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    client = at_branch(users, who, locations["a"])
    dump = seen_by(client, world, users)
    assert len(dump) > 500
    for low in ALL_MINS:
        assert low not in dump, (who, low)
    assert "discount" not in dump.lower() and "min_price" not in dump


@pytest.mark.parametrize("fmt", ["json", "csv", "xlsx", "pdf"])
def test_reports_never_carry_a_minimum(
    fmt: str, world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    query = {"date_from": "2026-01-01", "date_to": "2026-12-31", **({} if fmt == "json" else {"export": fmt})}
    for client in (client_as(users["sa"]), at_branch(users, "ba", locations["a"])):
        dump = text_of(client.get("/api/v1/reports/sales/", query))
        assert len(dump) > 100
        for low in ALL_MINS:
            assert low not in dump
    stock_report = text_of(client_as(users["wa"]).get("/api/v1/reports/stock/", query))
    assert all(low not in stock_report for low in ALL_MINS)


def test_report_history_never_carries_a_minimum(
    world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    from reports.models import GeneratedReport

    run_due(timezone.now())
    assert GeneratedReport.objects.exists()
    for row in GeneratedReport.objects.all():
        dump = (
            bytes(row.content).decode("utf-8", "ignore")
            if row.file_format != "xlsx"
            else text_of(type("R", (), {"content": bytes(row.content)})())
        )
        assert all(low not in dump for low in ALL_MINS)
    ba = at_branch(users, "ba", locations["a"])
    assert all(low not in text_of(ba.get("/api/v1/report-history/")) for low in ALL_MINS)


def test_the_public_catalogue_and_promotions_never_carry_a_minimum(
    world: dict[str, Any], locations: dict[str, Any]
) -> None:
    for branch in (None, locations["a"].pk, locations["b"].pk):
        dump = text_of(APIClient().get("/api/v1/public/items/", {"branch_id": branch} if branch else {}))
        assert "SKU-LK2" in dump and all(low not in dump for low in ALL_MINS)
        assert "min_price" not in dump and "average_cost" not in dump


def test_price_requests_show_a_branch_admin_only_what_they_typed_and_the_own_branch(
    world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any], make_user: Any
) -> None:
    ba_a, ba_b = client_as(users["ba"]), client_as(make_user("branch_admin", "b"))
    item = world["item"]
    mine = call(
        ba_a,
        "POST",
        "/api/v1/price-requests/",
        {"item_id": item.pk, "proposed_max": "110.00", "proposed_min": "75.55", "reason": "r"},
    )
    assert mine.status_code == 201
    for client in (ba_a, ba_b):
        dump = text_of(client.get("/api/v1/price-requests/")) + text_of(client.get("/api/v1/notifications/"))
        assert all(low not in dump for low in ALL_MINS)
    assert ba_b.get("/api/v1/price-requests/").json()["count"] == 0
    # windows are for SA and WA only
    for who in (ba_a, at_branch(users, "fs", locations["a"])):
        assert who.get(f"/api/v1/items/{item.pk}/price-windows/").status_code == 403


# ---- X15.2: abuse of public links and the public API -------------------------------------------------------


def share(client: Any, number: str) -> dict[str, Any]:
    response = call(client, "POST", f"/api/v1/receipts/{number}/shares/", {"channel": "link"})
    assert response.status_code == 201
    return dict(response.json())


def test_a_receipt_number_or_sequence_is_not_a_key(world: dict[str, Any], users: dict[str, Any]) -> None:
    share(client_as(users["ba"]), world["number"])
    for guess in (world["number"], "RCP-000001", "1", "0" * 22, "A" * 22):
        assert APIClient().get(PUBLIC.format(guess)).status_code == 404
        assert APIClient().get(PUBLIC.format(guess) + "pdf/").status_code == 404


def test_tokens_are_random_and_only_a_hash_is_stored_or_logged(
    world: dict[str, Any], users: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    ba = client_as(users["ba"])
    tokens = [share(ba, world["number"])["token"] for _ in range(20)]
    assert len(set(tokens)) == 20 and all(len(t) == 22 for t in tokens)
    assert all(not a.startswith(b[:8]) for a in tokens[1:] for b in tokens[:1])  # no shared prefix pattern
    stored = json.dumps(list(ReceiptShare.objects.values_list("token_hash", flat=True)))
    audit = json.dumps(list(AuditEvent.objects.values_list("before_values", "after_values")), default=str)
    for token in tokens:
        assert token not in stored and token not in audit and token not in caplog.text
        APIClient().get(PUBLIC.format(token))
    assert all(t not in caplog.text for t in tokens)


def test_a_token_opens_only_its_own_receipt(
    world: dict[str, Any], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    second = call(
        ba,
        "POST",
        "/api/v1/sales/",
        {
            "payment_method": "cash",
            "customer": {"name": "Kofi", "phone": "0201234567"},
            "lines": [{"item_id": world["item"].pk, "quantity": 1}],
        },
    ).json()
    token = share(ba, world["number"])["token"]
    data = APIClient().get(PUBLIC.format(token)).json()
    assert data["number"] == world["number"] and second["receipt_number"] not in json.dumps(data)


def test_expired_and_revoked_links_are_refused_on_both_public_routes_with_one_answer(
    world: dict[str, Any], users: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    live, old, cut = (share(ba, world["number"]) for _ in range(3))
    past = timezone.now() - timedelta(days=5)
    ReceiptShare.objects.filter(pk=old["id"]).update(created_at=past, expires_at=past + timedelta(hours=72))
    call(ba, "POST", f"/api/v1/receipts/{world['number']}/shares/{cut['id']}/revoke/")
    answers = [
        APIClient().get(PUBLIC.format(t["token"]) + suffix) for t in (old, cut) for suffix in ("", "pdf/")
    ]
    unknown = APIClient().get(PUBLIC.format("B" * 22))
    assert {a.status_code for a in answers} == {404} and all(a.json() == unknown.json() for a in answers)
    assert APIClient().get(PUBLIC.format(live["token"])).status_code == 200


def test_brute_force_is_blocked_across_both_routes_and_recovers(
    world: dict[str, Any], users: dict[str, Any], settings: Any
) -> None:
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "public_miss": "6/min"}
    token = share(client_as(users["ba"]), world["number"])["token"]
    codes = []
    for i in range(10):
        codes.append(APIClient().get(PUBLIC.format(f"{i:022d}") + ("pdf/" if i % 2 else "")).status_code)
    assert codes[:6] == [404] * 6 and set(codes[6:]) == {429}
    blocked = APIClient().get(PUBLIC.format(token))
    assert blocked.status_code == 429 and "Retry-After" in blocked
    from sales.models import PublicMiss

    PublicMiss.objects.all().delete()  # the window passes
    assert APIClient().get(PUBLIC.format(token)).status_code == 200


def test_public_routes_are_read_only_and_need_no_cookie_or_csrf(
    world: dict[str, Any], users: dict[str, Any]
) -> None:
    token = share(client_as(users["ba"]), world["number"])["token"]
    anon = APIClient(enforce_csrf_checks=True)
    for method in ("post", "put", "patch", "delete"):
        assert getattr(anon, method)(PUBLIC.format(token), {}, format="json").status_code in (401, 403, 405)
    ok = anon.get(PUBLIC.format(token))
    assert ok.status_code == 200 and "Set-Cookie" not in ok  # no session is started for a public view


def test_the_public_catalogue_resists_hostile_input(world: dict[str, Any], settings: Any) -> None:
    anon = APIClient()
    for params in (
        {"q": "' OR 1=1 --"},
        {"q": "%" * 500},
        {"page_size": "100000"},
        {"page": "-3"},
        {"branch_id": "999999999999999999999"},
        {"category_id": "x"},
        {"attr[ram]": "' ; DROP TABLE inventory_item;--"},
        {"in_stock": "maybe"},
    ):
        response = anon.get("/api/v1/public/items/", params)
        assert response.status_code in (200, 400, 404), (params, response.status_code)
    assert anon.get("/api/v1/public/items/", {"page_size": "100000"}).json().get("page_size", 100) <= 100
    for method in ("post", "put", "patch", "delete"):
        assert getattr(anon, method)("/api/v1/public/items/", {}, format="json").status_code in (
            401,
            403,
            405,
        )
    assert Item.objects.count() == 1  # nothing was dropped or changed


def test_the_public_catalogue_is_throttled_per_address_not_per_user(
    world: dict[str, Any], settings: Any
) -> None:
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "public": "4/min"}
    codes = [APIClient().get("/api/v1/public/items/").status_code for _ in range(7)]
    assert codes == [200] * 4 + [429] * 3
    assert APIClient(REMOTE_ADDR="10.8.8.8").get("/api/v1/public/items/").status_code == 200

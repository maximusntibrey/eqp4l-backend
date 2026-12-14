"""O4.5: concurrency load tests at staging data volume: assignments (dispatches), sales and receipts.

Small by default so the normal check keeps the harness honest; the staging-volume run is
`LOAD_TEST=1 LOAD_ITEMS=3000 LOAD_WORKERS=24 LOAD_HOT_STOCK=50 pytest tests/test_o4_5_load.py -s --no-cov`.
Every scenario runs through the whole request stack (in-process) with one logged-in client and one
database connection per worker, and ends with the whole-database reconciliation (no negative bucket,
reserved within on_hand, every balance equal to its ledger rows). Nothing may answer 5xx; a contended
last unit goes to exactly one caller."""

from decimal import Decimal
from typing import Any

import pytest
from django.db.models import Sum
from rest_framework.test import APIClient

from inventory.models import Item, ItemCost, ItemPrice, ItemStatus, StockBalance
from sales.models import Sale
from stock_ledger.models import MovementType, StockMovement
from tests import factories
from tests.api import call
from tests.load_harness import (
    FULL_RUN,
    HOT_STOCK,
    ITEMS,
    WORKERS,
    Report,
    clients_for,
    reconcile,
    run_concurrent,
    seed_volume,
)
from tests.test_b6_sales import stock

pytestmark = [pytest.mark.django_db(transaction=True)]
SALES = "/api/v1/sales/"
GRN = "/api/v1/goods-receipts/"
TRF = "/api/v1/dispatches/"
ATTEMPTS = HOT_STOCK * 4  # four times more buyers than units


def hot_item(sku: str, price: str = "75.00") -> Item:
    item = Item.objects.create(
        sku=sku, name=sku, category=factories.category("Laptop"), status=ItemStatus.ACTIVE
    )
    ItemPrice.objects.create(item=item, min_price=Decimal("60.00"), max_price=Decimal(price))
    return item


def sale_body(lines: list[tuple[Item, int]]) -> dict[str, Any]:
    return {
        "payment_method": "cash",
        "customer": {"name": "Load Buyer", "phone": "0244123456"},
        "lines": [{"item_id": i.pk, "quantity": q} for i, q in lines],
    }


def work_at(client: APIClient, branch: Any) -> APIClient:
    assert call(client, "PUT", "/api/v1/working-branch/", {"branch_id": branch.pk}).status_code == 200
    return client


def say(report: Report) -> None:
    print(f"\nO4.5 {report.line()}")  # shown with -s; the numbers go into the RUNBOOK


def on_hand(location: Any, item: Item) -> int:
    row = StockBalance.objects.filter(location=location, item=item).first()
    return row.on_hand if row else 0


def reserved(location: Any, item: Item) -> int:
    row = StockBalance.objects.filter(location=location, item=item).first()
    return row.reserved if row else 0


@pytest.fixture
def volume(locations: dict[str, Any]) -> list[Item]:
    return seed_volume(locations, ITEMS)


# ---- sales ------------------------------------------------------------------------------------------------


def test_sales_of_a_scarce_sku_sell_each_unit_once(
    volume: list[Item], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    hot = hot_item("LOAD-HOT-SALE")
    stock(locations["a"], hot, HOT_STOCK)
    clients = clients_for(users, "ba", WORKERS)
    jobs = [
        (lambda i=i: call(clients[i % WORKERS], "POST", SALES, sale_body([(hot, 1)])))
        for i in range(ATTEMPTS)
    ]
    report = run_concurrent("sales: scarce SKU", jobs)
    say(report)
    assert report.server_errors == 0
    assert report.count(201) == HOT_STOCK and report.count(409) == ATTEMPTS - HOT_STOCK
    assert on_hand(locations["a"], hot) == 0
    assert Sale.objects.count() == HOT_STOCK
    assert StockMovement.objects.filter(movement_type=MovementType.SALE, item=hot).count() == HOT_STOCK
    reconcile()


def test_sales_with_lines_in_opposite_orders_never_deadlock(
    volume: list[Item], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    left, right = hot_item("LOAD-HOT-L"), hot_item("LOAD-HOT-R")
    each = ATTEMPTS
    stock(locations["a"], left, each * 2)
    stock(locations["a"], right, each * 2)
    clients = clients_for(users, "ba", WORKERS)
    jobs = [
        (
            lambda i=i: call(
                clients[i % WORKERS],
                "POST",
                SALES,
                sale_body([(left, 1), (right, 1)] if i % 2 == 0 else [(right, 1), (left, 1)]),
            )
        )
        for i in range(each)
    ]
    report = run_concurrent("sales: opposite line order", jobs)
    say(report)
    assert report.server_errors == 0 and report.count(201) == each
    assert on_hand(locations["a"], left) == each and on_hand(locations["a"], right) == each
    reconcile()


def test_sales_of_many_different_skus_at_volume(
    volume: list[Item], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    clients = clients_for(users, "ba", WORKERS)
    picks = volume[:: max(1, len(volume) // (ATTEMPTS * 2))][: ATTEMPTS * 2]
    jobs = [
        (lambda i=i, item=item: call(clients[i % WORKERS], "POST", SALES, sale_body([(item, 2)])))
        for i, item in enumerate(picks)
    ]
    report = run_concurrent("sales: spread over the catalogue", jobs)
    say(report)
    assert report.server_errors == 0 and report.count(201) == len(picks)
    assert Sale.objects.count() == len(picks)
    reconcile()


# ---- assignments (dispatches) -----------------------------------------------------------------------------


def test_assigning_a_scarce_sku_reserves_each_unit_once(
    volume: list[Item], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    hot = hot_item("LOAD-HOT-ASSIGN")
    stock(locations["wh"], hot, HOT_STOCK)
    clients = clients_for(users, "wa", WORKERS)
    body = {"destination_id": locations["a"].pk, "lines": [{"item_id": hot.pk, "quantity": 1}]}
    jobs = [(lambda i=i: call(clients[i % WORKERS], "POST", TRF, body)) for i in range(ATTEMPTS)]
    report = run_concurrent("assignments: scarce SKU", jobs)
    say(report)
    assert report.server_errors == 0
    assert report.count(201) == HOT_STOCK and report.count(409) == ATTEMPTS - HOT_STOCK
    assert reserved(locations["wh"], hot) == HOT_STOCK and on_hand(locations["wh"], hot) == HOT_STOCK
    reconcile()


def test_two_branch_admins_receiving_one_assignment_credit_it_once(
    volume: list[Item], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    hot = hot_item("LOAD-HOT-RECEIVE")
    count = max(4, HOT_STOCK // 2)
    stock(locations["wh"], hot, count)
    wa = clients_for(users, "wa", 1)[0]
    made = []
    for _ in range(count):
        r = call(
            wa,
            "POST",
            TRF,
            {"destination_id": locations["a"].pk, "lines": [{"item_id": hot.pk, "quantity": 1}]},
        )
        assert r.status_code == 201, r.content
        made.append(r.json())
    clients = clients_for(users, "ba", WORKERS)
    jobs = []
    for n, d in enumerate(made):
        body = {
            "decision": "approve_all",
            "lines": [{"line_id": d["lines"][0]["id"], "qty_received": 1, "qty_accepted": 1}],
        }
        for twin in range(2):  # the same assignment received twice
            index = 2 * n + twin
            jobs.append(
                lambda index=index, d=d, body=body: call(
                    clients[index % WORKERS], "POST", f"{TRF}{d['id']}/receive/", body
                )
            )
    report = run_concurrent("assignments: double receive", jobs)
    say(report)
    assert report.server_errors == 0
    assert report.count(200) == count and report.count(409) == count
    assert on_hand(locations["a"], hot) == count and on_hand(locations["wh"], hot) == 0
    assert reserved(locations["wh"], hot) == 0
    reconcile()


# ---- goods receipts ---------------------------------------------------------------------------------------


def test_many_receipts_of_one_sku_add_up_and_keep_the_average_cost(
    volume: list[Item], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    hot = hot_item("LOAD-HOT-GRN")
    receipts = HOT_STOCK * 2
    clients = clients_for(users, "wa", WORKERS)
    quantities = [1 + (i % 4) for i in range(receipts)]
    costs = [Decimal("10.00") + Decimal(i % 7) for i in range(receipts)]
    jobs = [
        (
            lambda i=i: call(
                clients[i % WORKERS],
                "POST",
                GRN,
                {
                    "supplier_name": "Load Supplier",
                    "lines": [{"item_id": hot.pk, "quantity": quantities[i], "unit_cost": str(costs[i])}],
                },
            )
        )
        for i in range(receipts)
    ]
    report = run_concurrent("receipts: one SKU", jobs)
    say(report)
    assert report.server_errors == 0 and report.count(201) == receipts
    assert on_hand(locations["wh"], hot) == sum(quantities)
    assert (
        StockMovement.objects.filter(item=hot, movement_type=MovementType.SUPPLIER_RECEIPT).count()
        == receipts
    )
    exact = sum((q * c for q, c in zip(quantities, costs, strict=True)), Decimal(0)) / Decimal(
        sum(quantities)
    )
    stored = ItemCost.objects.get(item=hot).average_cost
    # each fold rounds to 4 dp, so the stored average is within half a unit of the 4th place per receipt
    assert abs(stored - exact) <= Decimal("0.00005") * receipts, (stored, exact)
    reconcile()


# ---- everything at once -----------------------------------------------------------------------------------


def test_sales_assignments_and_receipts_at_once(
    volume: list[Item], users: dict[str, Any], locations: dict[str, Any]
) -> None:
    sale_item, assign_item, grn_item = (
        hot_item("LOAD-MIX-SALE"),
        hot_item("LOAD-MIX-ASSIGN"),
        hot_item("LOAD-MIX-GRN"),
    )
    stock(locations["a"], sale_item, HOT_STOCK)
    stock(locations["wh"], assign_item, HOT_STOCK)
    ba, wa, wa2 = (
        clients_for(users, "ba", WORKERS),
        clients_for(users, "wa", WORKERS),
        clients_for(users, "wa", WORKERS),
    )
    dispatch_body = {
        "destination_id": locations["a"].pk,
        "lines": [{"item_id": assign_item.pk, "quantity": 1}],
    }
    grn_body = {
        "supplier_name": "Mixed",
        "lines": [{"item_id": grn_item.pk, "quantity": 2, "unit_cost": "12.00"}],
    }
    jobs: list[Any] = []
    for i in range(ATTEMPTS):
        jobs.append(lambda i=i: call(ba[i % WORKERS], "POST", SALES, sale_body([(sale_item, 1)])))
        jobs.append(lambda i=i: call(wa[i % WORKERS], "POST", TRF, dispatch_body))
        jobs.append(lambda i=i: call(wa2[i % WORKERS], "POST", GRN, grn_body))
    # Job j runs on worker j % WORKERS; the three kinds are interleaved and each kind's client is picked
    # by the kind's own counter modulo WORKERS, so a client is only ever used by one worker thread.
    report = run_concurrent("mixed: sales + assignments + receipts", jobs)
    say(report)
    assert report.server_errors == 0
    assert report.count(201) >= HOT_STOCK * 2 + ATTEMPTS  # all receipts, and each scarce unit once
    assert on_hand(locations["a"], sale_item) == 0
    assert reserved(locations["wh"], assign_item) == HOT_STOCK
    assert on_hand(locations["wh"], grn_item) == ATTEMPTS * 2
    totals = StockBalance.objects.filter(item=sale_item).aggregate(t=Sum("on_hand"))["t"]
    assert totals == 0
    stats = reconcile()
    assert stats["balances_checked"] >= ITEMS * 3
    if FULL_RUN:
        print(f"O4.5 reconciled {stats['balances_checked']} balance rows against the ledger")


def test_the_harness_reports_percentiles_and_counts() -> None:
    report = Report(name="x", workers=2)
    from tests.load_harness import Result

    report.results = [Result(200, 10.0), Result(200, 20.0), Result(409, 30.0), Result(500, 40.0)]
    report.seconds = 2.0
    assert report.count(200) == 2 and report.count(409) == 1 and report.server_errors == 1
    assert report.percentile(50) == 20.0 and report.percentile(100) == 40.0
    assert "2.0 req/s" in report.line() and "200x2" in report.line()

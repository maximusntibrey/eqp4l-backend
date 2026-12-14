"""O4.5: the concurrency load-test harness (helpers only; the scenarios are in tests/test_o4_5_load.py).

It seeds a catalogue at "staging volume" through the one stock service, runs many requests at once through the
whole Django and DRF stack in-process (each worker has its own logged-in client and its own database
connection) and reports counts
and latency percentiles. The size comes from the environment so the same code runs small in the normal check
and large on demand:

    LOAD_TEST=1 LOAD_ITEMS=3000 LOAD_WORKERS=24 docker compose run --rm web pytest tests/test_o4_5_load.py -s
"""

import math
import os
import statistics
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from threading import Barrier
from typing import Any

from django.db import connection
from django.db.models import Sum
from rest_framework.test import APIClient

from inventory.models import Item, ItemCost, ItemPrice, ItemStatus, StockBalance
from stock_ledger.models import Bucket, MovementType, SourceType, StockMovement
from stock_ledger.services import StockChange, post_stock_changes
from tests import factories

# Staging data volume (owner brief 2026-12-11; docs/3-Backend-Requirements.md "a few thousand items"): 3,000
# SKUs held at the warehouse and two branches, i.e. 9,000 balance rows and 9,000 opening ledger rows.
FULL_ITEMS = 3000
ITEMS = int(os.environ.get("LOAD_ITEMS", "150"))
WORKERS = int(os.environ.get("LOAD_WORKERS", "12"))
FULL_RUN = os.environ.get("LOAD_TEST") == "1"
BATCH = 500  # stock changes per opening-balance call
HOT_STOCK = int(os.environ.get("LOAD_HOT_STOCK", "25"))  # units of a contended SKU (oversubscribed 4x)


@dataclass
class Result:
    status: int
    millis: float


@dataclass
class Report:
    name: str
    workers: int
    results: list[Result] = field(default_factory=list)
    seconds: float = 0.0

    def count(self, status: int) -> int:
        return sum(1 for r in self.results if r.status == status)

    @property
    def server_errors(self) -> int:
        return sum(1 for r in self.results if r.status >= 500)

    def percentile(self, p: float) -> float:
        times = sorted(r.millis for r in self.results)
        if not times:
            return 0.0
        return times[min(len(times) - 1, math.ceil(p / 100 * len(times)) - 1)]

    def line(self) -> str:
        by_status: dict[int, int] = {}
        for r in self.results:
            by_status[r.status] = by_status.get(r.status, 0) + 1
        codes = ", ".join(f"{k}x{v}" for k, v in sorted(by_status.items()))
        rate = len(self.results) / self.seconds if self.seconds else 0.0
        return (
            f"{self.name}: {len(self.results)} requests, {self.workers} workers, {self.seconds:.2f}s, "
            f"{rate:.1f} req/s, p50 {self.percentile(50):.0f} ms, p95 {self.percentile(95):.0f} ms, "
            f"max {self.percentile(100):.0f} ms, "
            f"mean {statistics.fmean(r.millis for r in self.results):.0f} ms "
            f"[{codes}]"
        )


def run_concurrent(
    name: str, jobs: Sequence[Callable[[], Any]], *, workers: int = WORKERS, clients: int | None = None
) -> Report:
    """Run each job once, `workers` at a time, all released together by a barrier. A job returns the HTTP
    response; its status and wall time are recorded. A worker closes its database connection when done."""
    report = Report(name=name, workers=min(workers, len(jobs)))
    barrier = Barrier(report.workers)
    started = time.perf_counter()

    def worker(chunk: Sequence[Callable[[], Any]]) -> list[Result]:
        out: list[Result] = []
        try:
            barrier.wait(timeout=120)
            for job in chunk:
                t0 = time.perf_counter()
                response = job()
                out.append(Result(int(response.status_code), (time.perf_counter() - t0) * 1000))
        finally:
            connection.close()
        return out

    chunks = [list(jobs[i :: report.workers]) for i in range(report.workers)]
    with ThreadPoolExecutor(report.workers) as pool:
        for part in pool.map(worker, chunks):
            report.results += part
    report.seconds = time.perf_counter() - started
    return report


def seed_volume(locations: dict[str, Any], items: int = ITEMS) -> list[Item]:
    """`items` active SKUs with a cost row, held at the warehouse and both branches (stock service)."""
    category = factories.category("Laptop")
    made = Item.objects.bulk_create(
        [
            Item(sku=f"LOAD-{n:05d}", name=f"Load item {n}", category=category, status=ItemStatus.ACTIVE)
            for n in range(items)
        ]
    )
    ItemCost.objects.bulk_create([ItemCost(item=i, average_cost=Decimal("50.0000")) for i in made])
    ItemPrice.objects.bulk_create(
        [ItemPrice(item=i, min_price=Decimal("60.00"), max_price=Decimal("80.00")) for i in made]
    )
    changes = [
        StockChange(
            location=locations[key],
            item=item,
            bucket=Bucket.ON_HAND,
            delta=100,
            movement_type=MovementType.OPENING_BALANCE,
            source_type=SourceType.CSV_IMPORT,
            source_id=700_000 + n,
            source_line_id=line,
        )
        for n, key in enumerate(("wh", "a", "b"))
        for line, item in enumerate(made, start=1)
    ]
    for start in range(0, len(changes), BATCH):
        post_stock_changes(changes[start : start + BATCH], actor=None)
    # A real staging database has statistics; without this the planner works from an empty-table guess.
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE")
    return made


def reconcile() -> dict[str, int]:
    """Whole-database invariants after any run: no bucket negative, reserved within on_hand, and every
    balance equal to the sum of its ledger rows. Returns the number of rows checked."""
    bad = (
        StockBalance.objects.filter(on_hand__lt=0).count()
        + StockBalance.objects.filter(reserved__lt=0).count()
    )
    over = sum(1 for b in StockBalance.objects.only("on_hand", "reserved") if b.reserved > b.on_hand)
    assert (bad, over) == (0, 0), (bad, over)
    ledger = {
        (r["location_id"], r["item_id"], r["bucket"]): r["total"]
        for r in StockMovement.objects.values("location_id", "item_id", "bucket").annotate(
            total=Sum("quantity_delta")
        )
    }
    rows = 0
    for b in StockBalance.objects.all().iterator():
        for bucket in (Bucket.ON_HAND, Bucket.RESERVED, Bucket.QUARANTINED):
            rows += 1
            assert getattr(b, bucket) == ledger.get((b.location_id, b.item_id, bucket), 0), (
                b.location_id,
                b.item_id,
                bucket,
            )
    return {"balances_checked": rows // 3}


def clients_for(
    users: Any, role: str, count: int, prepare: Callable[[APIClient], None] | None = None
) -> list[APIClient]:
    from tests.api import client_as

    made = [client_as(users[role]) for _ in range(count)]
    if prepare is not None:
        for client in made:
            prepare(client)
    return made

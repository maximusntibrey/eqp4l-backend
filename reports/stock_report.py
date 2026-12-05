"""The stock report engine (B14.16, CR5c; matrix M17: SA, WA, central warehouse, BA own branch; FS 403).

Two parts, both read from the stock tables the stock service keeps equal to the ledger:

- Levels now: per category and per item and location, on hand, reserved, available (= on hand - reserved) and
  quarantined, with the low and zero flags. Low: a reorder level is set and available has reached it. Zero:
  nothing available. Warehouse rows are the rows whose location kind is warehouse.
- Movements in the period: per location, the ledger's on-hand rows grouped by kind, in and out, with the
  opening and closing on-hand of the location. opening + in - out = closing, always, because they are sums of
  the same append-only rows. Transfers and assignments in and out are the dispatch receipts: an assignment is
  a warehouse to branch dispatch, a transfer any other.

Cost never appears (valuation is a later report, B36.1); the quantities are the same for every role that may
read the report, only the scope differs (the caller passes the balances and movements already scoped).
"""

from datetime import date, datetime
from typing import Any

from django.db.models import Count, Exists, F, OuterRef, Q, QuerySet, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from branches.models import LocationKind
from inventory.models import StockBalance
from reports.model import INT, TEXT, Column, Metric, Report, Table
from reports.periods import window
from stock_ledger.models import Bucket, MovementType, StockMovement
from transfers.models import Dispatch

KIND_LABELS = {
    "assignment": "Assignment received or sent",
    "transfer": "Transfer received or sent",
}


def _kind(movement_type: str, is_assignment: bool) -> str:
    if movement_type == MovementType.DISPATCH_RECEIPT:
        return "assignment" if is_assignment else "transfer"
    return movement_type


def flagged(balances: QuerySet[StockBalance], flag: str | None) -> QuerySet[StockBalance]:
    """Apply the `low` or `zero` filter on the available quantity."""
    if flag == "low":
        return balances.filter(reorder_level__isnull=False, reorder_level__gte=F("on_hand") - F("reserved"))
    if flag == "zero":
        return balances.filter(on_hand=F("reserved"))
    return balances


def level_rows(balances: QuerySet[StockBalance]) -> list[dict[str, Any]]:
    rows = []
    for b in balances.select_related("location", "item__category").order_by(
        "item__category__name", "item__sku", "location__name"
    ):
        available = b.on_hand - b.reserved
        zero = available == 0
        low = b.reorder_level is not None and available <= b.reorder_level
        rows.append(
            {
                "category": b.item.category.name,
                "sku": b.item.sku,
                "item_name": b.item.name,
                "location": b.location.name,
                "location_kind": b.location.kind,
                "on_hand": b.on_hand,
                "reserved": b.reserved,
                "available": available,
                "quarantined": b.quarantined,
                "reorder_level": b.reorder_level,
                "flag": "zero" if zero else ("low" if low else ""),
                "zero": zero,  # not a column: used by the summary
                "low": low,
            }
        )
    return rows


def category_rows(balances: QuerySet[StockBalance]) -> list[dict[str, Any]]:
    grouped = (
        balances.order_by()
        .values(category=F("item__category__name"))
        .annotate(
            rows=Count("id"),
            on_hand_total=Coalesce(Sum("on_hand"), 0),
            reserved_total=Coalesce(Sum("reserved"), 0),
            quarantined_total=Coalesce(Sum("quarantined"), 0),
        )
        .order_by("category")
    )
    return [
        {
            "category": r["category"],
            "stock_rows": r["rows"],
            "on_hand": r["on_hand_total"],
            "reserved": r["reserved_total"],
            "available": r["on_hand_total"] - r["reserved_total"],
            "quarantined": r["quarantined_total"],
        }
        for r in grouped
    ]


def movement_rows(
    movements: QuerySet[StockMovement], start: datetime, end: datetime
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(per location opening/in/out/closing, per location and kind in/out) over the on-hand bucket."""
    on_hand = movements.filter(bucket=Bucket.ON_HAND)
    assignment = Exists(
        Dispatch.objects.filter(
            pk=OuterRef("source_id"),
            origin_location__kind=LocationKind.WAREHOUSE,
            destination_location__kind=LocationKind.BRANCH,
        )
    )
    in_period = on_hand.filter(created_at__gte=start, created_at__lt=end)
    kinds: dict[tuple[int, str, str], dict[str, Any]] = {}
    for r in (
        in_period.annotate(is_assignment=assignment)
        .values("location_id", "location__name", "movement_type", "is_assignment")
        .annotate(
            qty_in=Coalesce(Sum("quantity_delta", filter=Q(quantity_delta__gt=0)), 0),
            qty_out=Coalesce(-Sum("quantity_delta", filter=Q(quantity_delta__lt=0)), 0),
        )
    ):
        kind = _kind(r["movement_type"], r["is_assignment"])
        row = kinds.setdefault(
            (r["location_id"], r["location__name"], kind),
            {"location": r["location__name"], "kind": kind, "quantity_in": 0, "quantity_out": 0},
        )
        row["quantity_in"] += r["qty_in"]
        row["quantity_out"] += r["qty_out"]
    kind_rows = sorted(kinds.values(), key=lambda x: (x["location"], x["kind"]))

    opening = dict(
        on_hand.filter(created_at__lt=start).values_list("location__name").annotate(s=Sum("quantity_delta"))
    )
    closing = dict(
        on_hand.filter(created_at__lt=end).values_list("location__name").annotate(s=Sum("quantity_delta"))
    )
    inout: dict[str, list[int]] = {}
    for row in kind_rows:
        totals = inout.setdefault(row["location"], [0, 0])
        totals[0] += row["quantity_in"]
        totals[1] += row["quantity_out"]
    location_rows = [
        {
            "location": name,
            "opening": opening.get(name, 0),
            "quantity_in": inout.get(name, [0, 0])[0],
            "quantity_out": inout.get(name, [0, 0])[1],
            "closing": closing.get(name, 0),
        }
        for name in sorted(set(opening) | set(closing) | set(inout))
    ]
    return location_rows, kind_rows


def build_stock_report(
    *,
    balances: QuerySet[StockBalance],
    movements: QuerySet[StockMovement],
    date_from: date,
    date_to: date,
    scope_label: str,
    flag: str | None = None,
    filter_labels: list[tuple[str, str]] | None = None,
) -> Report:
    start, end = window(date_from, date_to)
    levels = flagged(balances, flag)
    rows = level_rows(levels)
    by_category = category_rows(levels)
    by_location, by_kind = movement_rows(movements, start, end)
    return Report(
        kind="stock",
        title="Stock report",
        generated_at=timezone.now(),
        filters=[
            (
                "Movements period",
                f"{date_from.isoformat()} to {date_to.isoformat()} (Africa/Accra, inclusive)",
            ),
            ("Location", scope_label),
            *(filter_labels or []),
        ],
        summary=[
            Metric("stock_rows", "Item and location rows", len(rows)),
            Metric("on_hand", "On hand", sum(r["on_hand"] for r in rows)),
            Metric("reserved", "Reserved", sum(r["reserved"] for r in rows)),
            Metric("available", "Available", sum(r["available"] for r in rows)),
            Metric("quarantined", "Quarantined", sum(r["quarantined"] for r in rows)),
            Metric("low_rows", "Low rows", sum(1 for r in rows if r["low"])),
            Metric("zero_rows", "Zero rows", sum(1 for r in rows if r["zero"])),
        ],
        tables=[
            Table(
                "by_category",
                "Levels by category",
                [
                    Column("category", "Category", TEXT),
                    Column("stock_rows", "Rows", INT),
                    Column("on_hand", "On hand", INT),
                    Column("reserved", "Reserved", INT),
                    Column("available", "Available", INT),
                    Column("quarantined", "Quarantined", INT),
                ],
                by_category,
            ),
            Table(
                "levels",
                "Levels by item and location",
                [
                    Column("category", "Category", TEXT),
                    Column("sku", "SKU", TEXT),
                    Column("item_name", "Item", TEXT),
                    Column("location", "Location", TEXT),
                    Column("location_kind", "Kind", TEXT),
                    Column("on_hand", "On hand", INT),
                    Column("reserved", "Reserved", INT),
                    Column("available", "Available", INT),
                    Column("quarantined", "Quarantined", INT),
                    Column("reorder_level", "Reorder level", INT),
                    Column("flag", "Flag", TEXT),
                ],
                rows,
            ),
            Table(
                "locations",
                "Movements by location (on hand)",
                [
                    Column("location", "Location", TEXT),
                    Column("opening", "Opening", INT),
                    Column("quantity_in", "In", INT),
                    Column("quantity_out", "Out", INT),
                    Column("closing", "Closing", INT),
                ],
                by_location,
            ),
            Table(
                "movements",
                "Movements by kind (on hand)",
                [
                    Column("location", "Location", TEXT),
                    Column("kind", "Kind", TEXT),
                    Column("quantity_in", "In", INT),
                    Column("quantity_out", "Out", INT),
                ],
                by_kind,
            ),
        ],
    )

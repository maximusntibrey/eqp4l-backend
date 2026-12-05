"""The sales report engine (B14.15, CR5c; matrix M16: SA all branches, BA own branch, others 403).

Every figure is summed from sale lines in the database, inside the caller's scope (the query is filtered
before anything is added up, never afterwards). Totals count completed sales only; cancelled sales are shown
apart. Each line sits in exactly one row of every breakdown, so every breakdown adds up to the same net total
(tests/test_b14_sales_report.py reconciles them with the sales themselves). No minimum price and no cost is
ever selected.

- list total: maximum (list) price at the time of sale times quantity;
- discount total: (maximum - actual price) times quantity, the amount given away against the list price;
- net total: what customers paid (line totals).
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from django.db.models import Count, DecimalField, ExpressionWrapper, F, QuerySet, Sum
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from reports.model import INT, MONEY, TEXT, Column, Metric, Report, Table
from reports.periods import ACCRA, window
from sales.models import SaleLine, SaleStatus

_MONEY = DecimalField(max_digits=16, decimal_places=2)
ZERO = Decimal("0.00")


def _sum_money(expression: Any) -> Any:
    return Coalesce(Sum(ExpressionWrapper(expression, output_field=_MONEY)), ZERO, output_field=_MONEY)


MEASURES: dict[str, Any] = {
    "sales": Count("sale_id", distinct=True),
    "units": Coalesce(Sum("quantity"), 0),
    "list_total": _sum_money(F("max_price_snapshot") * F("quantity")),
    "discount_total": _sum_money(F("discount") * F("quantity")),
    "net_total": _sum_money(F("line_total")),
}

MEASURE_COLUMNS = [
    Column("sales", "Sales", INT),
    Column("units", "Units", INT),
    Column("list_total", "List total (GHS)", MONEY),
    Column("discount_total", "Discount (GHS)", MONEY),
    Column("net_total", "Net total (GHS)", MONEY),
]


def lines_in_scope(
    *,
    start: datetime,
    end: datetime,
    location_id: int | None,
    category_id: int | None = None,
    item_id: int | None = None,
    staff_id: int | None = None,
    payment_method: str | None = None,
) -> QuerySet[SaleLine]:
    qs = SaleLine.objects.filter(sale__sold_at__gte=start, sale__sold_at__lt=end)
    if location_id is not None:
        qs = qs.filter(sale__location_id=location_id)
    if category_id is not None:
        qs = qs.filter(item__category_id=category_id)
    if item_id is not None:
        qs = qs.filter(item_id=item_id)
    if staff_id is not None:
        qs = qs.filter(sale__staff_id=staff_id)
    if payment_method:
        qs = qs.filter(sale__payment_method__code=payment_method)
    return qs


def _breakdown(
    lines: QuerySet[SaleLine], keys: dict[str, str], order: list[str] | None = None
) -> list[dict[str, Any]]:
    """Group `lines` by the DB fields in `keys` ({output key: field path}) and add the measures."""
    grouped: Any = lines.values(**{out: F(path) for out, path in keys.items()})
    rows = grouped.annotate(**MEASURES).order_by(*(order or ["-net_total", *keys]))
    return [dict(row) for row in rows]


def build_sales_report(
    *,
    date_from: date,
    date_to: date,
    location_id: int | None,
    scope_label: str,
    category_id: int | None = None,
    item_id: int | None = None,
    staff_id: int | None = None,
    payment_method: str | None = None,
    filter_labels: list[tuple[str, str]] | None = None,
) -> Report:
    start, end = window(date_from, date_to)
    base = lines_in_scope(
        start=start,
        end=end,
        location_id=location_id,
        category_id=category_id,
        item_id=item_id,
        staff_id=staff_id,
        payment_method=payment_method,
    )
    completed = base.filter(sale__status=SaleStatus.COMPLETED)
    cancelled = base.filter(sale__status=SaleStatus.CANCELLED)
    totals = completed.aggregate(**MEASURES)
    gone = cancelled.aggregate(sales=Count("sale_id", distinct=True), net_total=_sum_money(F("line_total")))

    by_item = _breakdown(
        completed,
        {"sku": "item__sku", "item_name": "item__name", "category": "item__category__name"},
    )
    by_category = _breakdown(completed, {"category": "item__category__name"})
    by_staff = _breakdown(
        completed, {"staff_id": "sale__staff__login_id", "staff_name": "sale__staff__full_name"}
    )
    by_branch = _breakdown(
        completed, {"branch_code": "sale__location__code", "branch_name": "sale__location__name"}
    )
    by_payment = _breakdown(completed, {"payment_method": "sale__payment_method__code"})
    by_day = [
        {**row, "day": row["day"].isoformat()}
        for row in completed.annotate(day=TruncDate("sale__sold_at", tzinfo=ACCRA))
        .values("day")
        .annotate(**MEASURES)
        .order_by("day")
    ]

    measures = MEASURE_COLUMNS
    return Report(
        kind="sales",
        title="Sales report",
        generated_at=timezone.now(),
        filters=[
            ("Period", f"{date_from.isoformat()} to {date_to.isoformat()} (Africa/Accra, inclusive)"),
            ("Branch", scope_label),
            *(filter_labels or []),
        ],
        summary=[
            Metric("sales_count", "Completed sales", totals["sales"]),
            Metric("units", "Units sold", totals["units"]),
            Metric("list_total", "List total (GHS)", totals["list_total"], MONEY),
            Metric("discount_total", "Discount total (GHS)", totals["discount_total"], MONEY),
            Metric("net_total", "Net total (GHS)", totals["net_total"], MONEY),
            Metric("cancelled_count", "Cancelled sales (not in the totals)", gone["sales"]),
            Metric("cancelled_total", "Cancelled value (GHS, not in the totals)", gone["net_total"], MONEY),
        ],
        tables=[
            Table(
                "by_item",
                "By item",
                [
                    Column("sku", "SKU", TEXT),
                    Column("item_name", "Item", TEXT),
                    Column("category", "Category", TEXT),
                    *measures,
                ],
                by_item,
            ),
            Table(
                "by_category", "By category", [Column("category", "Category", TEXT), *measures], by_category
            ),
            Table(
                "by_staff",
                "By staff",
                [Column("staff_id", "Staff ID", TEXT), Column("staff_name", "Name", TEXT), *measures],
                by_staff,
            ),
            Table(
                "by_branch",
                "By branch",
                [Column("branch_code", "Code", TEXT), Column("branch_name", "Branch", TEXT), *measures],
                by_branch,
            ),
            Table(
                "by_payment_method",
                "By payment method",
                [Column("payment_method", "Method", TEXT), *measures],
                by_payment,
            ),
            Table("by_day", "By day", [Column("day", "Day", TEXT), *measures], by_day),
        ],
    )

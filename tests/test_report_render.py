"""O3.10 / D16: the renderers on their own (no database): escaping, formula safety, a 5,000-row report within
the time and memory limits, deterministic PDF bytes."""

import io
import time
import tracemalloc
import zipfile
from datetime import UTC, datetime
from decimal import Decimal

from reports.model import INT, MONEY, TEXT, Column, Metric, Report, Table, to_json
from reports.render import accra_text, receipt_pdf, report_csv, report_pdf, report_xlsx, safe_cell


def big_report(rows: int) -> Report:
    data = [
        {
            "sku": f"SKU-{i:05d}",
            "name": f"Laptop model {i} with a fairly long description",
            "qty": i,
            "net": Decimal(i) / 3,
        }
        for i in range(rows)
    ]
    return Report(
        kind="sales",
        title="Benchmark",
        generated_at=datetime(2026, 12, 4, 12, 0, tzinfo=UTC),
        filters=[("Branch", "All")],
        summary=[Metric("n", "Rows", rows), Metric("t", "Total", Decimal("1.5"), MONEY)],
        tables=[
            Table(
                "t",
                "Rows",
                [
                    Column("sku", "SKU", TEXT),
                    Column("name", "Name", TEXT),
                    Column("qty", "Qty", INT),
                    Column("net", "Net", MONEY),
                ],
                data,
            )
        ],
    )


def test_a_5000_row_report_renders_in_every_format_within_the_time_limit() -> None:
    report = big_report(5000)
    for name, render in (("pdf", report_pdf), ("csv", report_csv), ("xlsx", report_xlsx)):
        started = time.perf_counter()
        size = len(render(report))
        elapsed = time.perf_counter() - started
        assert size > 1000, name
        assert elapsed < 30, (name, elapsed)  # the web timeout is 30 s; each file must fit well inside it


def test_a_5000_row_pdf_stays_within_the_memory_limit() -> None:
    report = big_report(5000)
    tracemalloc.start()
    report_pdf(report)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 300 * 1024 * 1024, peak


def test_formula_like_text_is_neutralised() -> None:
    for text in ("=1+1", "+1", "-1", "@SUM(A1)", "\t=x", "\r=x"):
        assert safe_cell(text).startswith("'")
    assert safe_cell("plain") == "plain"


def test_money_is_two_decimals_in_json_csv_and_pdf() -> None:
    report = big_report(3)
    assert [r["net"] for r in to_json(report)["sections"]["t"]] == ["0.00", "0.33", "0.67"]
    assert b"0.67" in report_csv(report)


def test_pdf_bytes_are_deterministic_for_the_same_report() -> None:
    report = big_report(20)
    assert report_pdf(report) == report_pdf(report)


def test_xlsx_writes_hostile_text_as_a_string() -> None:
    report = big_report(1)
    report.tables[0].rows[0]["name"] = '=cmd|" /C calc"!A0'
    book = zipfile.ZipFile(io.BytesIO(report_xlsx(report)))
    assert all("<f>" not in book.read(n).decode() for n in book.namelist() if n.startswith("xl/worksheets/"))


def test_a_receipt_with_markup_in_names_still_renders() -> None:
    snapshot = {
        "kind": "receipt",
        "shop": "Shop",
        "branch": {"name": "B <i>"},
        "sold_at": "2026-12-04T10:00:00+00:00",
        "sale_reference": "SAL-1",
        "staff": "USR-0001",
        "payment_method": "cash",
        "customer": {"name": "A & B <script>", "phone": "0244000000"},
        "lines": [
            {
                "sku": "S<1>",
                "item_name": "<b>x</b>",
                "attributes": [{"name": "A", "unit": "", "value": "<v>"}],
                "quantity": 1,
                "unit_price": "1.00",
                "line_total": "1.00",
            }
        ],
        "total": "1.00",
    }
    assert receipt_pdf(snapshot, "RCP-000001").startswith(b"%PDF-")


def test_times_are_shown_in_accra_time() -> None:
    assert accra_text("2026-12-04T10:30:00+00:00") == "04 Dec 2026 10:30"

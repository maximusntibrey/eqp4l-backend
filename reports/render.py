"""Renderers: a `Report` to PDF, CSV or XLSX, and a receipt snapshot to a PDF (B14.13, B14.15, B14.16).

Pure Python (reportlab for PDF, XlsxWriter for XLSX, the standard library for CSV); no system packages, no
network, no database. Every renderer reads only what it is given, so a receipt PDF can never show more
than the frozen snapshot (never the minimum, the cost or a discount); a report shows only what its
engine put in.

Two safety rules apply to every output:
- user-entered text (item names, customer names) is escaped before it reaches the PDF markup parser;
- a text cell that starts with `= + - @` (or a tab or carriage return) cannot run as a spreadsheet formula:
  CSV gets a leading apostrophe and XLSX cells are always written as plain strings.
"""

import csv
import io
from datetime import datetime
from decimal import Decimal
from html import escape as _html_escape
from typing import Any
from zoneinfo import ZoneInfo

import xlsxwriter
from django.conf import settings
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, A5, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from reports.model import INT, MONEY, TEXT, Report, cell_text

ACCRA = ZoneInfo("Africa/Accra")
SHOP = "Payless4Laptops"
CONTENT_TYPES = {
    "pdf": "application/pdf",
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
ORANGE = colors.HexColor("#C2410C")  # the brand accent (WCAG AA with white text)
TINT = colors.HexColor("#FFF7ED")


def escape(text: str) -> str:
    """Escape `& < >` so user text is shown as text by the PDF paragraph parser."""
    return _html_escape(text, quote=False)


def accra_text(moment: datetime | str) -> str:
    """A UTC moment shown as Africa/Accra time (the contract keeps UTC; people read local time)."""
    if isinstance(moment, str):
        moment = datetime.fromisoformat(moment)
    return moment.astimezone(ACCRA).strftime("%d %b %Y %H:%M")


def safe_cell(text: str) -> str:
    """Neutralise spreadsheet formulas in a CSV text cell."""
    return "'" + text if text.startswith(_FORMULA_STARTS) else text


# ---- CSV ----------------------------------------------------------------------------------------


def report_csv(report: Report) -> bytes:
    """One CSV: title, filters and summary, then each table under its own title, separated by a blank line."""
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow([safe_cell(report.title)])
    writer.writerow(["Generated (Africa/Accra)", accra_text(report.generated_at)])
    for label, value in report.filters:
        writer.writerow([safe_cell(label), safe_cell(value)])
    writer.writerow([])
    writer.writerow(["Summary"])
    for metric in report.summary:
        writer.writerow([safe_cell(metric.label), cell_text(metric.value, metric.kind)])
    for table in report.tables:
        writer.writerow([])
        writer.writerow([safe_cell(table.title)])
        writer.writerow([safe_cell(c.label) for c in table.columns])
        for row in table.rows:
            writer.writerow(
                [
                    safe_cell(cell_text(row.get(c.key), c.kind))
                    if c.kind == TEXT
                    else cell_text(row.get(c.key), c.kind)
                    for c in table.columns
                ]
            )
    return b"\xef\xbb\xbf" + out.getvalue().encode("utf-8")  # BOM: Excel opens it as UTF-8


# ---- XLSX ---------------------------------------------------------------------------------------


def _sheet_name(title: str, used: set[str]) -> str:
    name = "".join(ch for ch in title if ch not in "[]:*?/\\")[:31] or "Sheet"
    base, n = name, 1
    while name.lower() in used:
        n += 1
        name = f"{base[: 31 - len(str(n)) - 1]}_{n}"
    used.add(name.lower())
    return name


def report_xlsx(report: Report) -> bytes:
    """A workbook: a Summary sheet, then one sheet per table. Money is a number with 2 decimals; text is
    always written as a string, never as a formula."""
    buffer = io.BytesIO()
    book = xlsxwriter.Workbook(buffer, {"in_memory": True, "strings_to_formulas": False})
    book.set_properties({"title": report.title, "author": SHOP})
    head = book.add_format({"bold": True, "bg_color": "#C2410C", "font_color": "#FFFFFF"})
    bold = book.add_format({"bold": True})
    money_fmt = book.add_format({"num_format": "#,##0.00"})
    used: set[str] = set()

    summary = book.add_worksheet(_sheet_name("Summary", used))
    summary.write_string(0, 0, report.title, bold)
    summary.write_string(1, 0, "Generated (Africa/Accra)")
    summary.write_string(1, 1, accra_text(report.generated_at))
    row = 2
    for label, value in report.filters:
        summary.write_string(row, 0, label)
        summary.write_string(row, 1, value)
        row += 1
    row += 1
    for metric in report.summary:
        summary.write_string(row, 0, metric.label)
        _put(summary, row, 1, metric.value, metric.kind, money_fmt)
        row += 1
    summary.set_column(0, 0, 34)
    summary.set_column(1, 1, 28)

    for table in report.tables:
        sheet = book.add_worksheet(_sheet_name(table.title, used))
        for col, column in enumerate(table.columns):
            sheet.write_string(0, col, column.label, head)
            sheet.set_column(col, col, 28 if column.kind == TEXT else 14)
        for r, data in enumerate(table.rows, start=1):
            for col, column in enumerate(table.columns):
                _put(sheet, r, col, data.get(column.key), column.kind, money_fmt)
        sheet.freeze_panes(1, 0)
    book.close()
    return buffer.getvalue()


def _put(sheet: Any, row: int, col: int, value: Any, kind: str, money_fmt: Any) -> None:
    if value is None:
        return
    if kind == MONEY:
        sheet.write_number(row, col, float(Decimal(value)), money_fmt)
    elif kind == INT:
        sheet.write_number(row, col, int(value))
    else:
        sheet.write_string(row, col, str(value))


# ---- PDF ----------------------------------------------------------------------------------------


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle("t", parent=base["Heading1"], textColor=ORANGE, fontSize=16, spaceAfter=2),
        "h2": ParagraphStyle("h2", parent=base["Heading2"], fontSize=11, spaceBefore=10, spaceAfter=4),
        "body": ParagraphStyle("b", parent=base["BodyText"], fontSize=8.5, leading=11),
        "cell": ParagraphStyle("c", parent=base["BodyText"], fontSize=7.5, leading=9),
        "right": ParagraphStyle("r", parent=base["BodyText"], fontSize=7.5, leading=9, alignment=2),
        "small": ParagraphStyle("s", parent=base["BodyText"], fontSize=7, leading=8.5, textColor=colors.grey),
    }


def _document(buffer: io.BytesIO, pagesize: tuple[float, float], title: str) -> SimpleDocTemplate:
    return SimpleDocTemplate(
        buffer,
        pagesize=pagesize,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=title,
        author=SHOP,
        invariant=1,  # no creation time or random id: the same input gives the same bytes
        pageCompression=1 if getattr(settings, "PDF_COMPRESSION", True) else 0,
    )


def _page_number(canvas: Any, doc: Any) -> None:
    canvas.saveState()
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(colors.grey)
    canvas.drawRightString(doc.pagesize[0] - 14 * mm, 8 * mm, f"{SHOP}  |  page {doc.page}")
    canvas.restoreState()


def _para(text: Any, style: ParagraphStyle) -> Paragraph:
    return Paragraph(escape(str(text)), style)


def _fit(text: str, width: float, font: str, size: float) -> str:
    """Cut `text` to fit a column (with "..."). Plain strings are far cheaper to lay out than paragraphs,
    which matters for a report of thousands of rows; they are drawn as text, never parsed as markup."""
    limit = width - 6
    if stringWidth(text, font, size) <= limit:
        return text
    while text and stringWidth(text + "...", font, size) > limit:
        text = text[:-1]
    return text + "..."


def _grid(
    data: list[list[Any]], widths: list[float], header: bool = True, right: list[int] | None = None
) -> Table:
    table = Table(data, colWidths=widths, repeatRows=1 if header else 0)
    commands: list[Any] = [
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.lightgrey),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]
    for col in right or []:
        commands.append(("ALIGN", (col, 0), (col, -1), "RIGHT"))
    if header:
        commands += [
            ("BACKGROUND", (0, 0), (-1, 0), ORANGE),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ]
    table.setStyle(TableStyle(commands))
    return table


def report_pdf(report: Report) -> bytes:
    buffer = io.BytesIO()
    doc = _document(buffer, landscape(A4), report.title)
    st = _styles()
    width = doc.pagesize[0] - 28 * mm
    story: list[Any] = [
        _para(report.title, st["title"]),
        _para(f"Generated {accra_text(report.generated_at)} (Africa/Accra)", st["small"]),
    ]
    for label, value in report.filters:
        story.append(_para(f"{label}: {value}", st["body"]))
    story.append(_para("Summary", st["h2"]))
    rows = [
        [_fit(m.label, width * 0.4, "Helvetica", 7.5), cell_text(m.value, m.kind)] for m in report.summary
    ]
    story.append(_grid(rows, [width * 0.4, width * 0.2], header=False, right=[1]))
    for table in report.tables:
        story.append(_para(table.title, st["h2"]))
        if not table.rows:
            story.append(_para("No rows.", st["body"]))
            continue
        weights = [2.0 if c.kind == TEXT else 1.0 for c in table.columns]
        widths = [width * w / sum(weights) for w in weights]
        data: list[list[Any]] = [
            [_fit(c.label, w, "Helvetica-Bold", 7.5) for c, w in zip(table.columns, widths, strict=True)]
        ]
        for row in table.rows:
            data.append(
                [
                    _fit(cell_text(row.get(c.key), c.kind), w, "Helvetica", 7.5)
                    for c, w in zip(table.columns, widths, strict=True)
                ]
            )
        story.append(_grid(data, widths, right=[i for i, c in enumerate(table.columns) if c.kind != TEXT]))
    doc.build(story, onFirstPage=_page_number, onLaterPages=_page_number)
    return buffer.getvalue()


def receipt_pdf(snapshot: dict[str, Any], number: str) -> bytes:
    """The customer's copy of a receipt or credit note, drawn only from its frozen snapshot."""
    buffer = io.BytesIO()
    credit = snapshot.get("kind") == "credit_note"
    label = "CREDIT NOTE" if credit else "RECEIPT"
    doc = _document(buffer, A5, f"{label} {number}")
    st = _styles()
    width = doc.pagesize[0] - 28 * mm
    story: list[Any] = [
        _para(snapshot.get("shop") or SHOP, st["title"]),
        _para(f"{label} {number}", st["h2"]),
    ]
    branch = snapshot.get("branch") or {}
    customer = snapshot.get("customer")
    info = [
        f"Branch: {branch.get('name', '')}",
        f"Date: {accra_text(snapshot['sold_at'])} (Africa/Accra)",
        f"Sale: {snapshot.get('sale_reference', '')}",
        f"Served by: {snapshot.get('staff', '')}",
        f"Payment: {str(snapshot.get('payment_method', '')).replace('_', ' ')}",
    ]
    if credit and snapshot.get("original_receipt"):
        info.append(f"Reverses receipt: {snapshot['original_receipt']}")
    if customer:
        info.append(f"Customer: {customer.get('name', '')}  {customer.get('phone', '')}")
    story += [_para(line, st["body"]) for line in info]
    story.append(Spacer(1, 4 * mm))
    head_style = ParagraphStyle("h", parent=st["cell"], textColor=colors.white, fontName="Helvetica-Bold")
    data: list[list[Any]] = [
        [_para(h, head_style) for h in ("Item", "Qty", "Unit price (GHS)", "Total (GHS)")]
    ]
    for line in snapshot.get("lines", []):
        details = ", ".join(
            f"{a['name']}: {a['value']}{(' ' + a['unit']) if a.get('unit') else ''}"
            for a in line.get("attributes", [])
        )
        name = Paragraph(
            f"{escape(str(line['item_name']))}<br/><font size=6 color='grey'>{escape(str(line['sku']))}"
            f"{' | ' + escape(details) if details else ''}</font>",
            st["cell"],
        )
        data.append(
            [
                name,
                _para(line["quantity"], st["right"]),
                _para(line["unit_price"], st["right"]),
                _para(line["line_total"], st["right"]),
            ]
        )
    story.append(_grid(data, [width * 0.46, width * 0.1, width * 0.22, width * 0.22], right=[1, 2, 3]))
    story.append(Spacer(1, 3 * mm))
    story.append(_para(f"Total: GHS {snapshot['total']}", st["h2"]))
    story.append(_para("Thank you for shopping with us.", st["small"]))
    doc.build(story, onFirstPage=_page_number, onLaterPages=_page_number)
    return buffer.getvalue()

"""Renderers: a `Report` to PDF, CSV or XLSX, and a receipt snapshot to a PDF (B14.13, B14.15, B14.16).

Pure Python (reportlab for PDF, XlsxWriter for XLSX, the standard library for CSV); no system packages, no
network, no database. Every renderer reads only what it is given, so a receipt PDF can never show more
than the frozen snapshot (the one lookup: the seller's name for a receipt frozen before the name was
stored) (never the minimum, the cost or a discount); a report shows only what its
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
from functools import lru_cache
from html import escape as _html_escape
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import xlsxwriter
from django.conf import settings
from PIL import Image
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Image as PlatypusImage
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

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


LOGO_PATH = Path(__file__).resolve().parent.parent / "assets" / "logo-stacked.png"
LOGO_PX = 240  # the source is 4096 px; a small copy keeps every receipt PDF a few KB


@lru_cache(maxsize=1)
def _logo_bytes() -> bytes | None:
    """The logo scaled down once per process (PNG bytes), or None when the file is missing or unreadable:
    a receipt must still print without it."""
    try:
        with Image.open(LOGO_PATH) as source:
            small = source.convert("RGBA")
            small.thumbnail((LOGO_PX, LOGO_PX))
            out = io.BytesIO()
            small.save(out, format="PNG", optimize=True)
            return out.getvalue()
    except (OSError, ValueError):
        return None


def _logo(size: float) -> Any:
    data = _logo_bytes()
    return PlatypusImage(io.BytesIO(data), width=size, height=size) if data else ""


class _NumberedCanvas(Canvas):
    """Draws "Page x of y": the page count is known only once every page has been laid out."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._pages: list[dict[str, Any]] = []

    def showPage(self) -> None:
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total = len(self._pages)
        for state in self._pages:
            self.__dict__.update(state)
            self.setFont("Helvetica", 7.5)
            self.setFillColor(colors.grey)
            self.drawRightString(A4[0] - 15 * mm, 9 * mm, f"Page {self._pageNumber} of {total}")
            super().showPage()
        super().save()


def _staff_name(snapshot: dict[str, Any]) -> str:
    """The seller's name as the snapshot holds it. The renderer never reads the database: callers add the name
    of a receipt frozen before `staff_name` existed with `sales.receipts.with_staff_name`."""
    return str(snapshot.get("staff_name") or "").strip()


def receipt_pdf(snapshot: dict[str, Any], number: str) -> bytes:
    """The customer's copy of a receipt or credit note (A4), drawn only from its frozen snapshot: never the
    minimum, the cost or a discount."""
    buffer = io.BytesIO()
    credit = snapshot.get("kind") == "credit_note"
    label = "CREDIT NOTE" if credit else "RECEIPT"
    doc = _document(buffer, A4, f"{label} {number}")
    st = _styles()
    width = A4[0] - 30 * mm
    doc.leftMargin = doc.rightMargin = 15 * mm
    doc.topMargin, doc.bottomMargin = 14 * mm, 18 * mm
    big = ParagraphStyle("big", parent=st["body"], fontName="Helvetica-Bold", fontSize=20, leading=24)
    shop_style = ParagraphStyle("shop", parent=big, textColor=ORANGE)
    label_style = ParagraphStyle("lbl", parent=big, alignment=2, textColor=ORANGE)
    plain = ParagraphStyle("pl", parent=st["body"], fontSize=9, leading=12)
    plain_right = ParagraphStyle("plr", parent=plain, alignment=2)
    muted = ParagraphStyle("mu", parent=plain, textColor=colors.HexColor("#6B7280"), fontSize=7.5)
    cell = ParagraphStyle("ce", parent=st["cell"], fontSize=8.5, leading=10.5)
    cell_right = ParagraphStyle("cr", parent=cell, alignment=2)
    head = ParagraphStyle("hd", parent=cell, textColor=colors.white, fontName="Helvetica-Bold")
    head_right = ParagraphStyle("hr", parent=head, alignment=2)
    detail = ParagraphStyle(
        "de", parent=cell, fontSize=7.5, leading=9.5, textColor=colors.HexColor("#4B5563")
    )

    branch = snapshot.get("branch") or {}
    customer = snapshot.get("customer")
    staff_id = str(snapshot.get("staff") or "")
    staff_name = _staff_name(snapshot)
    served = f"{staff_name} ({staff_id})" if staff_name and staff_id else (staff_name or staff_id or "-")
    method = str(snapshot.get("payment_method", "")).replace("_", " ").title()

    left = [_para(snapshot.get("shop") or SHOP, shop_style), _para(branch.get("name", ""), plain)]
    if branch.get("code"):
        left.append(_para(f"Branch code {branch['code']}", muted))
    right = [
        _para(label, label_style),
        _para(f"No. {number}", plain_right),
        _para(f"{accra_text(snapshot['sold_at'])} (Africa/Accra)", plain_right),
        _para(f"Payment: {method}", plain_right),
    ]
    header = Table(
        [[_logo(24 * mm), left, right]], colWidths=[28 * mm, width * 0.42, width - 28 * mm - width * 0.42]
    )
    header.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LINEBELOW", (0, 0), (-1, 0), 1.5, ORANGE),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ("LEFTPADDING", (0, 0), (0, 0), 0),
                ("RIGHTPADDING", (-1, 0), (-1, 0), 0),
            ]
        )
    )
    story: list[Any] = [header, Spacer(1, 4 * mm)]

    if credit:
        reference = snapshot.get("original_receipt")
        text = "CREDIT NOTE: this sale was cancelled."
        if reference:
            text += f" It reverses receipt {escape(str(reference))}."
        banner = Table([[Paragraph(f"<b>{text}</b>", plain)]], colWidths=[width])
        banner.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), TINT),
                    ("BOX", (0, 0), (-1, -1), 0.75, ORANGE),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story += [banner, Spacer(1, 3 * mm)]

    customer_lines = (
        [_para(customer.get("name", ""), plain)]
        + ([_para(customer["phone"], plain)] if customer.get("phone") else [])
        + ([_para(customer["email"], plain)] if customer.get("email") else [])
        if customer
        else [_para("Walk-in customer (no details recorded)", plain)]
    )
    people = Table(
        [
            [_para("SERVED BY", muted), _para("CUSTOMER", muted), _para("SALE", muted)],
            [
                [_para(served, plain)],
                customer_lines,
                [_para(snapshot.get("sale_reference", ""), plain)],
            ],
        ],
        colWidths=[width * 0.36, width * 0.40, width * 0.24],
    )
    people.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
            ]
        )
    )
    story += [people, Spacer(1, 5 * mm)]

    cols = [width * f for f in (0.30, 0.16, 0.23, 0.07, 0.12, 0.12)]
    data: list[list[Any]] = [
        [
            Paragraph(h, hs)
            for h, hs in (
                ("Item", head),
                ("SKU", head),
                ("Details", head),
                ("Qty", head_right),
                ("Unit price (GHS)", head_right),
                ("Total (GHS)", head_right),
            )
        ]
    ]
    for line in snapshot.get("lines", []):
        details = ", ".join(
            f"{a['name']}: {a['value']}{(' ' + a['unit']) if a.get('unit') else ''}"
            for a in line.get("attributes", [])
        )
        data.append(
            [
                _para(line["item_name"], cell),
                _para(line["sku"], detail),
                _para(details, detail),
                _para(line["quantity"], cell_right),
                _para(line["unit_price"], cell_right),
                _para(line["line_total"], cell_right),
            ]
        )
    items = Table(data, colWidths=cols, repeatRows=1)
    items.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), ORANGE),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, TINT]),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LINEBELOW", (0, -1), (-1, -1), 0.75, ORANGE),
            ]
        )
    )
    story.append(items)
    story.append(Spacer(1, 4 * mm))
    total = Table(
        [
            [
                _para("TOTAL CREDITED (GHS)" if credit else "TOTAL (GHS)", cell),
                _para(snapshot["total"], big_right(big)),
            ]
        ],
        colWidths=[width * 0.28, width * 0.22],
        hAlign="RIGHT",
    )
    total.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), TINT),
                ("BOX", (0, 0), (-1, -1), 1, ORANGE),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    story.append(KeepTogether([total, Spacer(1, 8 * mm), _para("Thank you for shopping with us.", plain)]))

    def first_page(canvas: Any, document: Any) -> None:
        _footer(canvas, snapshot.get("shop") or SHOP, number)

    def later_page(canvas: Any, document: Any) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 8.5)
        canvas.setFillColor(ORANGE)
        canvas.drawString(15 * mm, A4[1] - 9 * mm, f"{snapshot.get('shop') or SHOP}  |  {label} {number}")
        canvas.restoreState()
        _footer(canvas, snapshot.get("shop") or SHOP, number)

    doc.build(story, onFirstPage=first_page, onLaterPages=later_page, canvasmaker=_NumberedCanvas)
    return buffer.getvalue()


def big_right(style: ParagraphStyle) -> ParagraphStyle:
    return ParagraphStyle("bigr", parent=style, alignment=2, fontSize=15, leading=18)


def _footer(canvas: Any, shop: str, number: str) -> None:
    canvas.saveState()
    canvas.setStrokeColor(colors.lightgrey)
    canvas.line(15 * mm, 13 * mm, A4[0] - 15 * mm, 13 * mm)
    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(colors.grey)
    canvas.drawString(15 * mm, 9 * mm, f"{shop}  |  {number}")
    canvas.restoreState()

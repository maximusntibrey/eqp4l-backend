"""Server PDFs for the services module (BSV1.5): the customer payment receipt and the intake receipt.

Same look as the sales receipt (`reports.render.receipt_pdf`). Both are drawn only from a plain dict, never
from the database: the payment receipt from the snapshot frozen on the ledger entry (so it can be printed
again at any time and never changes), the intake receipt from `intake_snapshot` built at print time. Cost,
margin and vendor details never reach either document. A device password is never stored: only a flag shows.
"""

import io
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Spacer, Table, TableStyle

from reports.render import (
    ORANGE,
    SHOP,
    TINT,
    _document,
    _footer,
    _logo,
    _NumberedCanvas,
    _para,
    _styles,
    accra_text,
)
from services.models import ServiceJob
from services.settings_service import ABANDONED_NOTICE

WIDTH = A4[0] - 30 * mm


def _kind_words(kind: str) -> str:
    return kind.replace("_", " ").title()


def intake_snapshot(job: ServiceJob, abandoned_days: int) -> dict[str, Any]:
    customer = job.customer
    return {
        "shop": SHOP,
        "job_reference": job.reference,
        "received_at": job.created_at.isoformat(),
        "branch": {"name": job.location.name, "code": job.location.code},
        "customer": {"name": customer.name, "phone": customer.phone},
        "service_type": job.service_type.name,
        "device": job.device_description,
        "brand": job.device_brand,
        "model": job.device_model,
        "accessories": job.accessories,
        "condition": job.intake_condition,
        "password_held": job.password_held,
        "fault": job.fault_reported,
        "priority": job.priority,
        "expected_ready_date": job.expected_ready_date.isoformat() if job.expected_ready_date else "",
        "terms": ABANDONED_NOTICE.format(days=abandoned_days),
    }


def _frame(
    label: str, number: str, right_lines: list[str], snapshot: dict[str, Any]
) -> tuple[Any, list[Any], dict[str, ParagraphStyle]]:
    buffer = io.BytesIO()
    doc = _document(buffer, A4, f"{label} {number}")
    doc.leftMargin = doc.rightMargin = 15 * mm
    doc.topMargin, doc.bottomMargin = 14 * mm, 18 * mm
    st = _styles()
    big = ParagraphStyle("big", parent=st["body"], fontName="Helvetica-Bold", fontSize=20, leading=24)
    styles = {
        "plain": ParagraphStyle("pl", parent=st["body"], fontSize=9, leading=12),
        "muted": ParagraphStyle(
            "mu", parent=st["body"], textColor=colors.HexColor("#6B7280"), fontSize=7.5, leading=9
        ),
        "shop": ParagraphStyle("shop", parent=big, textColor=ORANGE),
        "label": ParagraphStyle("lbl", parent=big, alignment=2, textColor=ORANGE),
        "right": ParagraphStyle("plr", parent=st["body"], fontSize=9, leading=12, alignment=2),
        "big": big,
    }
    branch = snapshot.get("branch") or {}
    left = [
        _para(snapshot.get("shop") or SHOP, styles["shop"]),
        _para(branch.get("name", ""), styles["plain"]),
    ]
    if branch.get("code"):
        left.append(_para(f"Branch code {branch['code']}", styles["muted"]))
    right = [_para(label, styles["label"])] + [_para(t, styles["right"]) for t in right_lines]
    header = Table(
        [[_logo(24 * mm), left, right]], colWidths=[28 * mm, WIDTH * 0.42, WIDTH - 28 * mm - WIDTH * 0.42]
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
    return (doc, buffer), [header, Spacer(1, 4 * mm)], styles


def _grid(rows: list[tuple[str, str]], styles: dict[str, ParagraphStyle]) -> Table:
    table = Table(
        [[_para(k, styles["muted"]), _para(v or "-", styles["plain"])] for k, v in rows],
        colWidths=[WIDTH * 0.28, WIDTH * 0.72],
    )
    table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.lightgrey),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    return table


def _boxed(text: str, style: ParagraphStyle) -> Table:
    box = Table([[_para(text, style)]], colWidths=[WIDTH])
    box.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), TINT),
                ("BOX", (0, 0), (-1, -1), 0.75, ORANGE),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return box


def _build(handle: Any, story: list[Any], label: str, number: str, shop: str) -> bytes:
    doc, buffer = handle

    def first_page(canvas: Any, document: Any) -> None:
        _footer(canvas, shop, number)

    doc.build(story, onFirstPage=first_page, onLaterPages=first_page, canvasmaker=_NumberedCanvas)
    return bytes(buffer.getvalue())


def payment_receipt_pdf(snapshot: dict[str, Any]) -> bytes:
    """The customer's copy of one ledger entry: a payment receipt, a refund voucher or a reversal note."""
    number = str(snapshot["number"])
    entry = snapshot.get("entry", "payment")
    label = {"refund": "REFUND", "reversal": "REVERSAL"}.get(entry, "RECEIPT")
    handle, story, styles = _frame(
        label,
        number,
        [
            f"No. {number}",
            f"{accra_text(snapshot['received_at'])} (Africa/Accra)",
            f"Job {snapshot['job_reference']}",
        ],
        snapshot,
    )
    customer = snapshot.get("customer") or {}
    if entry == "reversal":
        story += [
            _boxed(
                f"This entry reverses {snapshot.get('reverses')}. Reason: {snapshot.get('reason', '')}",
                styles["plain"],
            ),
            Spacer(1, 3 * mm),
        ]
    method = str(snapshot.get("payment_method", "")).replace("_", " ").title()
    rows = [
        ("Customer", " ".join(x for x in (customer.get("name", ""), customer.get("phone", "")) if x)),
        ("Device", str(snapshot.get("device", ""))),
        ("Service", str(snapshot.get("service_type", ""))),
        ("Payment type", _kind_words(str(snapshot.get("kind", "")))),
        ("Method", method),
        ("Reference", str(snapshot.get("reference", ""))),
        ("Received by", str(snapshot.get("received_by", ""))),
    ]
    if entry == "refund":
        rows.append(("Reason", str(snapshot.get("reason", ""))))
    story += [_grid(rows, styles), Spacer(1, 5 * mm)]
    total = Table(
        [
            [_para("AMOUNT (GHS)", styles["plain"]), _para(snapshot["amount"], _right(styles["big"]))],
        ],
        colWidths=[WIDTH * 0.28, WIDTH * 0.22],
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
    story += [total, Spacer(1, 4 * mm)]
    story.append(
        _grid(
            [
                ("Job charge (GHS)", str(snapshot.get("charge", ""))),
                ("Paid so far (GHS)", str(snapshot.get("paid_total", ""))),
                ("Balance (GHS)", str(snapshot.get("balance", ""))),
            ],
            styles,
        )
    )
    story += [Spacer(1, 8 * mm), _para("Thank you for choosing us.", styles["plain"])]
    return _build(handle, story, label, number, str(snapshot.get("shop") or SHOP))


def _right(style: ParagraphStyle) -> ParagraphStyle:
    return ParagraphStyle("bigr", parent=style, alignment=2, fontSize=15, leading=18)


def intake_receipt_pdf(snapshot: dict[str, Any]) -> bytes:
    """What the customer gets on leaving a device: the device, what came with it, the fault and the terms."""
    number = str(snapshot["job_reference"])
    handle, story, styles = _frame(
        "INTAKE RECEIPT",
        number,
        [f"Job {number}", f"{accra_text(snapshot['received_at'])} (Africa/Accra)"],
        snapshot,
    )
    customer = snapshot.get("customer") or {}
    device = " ".join(x for x in (snapshot.get("brand"), snapshot.get("model")) if x)
    rows = [
        ("Customer", " ".join(x for x in (customer.get("name", ""), customer.get("phone", "")) if x)),
        ("Service", str(snapshot.get("service_type", ""))),
        ("Device", str(snapshot.get("device", ""))),
        ("Brand and model", device),
        ("Accessories received", str(snapshot.get("accessories", ""))),
        ("Condition on arrival", str(snapshot.get("condition", ""))),
        (
            "Password or PIN",
            "Held by the customer / provided" if snapshot.get("password_held") else "Not provided",
        ),
        ("Fault reported", str(snapshot.get("fault", ""))),
        ("Priority", str(snapshot.get("priority", "")).title()),
        ("Expected ready", str(snapshot.get("expected_ready_date", ""))),
    ]
    story += [_grid(rows, styles), Spacer(1, 6 * mm), _boxed(str(snapshot.get("terms", "")), styles["plain"])]
    story += [
        Spacer(1, 8 * mm),
        _para("Please keep this receipt. Bring it when you collect the device.", styles["plain"]),
    ]
    return _build(handle, story, "INTAKE RECEIPT", number, str(snapshot.get("shop") or SHOP))

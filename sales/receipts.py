"""Receipt numbers and frozen receipt snapshots (B14.11, CR5b).

`issue_receipt` runs inside the sale's transaction: it locks the series counter, takes the next number and
stores the snapshot. The snapshot is what the customer may see. It never holds the minimum, the cost or a
discount against the price range (tests/test_b14_receipts.py checks this on every field).
"""

from decimal import Decimal
from typing import Any

from django.db import transaction
from django.utils import timezone

from accounts.models import User
from inventory.models import Attribute
from inventory.services import money
from sales.models import Receipt, ReceiptCounter, ReceiptKind, Sale, SaleLine

SHOP_NAME = "Payless4Laptops"
PREFIX = {ReceiptKind.RECEIPT: "RCP", ReceiptKind.CREDIT_NOTE: "CRN"}


def next_number(kind: str) -> tuple[int, str]:
    """The next number of a series, under a row lock (no gaps, no duplicates)."""
    ReceiptCounter.objects.get_or_create(series=kind)
    counter = ReceiptCounter.objects.select_for_update().get(series=kind)
    counter.last_number += 1
    counter.save(update_fields=["last_number"])
    return counter.last_number, f"{PREFIX[ReceiptKind(kind)]}-{counter.last_number:06d}"


def _key_attributes(line: SaleLine, definitions: dict[int, list[Attribute]]) -> list[dict[str, Any]]:
    values = line.item.dynamic_attributes or {}
    return [
        {"name": a.name, "unit": a.unit, "value": values.get(a.internal_key)}
        for a in definitions.get(line.item.category_id, [])
        if values.get(a.internal_key) not in (None, "")
    ]


def build_snapshot(
    sale: Sale, lines: list[SaleLine], *, kind: str, original: str | None = None
) -> dict[str, Any]:
    definitions: dict[int, list[Attribute]] = {}
    for attribute in Attribute.objects.filter(show_in_list=True, is_active=True).order_by(
        "display_order", "id"
    ):
        definitions.setdefault(attribute.category_id, []).append(attribute)
    customer = sale.customer
    snapshot: dict[str, Any] = {
        "kind": kind,
        "shop": SHOP_NAME,
        "branch": {"code": sale.location.code, "name": sale.location.name},
        "sale_reference": sale.reference,
        "sold_at": sale.sold_at.isoformat(),  # UTC; shown in Africa/Accra by the client
        "staff": sale.staff.login_id,
        "staff_name": sale.staff.full_name,
        "customer": (
            {"name": customer.name, "phone": customer.phone, "email": customer.email} if customer else None
        ),
        "payment_method": sale.payment_method.code,
        "lines": [
            {
                "sku": ln.item.sku,
                "item_name": ln.item.name,
                "category": ln.item.category.name,
                "attributes": _key_attributes(ln, definitions),
                "quantity": ln.quantity,
                "unit_price": money(ln.unit_price),
                "line_total": money(ln.line_total),
            }
            for ln in lines
        ],
        "total": money(sum((ln.line_total for ln in lines), Decimal("0.00"))),
    }
    if original:
        snapshot["original_receipt"] = original
    return snapshot


def with_staff_name(snapshot: dict[str, Any]) -> dict[str, Any]:
    """A copy of the snapshot with `staff_name` filled in. Receipts frozen before the name existed have only
    the login ID: the name is looked up from it, for display only (the stored snapshot is never rewritten)."""
    out = dict(snapshot)
    if str(out.get("staff_name") or "").strip():
        return out
    login = str(out.get("staff") or "")
    name = ""
    if login:
        name = (
            User.objects.filter(login_id=login).values_list("full_name", flat=True).first()
            or (
                # a retired ID (CR13 rename) still names its person
                User.objects.filter(retired_ids__login_id=login).values_list("full_name", flat=True).first()
            )
            or ""
        )
    out["staff_name"] = name or ""
    return out


def issue_receipt(sale: Sale, kind: str = ReceiptKind.RECEIPT, original: str | None = None) -> Receipt:
    with transaction.atomic():
        lines = list(sale.lines.select_related("item__category").order_by("id"))
        sequence, number = next_number(kind)
        return Receipt.objects.create(
            number=number,
            sequence=sequence,
            kind=kind,
            sale=sale,
            snapshot=build_snapshot(sale, lines, kind=kind, original=original),
            issued_at=timezone.now(),
        )

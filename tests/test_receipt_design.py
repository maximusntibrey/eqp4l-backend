# ruff: noqa: F811  (fixtures imported from another test module)
"""Owner extras, Day 15: the seller's name on the receipt, and the redesigned receipt / credit note PDF."""

import copy
import re
from pathlib import Path
from typing import Any

import pytest

from reports import render
from reports.render import receipt_pdf
from sales.models import Receipt
from sales.receipts import with_staff_name
from tests.test_b14_receipt_pdf import URL, item, sold  # noqa: F401 (fixtures)

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _plain_pdf(settings: Any) -> None:
    settings.PDF_COMPRESSION = False


def snapshot(lines: int = 1, **over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "kind": "receipt",
        "shop": "Payless4Laptops",
        "branch": {"code": "BR-A", "name": "Branch A"},
        "sale_reference": "SAL-000009",
        "sold_at": "2026-12-04T10:00:00+00:00",
        "staff": "USR-0042",
        "staff_name": "Kofi Boateng",
        "customer": {"name": "Ama Mensah", "phone": "+233244000000", "email": "ama@example.com"},
        "payment_method": "mobile_money",
        "lines": [
            {
                "sku": f"SKU-{i:03d}",
                "item_name": f"Laptop number {i} with a very long descriptive name that has to wrap " * 2,
                "attributes": [{"name": "RAM", "unit": "GB", "value": "16"}],
                "quantity": 2,
                "unit_price": "1250.00",
                "line_total": "2500.00",
            }
            for i in range(lines)
        ],
        "total": "2500.00",
    }
    data.update(over)
    return data


def plain(pdf: bytes) -> bytes:
    """The PDF string escapes of parentheses undone, so visible text can be searched."""
    return pdf.replace(rb"\(", b"(").replace(rb"\)", b")")


def pages(pdf: bytes) -> int:
    return len(re.findall(rb"/Type /Page\b(?!s)", pdf))


def test_snapshot_and_sale_carry_the_seller_name_and_login(
    sold: dict[str, Any], users: dict[str, Any]
) -> None:
    receipt = Receipt.objects.get()
    assert receipt.snapshot["staff"] == users["ba"].login_id
    assert receipt.snapshot["staff_name"] == users["ba"].full_name != ""
    sale = sold["ba"].get(f"/api/v1/sales/{sold['sale']['id']}/").json()
    assert sale["staff_name"] == users["ba"].full_name and sale["staff"] == users["ba"].login_id
    listed = sold["ba"].get(f"/api/v1/sales/{sold['sale']['id']}/receipts/").json()
    assert listed[0]["snapshot"]["staff_name"] == users["ba"].full_name


def test_pdf_shows_served_by_name_and_login(sold: dict[str, Any], users: dict[str, Any]) -> None:
    body = plain(sold["ba"].get(URL.format(sold["number"])).content)
    assert f"{users['ba'].full_name} ({users['ba'].login_id})".encode() in body


def test_pdf_layout_content() -> None:
    body = plain(receipt_pdf(snapshot(), "RCP-000009"))
    assert body.startswith(b"%PDF-") and body.rstrip().endswith(b"%%EOF")
    for text in (
        b"Kofi Boateng (USR-0042)",
        b"RCP-000009",
        b"04 Dec 2026 10:00",
        b"Mobile Money",
        b"Branch A",
        b"Ama Mensah",
        b"ama@example.com",
        b"SKU-000",
        b"RAM: 16 GB",
        b"1250.00",
        b"2500.00",
        b"Thank you for shopping with us.",
        b"Page 1 of 1",
    ):
        assert text in body, text
    assert b"/Subtype /Image" in body  # the logo
    assert len(body) < 60_000  # the 4096 px logo is scaled down, not embedded whole


def test_old_snapshot_without_a_name_looks_the_name_up_and_never_crashes(
    users: dict[str, Any], db: Any
) -> None:
    old = snapshot()
    del old["staff_name"]
    old["staff"] = users["ba"].login_id
    frozen = copy.deepcopy(old)
    body = plain(receipt_pdf(with_staff_name(old), "RCP-000001"))
    assert f"{users['ba'].full_name} ({users['ba'].login_id})".encode() in body
    assert old == frozen  # the snapshot is not rewritten


def test_old_snapshot_with_an_unknown_login_shows_the_login_only() -> None:
    old = snapshot(staff="USR-9999")
    del old["staff_name"]
    body = plain(receipt_pdf(old, "RCP-000001"))  # the renderer alone shows the login only
    assert b"USR-9999" in body and b"(None" not in body


@pytest.mark.django_db
def test_missing_customer_and_missing_staff_do_not_crash() -> None:
    body = receipt_pdf(snapshot(customer=None, staff="", staff_name=""), "RCP-000002")
    assert b"Walk-in customer" in body


def test_credit_note_is_labelled_with_the_original_receipt() -> None:
    body = receipt_pdf(snapshot(kind="credit_note", original_receipt="RCP-000007"), "CRN-000003")
    for text in (b"CREDIT NOTE", b"CRN-000003", b"RCP-000007", b"TOTAL CREDITED"):
        assert text in body, text


def test_many_lines_page_break_with_a_repeated_header_and_numbers() -> None:
    body = plain(receipt_pdf(snapshot(lines=60), "RCP-000010"))
    count = pages(body)
    assert count >= 2
    assert f"Page {count} of {count}".encode() in body and b"Page 1 of" in body
    assert body.count(b"Unit price") == count  # the table header repeats on every page
    assert b"SKU-059" in body


def test_pdf_never_shows_minimum_or_discount_words() -> None:
    body = receipt_pdf(snapshot(), "RCP-000011").lower()
    for word in (b"discount", b"minimum", b"cost", b"min_price", b"max_price"):
        assert word not in body, word


def test_logo_is_found_and_the_assets_folder_is_shipped_in_docker() -> None:
    assert render.LOGO_PATH.is_file()
    ignored = (ROOT / ".dockerignore").read_text().split()
    assert "assets" not in ignored and "assets/" not in ignored
    assert "COPY --chown=app:app . ." in (ROOT / "Dockerfile").read_text()  # the whole tree, assets included


def test_a_missing_logo_still_prints(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    render._logo_bytes.cache_clear()
    monkeypatch.setattr(render, "LOGO_PATH", tmp_path / "nope.png")
    try:
        body = receipt_pdf(snapshot(), "RCP-000012")
        assert body.startswith(b"%PDF-") and b"/Subtype /Image" not in body
    finally:
        render._logo_bytes.cache_clear()

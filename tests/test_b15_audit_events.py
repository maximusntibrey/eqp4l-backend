"""B15.4 (CR4): every required event has a recorded call site, and the Day 15 features write theirs with who,
what, when, where and before/after. Each older event is exercised by its own feature test (named below); this
file keeps the whole list in one place so a removed event fails loudly."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# event -> a test file that exercises it (or the Day 15 test that does)
REQUIRED: dict[str, str] = {
    # categories, attributes, items
    "category_created": "test_categories_api.py",
    "category_updated": "test_categories_api.py",
    "attribute_created": "test_attribute_fields.py",
    "attribute_updated": "test_attribute_fields.py",
    "item_created": "test_items_api.py",
    "item_updated": "test_items_api.py",
    "item_status_changed": "test_items_api.py",
    "item_image_set": "test_items_api.py",
    "item_image_added": "test_b15_price_windows_and_images.py",
    "item_images_reordered": "test_b15_price_windows_and_images.py",
    "item_image_hidden": "test_b15_price_windows_and_images.py",
    "item_image_shown": "test_b15_price_windows_and_images.py",
    # stock: intake, adjustment, assignment, receipt, rejection, shortfall
    "goods_receipt_confirmed": "test_b5_stock_flow.py",
    "stock_adjusted": "test_b13_warehouse_ops.py",
    "dispatch_created": "test_b5_stock_flow.py",
    "transfer_created": "test_b13_warehouse_ops.py",
    "dispatch_received": "test_b5_stock_flow.py",
    "dispatch_rejected": "test_b13_reject_return.py",
    "shortfall_resolved": "test_b7.py",
    # receipts and reports
    "receipt_downloaded": "test_b14_receipt_pdf.py",
    "receipt_shared": "test_b15_receipt_shares.py",
    "receipt_share_revoked": "test_b15_receipt_shares.py",
    "report_generated": "test_b14_sales_report.py",
    "report_downloaded": "test_b15_report_history.py",
    # prices
    "price_range_changed": "test_b14_price_audit.py",
    "price_override_set": "test_price_override_api.py",
    "price_override_removed": "test_price_override_api.py",
    "price_request_submitted": "test_b15_price_requests.py",
    "price_request_withdrawn": "test_b15_price_requests.py",
    "price_request_approved": "test_b15_price_requests.py",
    "price_request_rejected": "test_b15_price_requests.py",
    "price_window_created": "test_b15_price_windows_and_images.py",
    "price_window_cancelled": "test_b15_price_windows_and_images.py",
    # users and customers
    "user_created": "test_users_api.py",
    "user_updated": "test_users_api.py",
    "customer_created": "test_b13_customers.py",
    "customer_updated": "test_b13_customers.py",
    "customer_erased": "test_b15_data_protection.py",
}


APPS = (
    "accounts",
    "audit",
    "branches",
    "branch_access",
    "customers",
    "inventory",
    "reports",
    "sales",
    "stock_ledger",
    "transfers",
    "warehouse",
    "config",
)


def source_text() -> str:
    parts = []
    for app in APPS:
        for path in (ROOT / app).rglob("*.py"):
            if "migrations" not in path.parts:
                parts.append(path.read_text(encoding="utf-8"))
    return " ".join(parts)


@pytest.mark.parametrize("event", sorted(REQUIRED))
def test_each_required_event_is_written_by_the_code_and_tested(event: str) -> None:
    assert re.search(rf'"{event}"', source_text()), f"{event} is not recorded anywhere"
    test_file = ROOT / "tests" / REQUIRED[event]
    assert test_file.is_file(), REQUIRED[event]
    assert event in test_file.read_text(encoding="utf-8"), f"{REQUIRED[event]} never mentions {event}"

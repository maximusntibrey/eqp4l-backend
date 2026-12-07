"""B15.5 (CR5a): consent stored with the sale, retention command, role access list, export and erase."""

import json
import re
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from audit.models import AuditEvent
from customers import privacy
from customers.models import Customer
from inventory.models import Item, ItemPrice
from roles import constants as c
from roles.permissions import ROLE_ACTIONS
from sales.models import Sale
from tests import factories
from tests.api import call
from tests.test_b6_sales import stock
from tests.test_b14_price_audit import at_branch

ROOT = Path(__file__).resolve().parent.parent
WORDING = "I agree that Payless4Laptops keeps my details to issue receipts."


@pytest.fixture
def item(locations: dict[str, Any]) -> Item:
    row = Item.objects.create(sku="SKU-DP", name="DP", category=factories.category("Laptop"), status="active")
    ItemPrice.objects.create(item=row, min_price=Decimal("80.00"), max_price=Decimal("100.00"))
    stock(locations["a"], row, 20)
    return row


def sell(client: Any, item: Item, phone: str = "0244123456", consent: str = WORDING) -> Any:
    body = {
        "payment_method": "cash",
        "customer": {
            "name": "Ama Mensah",
            "phone": phone,
            "email": "ama@example.com",
            "consent_text": consent,
        },
        "lines": [{"item_id": item.pk, "quantity": 1}],
    }
    return call(client, "POST", "/api/v1/sales/", body)


def age(customer: Customer, days: int) -> None:
    """Make the customer's only activity `days` old."""
    moment = timezone.now() - timedelta(days=days)
    Sale.objects.filter(customer=customer).update(sold_at=moment)
    Customer.objects.filter(pk=customer.pk).update(created_at=moment)


def test_every_sale_stores_the_consent_wording_and_time(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    assert sell(ba, item).status_code == 201
    assert sell(ba, item, consent="").status_code == 201  # an existing customer, no wording shown this time
    assert sell(ba, item, consent="Newer wording").status_code == 201
    first, second, third = Sale.objects.order_by("id")
    assert first.consent_text == WORDING and first.consent_at is not None
    assert second.consent_text == "" and second.consent_at is None
    assert third.consent_text == "Newer wording"
    assert Customer.objects.get().consent_text == WORDING  # the customer keeps the first wording


def test_retention_erases_only_customers_past_the_period(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    sell(ba, item, "0244000001")
    sell(ba, item, "0244000002")
    old, recent = Customer.objects.order_by("id")
    age(old, 3000)
    age(recent, 100)
    assert privacy.apply_retention(dry_run=True) == [old.reference]
    old.refresh_from_db()
    assert old.erased_at is None  # a dry run changes nothing
    assert privacy.apply_retention() == [old.reference]
    old.refresh_from_db()
    recent.refresh_from_db()
    assert old.name == privacy.ERASED_NAME and old.email == "" and old.consent_text == "" and old.erased_at
    assert old.phone.startswith("+999") and "0244000001" not in old.phone and "244000001" not in old.phone
    assert recent.erased_at is None and recent.name == "Ama Mensah"
    assert privacy.apply_retention() == []  # idempotent
    assert Sale.objects.filter(customer=old).count() == 1  # the sale and its totals remain


def test_a_recent_sale_keeps_an_old_customer(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    sell(ba, item)
    customer = Customer.objects.get()
    Customer.objects.filter(pk=customer.pk).update(created_at=timezone.now() - timedelta(days=4000))
    assert privacy.apply_retention() == []


def test_the_command_has_a_floor_and_a_dry_run(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    sell(ba, item)
    age(Customer.objects.get(), 4000)
    out = StringIO()
    call_command("customer_retention", "--dry-run", stdout=out)
    assert "would erase 1" in out.getvalue() and Customer.objects.get().erased_at is None
    with pytest.raises(SystemExit):
        call_command("customer_retention", "--days", "5", stderr=StringIO())
    out = StringIO()
    call_command("customer_retention", stdout=out)
    assert "erased 1" in out.getvalue() and Customer.objects.get().erased_at is not None


def test_the_erase_audit_event_holds_no_personal_values(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    sell(ba, item)
    customer = Customer.objects.get()
    out = StringIO()
    call_command("customer_erase", customer.reference, "--reason", "Customer request 2026-12-05", stdout=out)
    event = AuditEvent.objects.get(action="customer_erased")
    assert event.target_ref == customer.reference
    stored = json.dumps([event.before_values, event.after_values])
    for secret in ("Ama", "0244123456", "ama@example.com", "233244123456"):
        assert secret not in stored
    call_command("customer_erase", customer.reference, "--reason", "again", stdout=out)
    assert (
        "already erased" in out.getvalue()
        and AuditEvent.objects.filter(action="customer_erased").count() == 1
    )
    with pytest.raises(CommandError):
        call_command("customer_erase", "CUS-999999", "--reason", "x")
    with pytest.raises(CommandError):
        call_command("customer_erase", customer.reference, "--reason", "  ")


def test_an_erased_phone_can_come_back_as_a_new_customer(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    sell(ba, item)
    old = Customer.objects.get()
    privacy.erase_customer(old.pk, reason="request")
    assert sell(ba, item).status_code == 201
    assert (
        Customer.objects.count() == 2
        and Customer.objects.filter(erased_at__isnull=True).get().name == "Ama Mensah"
    )


def test_export_lists_the_record_sales_and_consent(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = at_branch(users, "ba", locations["a"])
    sell(ba, item)
    customer = Customer.objects.get()
    out = StringIO()
    call_command("customer_export", customer.reference, stdout=out)
    data = json.loads(out.getvalue())
    assert (
        data["name"] == "Ama Mensah" and data["phone"] == "+233244123456" and data["consent_text"] == WORDING
    )
    assert len(data["sales"]) == 1 and data["sales"][0]["consent_text"] == WORDING
    assert data["sales"][0]["receipts"][0].startswith("RCP-")
    with pytest.raises(CommandError):
        call_command("customer_export", "nonsense")


def test_the_policy_role_table_matches_the_permission_table() -> None:
    doc = (ROOT / "docs" / "DATA_PROTECTION.md").read_text(encoding="utf-8")
    section = doc.split("## Who can see customer data", 1)[1].split("##", 1)[0]
    rows = {m.group(1): m.group(2) for m in re.finditer(r"^\| ([A-Za-z_ ]+) \| ([^|]+) \|", section, re.M)}
    expectations = {
        "Super Admin": c.SUPER_ADMIN,
        "Warehouse Admin": c.WAREHOUSE_ADMIN,
        "Branch Admin": c.BRANCH_ADMIN,
        "Front Staff": c.FRONT_STAFF,
        "central_warehouse": c.CENTRAL_WAREHOUSE,
    }
    for label, role in expectations.items():
        has_view = "customers.view" in ROLE_ACTIONS[role]
        assert (rows[label].strip() != "none") == has_view, label
        assert ("customers.edit" in ROLE_ACTIONS[role]) == (_edit(section, label) == "yes"), label


def _edit(section: str, label: str) -> str:
    for line in section.splitlines():
        cells = [x.strip() for x in line.strip("|").split("|")]
        if cells and cells[0] == label:
            return cells[3]
    return ""

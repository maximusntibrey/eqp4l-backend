"""B14.12 (CR4): every audit-bearing surface is closed to Front Staff and central_warehouse, and no audit row
holds a customer's contact details (the PII-safe rule)."""

import json
from decimal import Decimal
from typing import Any

import pytest

from audit.models import AuditEvent
from inventory.models import Item, ItemPrice
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock
from tests.test_b14_price_audit import at_branch, sell

CUSTOMER = {"name": "Ama Mensah", "phone": "0244123456", "email": "ama.secret@example.com"}


@pytest.fixture
def traffic(users: dict[str, Any], locations: dict[str, Any]) -> None:
    item = Item.objects.create(
        sku="SKU-SW", name="Sweep", category=factories.category("Laptop"), status="active"
    )
    ItemPrice.objects.create(item=item, min_price=Decimal("80.00"), max_price=Decimal("100.00"))
    stock(locations["a"], item, 5)
    ba = at_branch(users, "ba", locations["a"])
    sale = call(
        ba,
        "POST",
        "/api/v1/sales/",
        {"payment_method": "cash", "customer": CUSTOMER, "lines": [{"item_id": item.pk, "quantity": 1}]},
    ).json()
    assert (
        call(
            ba, "POST", f"/api/v1/sales/{sale['id']}/cancel/", {"reason": "Customer returned it"}
        ).status_code
        == 200
    )
    assert sell(ba, item, "1.00").status_code == 400  # a blocked attempt is audited too
    customer_id = sale["customer"]["id"]
    edit = call(
        client_as(users["sa"]), "PATCH", f"/api/v1/customers/{customer_id}/", {"name": "Ama M. Mensah"}
    )
    assert edit.status_code == 200, edit.content


@pytest.mark.parametrize("role", ["fs", "cw"])
@pytest.mark.parametrize(
    "path", ["/api/v1/activity-log/", "/api/v1/activity-log/export/", "/api/v1/dashboard/"]
)
def test_front_staff_and_central_warehouse_get_403_on_every_audit_surface(
    role: str, path: str, users: dict[str, Any], traffic: None
) -> None:
    response = call(client_as(users[role]), "GET", path)
    assert response.status_code == 403
    assert "ama" not in response.content.decode().lower()


@pytest.mark.parametrize("role", ["fs", "cw"])
def test_no_menu_or_home_link_points_at_an_audit_surface(role: str, users: dict[str, Any]) -> None:
    me = call(client_as(users[role]), "GET", "/api/v1/auth/me/").json()
    keys = {m["key"] for m in me["menu"]} | {m["key"] for m in me.get("home_links", [])}
    assert not keys & {"activity", "audit", "shortfalls"}


def test_no_audit_row_holds_a_customers_contact_details(traffic: None) -> None:
    assert AuditEvent.objects.filter(action__in=["sale_recorded", "sale_cancelled"]).count() == 2
    for event in AuditEvent.objects.all():
        text = json.dumps([event.before_values, event.after_values, event.target_ref]).lower()
        for secret in ("0244123456", "244123456", "ama.secret", "example.com"):
            assert secret not in text, (event.action, secret)


def test_the_activity_log_shown_to_admins_leaks_no_customer_contact(
    users: dict[str, Any], traffic: None
) -> None:
    for role in ("sa", "ba"):
        body = call(
            client_as(users[role]), "GET", "/api/v1/activity-log/", {"page_size": 100}
        ).content.decode()
        export = call(client_as(users[role]), "GET", "/api/v1/activity-log/export/").content.decode()
        for blob in (body, export):
            assert "0244123456" not in blob and "ama.secret" not in blob

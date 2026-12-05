"""X14.1 (CR8, owner decision 2026-12-04): the minimum price never leaks.

Front Staff never see a minimum anywhere (including error messages); central_warehouse never; Branch Admin
see the own-branch effective range (items endpoints only) and never another branch's; Super Admin and
Warehouse Admin see ranges where the matrix allows. The public never (no public API yet: B15.x).
"""

from decimal import Decimal
from typing import Any

import pytest

from inventory.models import BranchPrice, Item, ItemPrice
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

pytestmark = pytest.mark.django_db

BASE_MIN, A_MIN, B_MIN = "73.17", "68.41", "61.37"
ALL_MINS = (BASE_MIN, A_MIN, B_MIN)
ITEM_PATHS = ("/api/v1/items/", "/api/v1/items/{id}/", "/api/v1/items/?q=Leak")
OTHER_PATHS = (
    "/api/v1/items/{id}/branch-availability/",
    "/api/v1/stock/",
    "/api/v1/stock/movements/",
    "/api/v1/sales/",
    "/api/v1/sales/{sale}/",
    "/api/v1/activity-log/",
    "/api/v1/notifications/",
    "/api/v1/dashboard/",
    "/api/v1/customers/",
    "/api/v1/customers/{customer}/sales/",
    "/api/v1/dispatches/",
    "/api/v1/dispatches/waiting/",
    "/api/v1/goods-receipts/",
    "/api/v1/stock-adjustments/",
    "/api/v1/shortfalls/",
    "/api/v1/auth/me/",
    "/api/v1/working-branch/",
    "/api/v1/branches/",
)


@pytest.fixture
def world(users: dict[str, Any], locations: dict[str, Any]) -> dict[str, Any]:
    item = Item.objects.create(
        sku="SKU-LEAK",
        name="Leak laptop",
        category=factories.category("Laptop"),
        status="active",
    )
    ItemPrice.objects.create(item=item, min_price=Decimal(BASE_MIN), max_price=Decimal("100.00"))
    for key, low in (("a", A_MIN), ("b", B_MIN)):
        BranchPrice.objects.create(
            item=item, location=locations[key], min_price=Decimal(low), max_price=Decimal("99.00"), reason="r"
        )
    stock(locations["a"], item, 20)
    stock(locations["b"], item, 20)
    stock(locations["wh"], item, 20)
    sa = client_as(users["sa"])
    # Generate audit rows and notifications that touch ranges.
    body = {"branch_ids": [locations["a"].pk], "min_price": A_MIN, "max_price": "99.00", "reason": "demand"}
    assert call(sa, "PUT", f"/api/v1/items/{item.pk}/price-overrides/", body).status_code in (200, 201)
    assert (
        call(
            sa, "PATCH", f"/api/v1/items/{item.pk}/", {"min_price": BASE_MIN, "max_price": "100.00"}
        ).status_code
        == 200
    )
    fs = client_as(users["fs"])
    assert call(fs, "PUT", "/api/v1/working-branch/", {"branch_id": locations["a"].pk}).status_code == 200
    sale = call(
        fs,
        "POST",
        "/api/v1/sales/",
        {
            "payment_method": "cash",
            "customer": {"name": "Ama Mensah", "phone": "0244123456"},
            "lines": [{"item_id": item.pk, "quantity": 1, "unit_price": "90.00"}],
        },
    )
    assert sale.status_code == 201, sale.content
    return {"item": item, "sale": sale.json()["id"], "customer": sale.json()["customer"]["id"]}


def dump(client: Any, world: dict[str, Any], paths: tuple[str, ...]) -> str:
    out = ""
    for path in paths:
        url = path.format(id=world["item"].pk, sale=world["sale"], customer=world["customer"])
        out += call(client, "GET", url).content.decode()
    return out


def test_front_staff_never_sees_a_minimum_on_any_endpoint(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    fs = client_as(users["fs"])
    text = dump(fs, world, ITEM_PATHS + OTHER_PATHS)
    assert "min_price" not in text and "min_price_snapshot" not in text
    assert not any(value in text for value in ALL_MINS)
    item = call(fs, "GET", f"/api/v1/items/{world['item'].pk}/").json()
    assert item["max_price"] == "99.00" and "min_price" not in item  # the working branch's maximum is shown


def test_front_staff_sale_errors_do_not_reveal_a_bound(
    users: dict[str, Any], locations: dict[str, Any], world: dict[str, Any]
) -> None:
    fs = client_as(users["fs"])
    call(fs, "PUT", "/api/v1/working-branch/", {"branch_id": locations["a"].pk})
    for price in ("1.00", "99.01", "68.40"):
        res = call(
            fs,
            "POST",
            "/api/v1/sales/",
            {
                "payment_method": "cash",
                "customer": {"name": "Ama Mensah", "phone": "0244123456"},
                "lines": [{"item_id": world["item"].pk, "quantity": 1, "unit_price": price}],
            },
        )
        assert res.status_code == 400
        text = res.content.decode()
        assert "outside the allowed range" in res.json()["errors"][0]["message"]
        assert not any(value in text for value in ALL_MINS) and "99.00" not in text and "100.00" not in text


def test_no_minimum_message_does_not_carry_a_bound(
    users: dict[str, Any], locations: dict[str, Any], world: dict[str, Any]
) -> None:
    ItemPrice.objects.filter(item=world["item"]).update(min_price=None)
    BranchPrice.objects.filter(item=world["item"]).delete()
    fs = client_as(users["fs"])
    call(fs, "PUT", "/api/v1/working-branch/", {"branch_id": locations["a"].pk})
    res = call(
        fs,
        "POST",
        "/api/v1/sales/",
        {
            "payment_method": "cash",
            "customer": {"name": "Ama Mensah", "phone": "0244123456"},
            "lines": [{"item_id": world["item"].pk, "quantity": 1}],
        },
    )
    assert res.status_code == 400 and not any(value in res.content.decode() for value in ALL_MINS)


def test_central_warehouse_never_sees_a_minimum(users: dict[str, Any], world: dict[str, Any]) -> None:
    text = dump(client_as(users["cw"]), world, ITEM_PATHS + OTHER_PATHS)
    assert "min_price" not in text and not any(value in text for value in ALL_MINS)


def test_branch_admin_sees_only_the_own_branch_range_and_only_on_item_endpoints(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    ba = client_as(users["ba"])
    item = call(ba, "GET", f"/api/v1/items/{world['item'].pk}/").json()
    assert (item["min_price"], item["max_price"]) == (A_MIN, "99.00")
    listing = call(ba, "GET", "/api/v1/items/").json()["results"][0]
    assert listing["min_price"] == A_MIN
    items_text = dump(ba, world, ITEM_PATHS)
    assert BASE_MIN not in items_text and B_MIN not in items_text  # base and other branch never
    other = dump(ba, world, OTHER_PATHS)
    assert "min_price" not in other and not any(value in other for value in ALL_MINS)


def test_branch_admin_sale_errors_state_no_bound(users: dict[str, Any], world: dict[str, Any]) -> None:
    ba = client_as(users["ba"])
    res = call(
        ba,
        "POST",
        "/api/v1/sales/",
        {
            "payment_method": "cash",
            "customer": {"name": "Ama Mensah", "phone": "0244123456"},
            "lines": [{"item_id": world["item"].pk, "quantity": 1, "unit_price": "1.00"}],
        },
    )
    assert res.status_code == 400 and not any(value in res.content.decode() for value in ALL_MINS)


def test_sale_and_receipt_style_responses_carry_no_minimum_for_any_seller(
    users: dict[str, Any], locations: dict[str, Any], world: dict[str, Any]
) -> None:
    for key in ("ba", "sa", "fs"):
        client = client_as(users[key])
        call(client, "PUT", "/api/v1/working-branch/", {"branch_id": locations["a"].pk})
        res = call(
            client,
            "POST",
            "/api/v1/sales/",
            {
                "payment_method": "cash",
                "customer": {"name": "Ama Mensah", "phone": "0244123456"},
                "lines": [{"item_id": world["item"].pk, "quantity": 1, "unit_price": "95.00"}],
            },
        )
        assert res.status_code == 201, res.content
        assert "min_price" not in res.content.decode()
        sid = res.json()["id"]
        detail = call(client, "GET", f"/api/v1/sales/{sid}/").content.decode()
        assert "min_price" not in detail and not any(value in detail for value in ALL_MINS)


def test_super_admin_and_warehouse_admin_see_ranges_where_the_matrix_allows(
    users: dict[str, Any], world: dict[str, Any]
) -> None:
    for key in ("sa", "wa"):
        item = call(client_as(users[key]), "GET", f"/api/v1/items/{world['item'].pk}/").json()
        assert item["min_price"] == BASE_MIN
        ov = call(client_as(users[key]), "GET", f"/api/v1/items/{world['item'].pk}/price-overrides/")
        assert ov.status_code == 200 and B_MIN in ov.content.decode()
    # the costed sale (SA only) shows the snapshot; WA is refused
    assert call(client_as(users["wa"]), "GET", f"/api/v1/costed-sales/{world['sale']}/").status_code == 403
    assert (
        "min_price"
        in call(client_as(users["sa"]), "GET", f"/api/v1/costed-sales/{world['sale']}/").content.decode()
    )

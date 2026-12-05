"""B13.6, B13.7, B13.8, B13.17 (CR2, CR8): role-aware price readers, the actual sale price inside the branch's
effective range, sale-line snapshots, and the nullable minimum.
"""

import uuid
from decimal import Decimal
from typing import Any

import pytest

from inventory.models import BranchPrice, Item, ItemPrice, StockBalance
from sales.models import Sale, SaleLine
from stock_ledger.models import StockMovement
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

pytestmark = pytest.mark.django_db
SALES = "/api/v1/sales/"
CUSTOMER = {"name": "Ama Mensah", "phone": "0244123456"}


def make_item(sku: str = "SKU-R", low: str | None = "80.00", high: str = "100.00") -> Item:
    item = Item.objects.create(
        sku=sku,
        name=f"Item {sku}",
        category=factories.category("Laptop"),
        status="active",
    )
    ItemPrice.objects.create(item=item, min_price=Decimal(low) if low else None, max_price=Decimal(high))
    return item


@pytest.fixture
def item(locations: dict[str, Any]) -> Item:
    row = make_item()
    stock(locations["a"], row, 20)
    stock(locations["b"], row, 20)
    return row


@pytest.fixture
def sa_at_a(users: dict[str, Any], locations: dict[str, Any]) -> Any:
    client = client_as(users["sa"])
    assert call(client, "PUT", "/api/v1/working-branch/", {"branch_id": locations["a"].pk}).status_code == 200
    return client


def sell(client: Any, item: Item, quantity: int = 1, price: str | None = None, **extra: Any) -> Any:
    line: dict[str, Any] = {"item_id": item.pk, "quantity": quantity}
    if price is not None:
        line["unit_price"] = price
    return call(
        client, "POST", SALES, {"payment_method": "cash", "customer": CUSTOMER, "lines": [line]}, **extra
    )


def override(item: Item, branch: Any, low: str, high: str, user: Any) -> None:
    BranchPrice.objects.create(item=item, location=branch, min_price=low, max_price=high, reason="r")


# ---- B13.6: role-aware readers ----------------------------------------------------------------------------


def test_sa_and_wa_see_the_full_base_range_ba_and_fs_their_own_branch_effective_range(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    override(item, locations["a"], "85.00", "95.00", users["sa"])
    for key in ("sa", "wa"):
        row = call(client_as(users[key]), "GET", f"/api/v1/items/{item.pk}/").json()
        assert (row["min_price"], row["max_price"]) == ("80.00", "100.00")
    ba = call(client_as(users["ba"]), "GET", f"/api/v1/items/{item.pk}/").json()
    assert (ba["min_price"], ba["max_price"]) == ("85.00", "95.00")  # branch A override
    fs = client_as(users["fs"])
    call(fs, "PUT", "/api/v1/working-branch/", {"branch_id": locations["b"].pk})
    row = call(fs, "GET", f"/api/v1/items/{item.pk}/").json()
    # Owner decision 2026-12-04: Front Staff see the branch's maximum only, never the minimum
    assert "min_price" not in row and row["max_price"] == "100.00"  # branch B has no override
    listing = call(fs, "GET", "/api/v1/items/").json()["results"][0]
    assert "min_price" not in listing and listing["max_price"] == "100.00"


def test_the_central_warehouse_sees_the_maximum_only(users: dict[str, Any], item: Item) -> None:
    client = client_as(users["cw"])
    for payload in (
        call(client, "GET", f"/api/v1/items/{item.pk}/").json(),
        call(client, "GET", "/api/v1/items/").json()["results"][0],
    ):
        assert "min_price" not in payload and payload["max_price"] == "100.00"
    assert "80.00" not in call(client, "GET", "/api/v1/items/", {"q": "Item"}).content.decode()


def test_another_branchs_price_never_appears_in_a_branch_users_answers(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    override(item, locations["b"], "70.00", "90.00", users["sa"])  # a secret of branch B
    ba = client_as(users["ba"])  # branch A
    seen = ""
    for path in (
        f"/api/v1/items/{item.pk}/",
        "/api/v1/items/",
        "/api/v1/stock/",
        "/api/v1/items/?q=Item",
    ):
        seen += call(ba, "GET", path).content.decode()
    assert "70.00" not in seen and "90.00" not in seen
    # B14.7: the availability lookup shows another branch's maximum, never its minimum
    lookup = call(ba, "GET", f"/api/v1/items/{item.pk}/branch-availability/").content.decode()
    assert "70.00" not in lookup and "90.00" in lookup


def test_the_sale_response_hides_the_minimum_from_branch_staff_and_the_costed_one_shows_it(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = client_as(users["ba"])
    made = sell(ba, item, 2, "90.00")
    assert made.status_code == 201, made.content
    line = made.json()["lines"][0]
    assert (line["unit_price"], line["max_price"], line["discount"]) == ("90.00", "100.00", "10.00")
    assert "min_price" not in str(made.json())
    sa = client_as(users["sa"])
    costed = call(sa, "GET", f"/api/v1/costed-sales/{made.json()['id']}/").json()["lines"][0]
    assert costed["min_price"] == "80.00"


# ---- B13.7: the actual price, inside [min, max], for every role ------------------------------------------


def test_the_default_price_is_the_effective_maximum(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    override(item, locations["a"], "85.00", "95.00", users["sa"])
    made = sell(client_as(users["ba"]), item, 2)
    assert made.status_code == 201
    assert made.json()["total"] == "190.00" and made.json()["lines"][0]["unit_price"] == "95.00"


@pytest.mark.parametrize(
    ("price", "ok"),
    [
        ("80.00", True),
        ("100.00", True),
        ("79.99", False),
        ("100.01", False),
        ("0.00", False),
        ("-5.00", False),
    ],
)
@pytest.mark.parametrize("who", ["ba", "sa"])
def test_the_price_boundaries_hold_for_every_role_super_admin_included(
    who: str, price: str, ok: bool, users: dict[str, Any], locations: dict[str, Any], item: Item, sa_at_a: Any
) -> None:
    client = sa_at_a if who == "sa" else client_as(users["ba"])
    before = StockBalance.objects.get(location=locations["a"], item=item).on_hand
    response = sell(client, item, 1, price)
    if ok:
        assert response.status_code == 201, response.content
        assert StockBalance.objects.get(location=locations["a"], item=item).on_hand == before - 1
    else:
        assert response.status_code == 400, response.content
        assert response.json()["errors"][0]["field"] == "lines[0].unit_price"
        assert not Sale.objects.exists()  # nothing saved
        assert StockBalance.objects.get(location=locations["a"], item=item).on_hand == before


def test_a_branch_override_replaces_the_base_range_at_sale_time(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    override(item, locations["a"], "85.00", "95.00", users["sa"])
    ba = client_as(users["ba"])
    assert sell(ba, item, 1, "96.00").status_code == 400  # inside the base range, outside the override
    assert sell(ba, item, 1, "84.99").status_code == 400
    assert sell(ba, item, 1, "85.00").status_code == 201
    assert sell(ba, item, 1, "95.00").status_code == 201


def test_a_refused_second_line_saves_nothing(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    other = make_item("SKU-R2")
    stock(locations["a"], other, 5)
    body = {
        "payment_method": "cash",
        "customer": CUSTOMER,
        "lines": [
            {"item_id": item.pk, "quantity": 1, "unit_price": "90.00"},
            {"item_id": other.pk, "quantity": 1, "unit_price": "10.00"},
        ],
    }
    response = call(client_as(users["ba"]), "POST", SALES, body)
    assert response.status_code == 400 and response.json()["errors"][0]["field"] == "lines[1].unit_price"
    assert not Sale.objects.exists() and not SaleLine.objects.exists()
    assert not StockMovement.objects.filter(movement_type="sale").exists()


def test_a_price_with_three_decimals_or_text_is_a_400(users: dict[str, Any], item: Item) -> None:
    ba = client_as(users["ba"])
    assert sell(ba, item, 1, "90.001").status_code == 400
    assert sell(ba, item, 1, "abc").status_code == 400


def test_a_range_change_after_a_sale_does_not_touch_the_old_sale(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    ba = client_as(users["ba"])
    first = sell(ba, item, 1, "82.00")
    assert first.status_code == 201
    ItemPrice.objects.filter(item=item).update(min_price="90.00", max_price="110.00")
    assert sell(ba, item, 1, "82.00").status_code == 400  # now below the new minimum
    again = call(ba, "GET", f"{SALES}{first.json()['id']}/").json()["lines"][0]
    assert (again["unit_price"], again["max_price"]) == (
        "82.00",
        "100.00",
    )  # the snapshot keeps the old list price
    assert SaleLine.objects.get(sale_id=first.json()["id"]).min_price_snapshot == Decimal("80.00")


def test_a_sale_replay_with_the_same_key_creates_one_sale(users: dict[str, Any], item: Item) -> None:
    ba, key = client_as(users["ba"]), str(uuid.uuid4())
    one = sell(ba, item, 1, "90.00", key=key)
    two = sell(ba, item, 1, "90.00", key=key)
    assert one.status_code == two.status_code == 201 and one.json()["id"] == two.json()["id"]
    assert Sale.objects.count() == 1


# ---- B13.8: snapshots ------------------------------------------------------------------------------------


def test_each_sale_line_keeps_max_min_actual_and_the_discount(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    override(item, locations["a"], "85.00", "95.00", users["sa"])
    made = sell(client_as(users["ba"]), item, 3, "88.50")
    row = SaleLine.objects.get(sale_id=made.json()["id"])
    assert (row.max_price_snapshot, row.min_price_snapshot, row.unit_price, row.discount) == (
        Decimal("95.00"),
        Decimal("85.00"),
        Decimal("88.50"),
        Decimal("6.50"),
    )
    assert row.line_total == Decimal("265.50")


def test_the_database_refuses_a_snapshot_that_does_not_add_up(users: dict[str, Any], item: Item) -> None:
    from django.db import IntegrityError, transaction

    made = sell(client_as(users["ba"]), item, 1, "90.00")
    with pytest.raises(IntegrityError), transaction.atomic():
        SaleLine.objects.filter(sale_id=made.json()["id"]).update(discount=Decimal("1.00"))


# ---- B13.17: the minimum is nullable ---------------------------------------------------------------------


def test_an_item_without_a_minimum_is_flagged_and_cannot_be_sold(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    open_item = make_item("SKU-NOMIN", low=None, high="100.00")
    stock(locations["a"], open_item, 5)
    for key in ("sa", "wa", "ba"):
        row = call(client_as(users[key]), "GET", f"/api/v1/items/{open_item.pk}/").json()
        assert row["needs_minimum"] is True and row["max_price"] == "100.00"
        assert row.get("min_price") is None
    refused = sell(client_as(users["ba"]), open_item, 1)
    assert refused.status_code == 400 and refused.json()["errors"][0]["field"] == "lines[0].unit_price"
    assert "minimum" in refused.json()["message"].lower()
    assert sell(client_as(users["ba"]), open_item, 1, "90.00").status_code == 400
    assert not Sale.objects.exists()


def test_setting_the_minimum_makes_the_item_sellable_and_clears_the_flag(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    open_item = make_item("SKU-NOMIN", low=None, high="100.00")
    stock(locations["a"], open_item, 5)
    wa = client_as(users["wa"])
    done = call(wa, "PATCH", f"/api/v1/items/{open_item.pk}/", {"min_price": "70.00", "max_price": "100.00"})
    assert done.status_code == 200, done.content
    assert done.json()["needs_minimum"] is False
    assert sell(client_as(users["ba"]), open_item, 1, "70.00").status_code == 201


def test_a_max_only_edit_of_an_item_without_a_minimum_asks_for_the_minimum(users: dict[str, Any]) -> None:
    open_item = make_item("SKU-NOMIN", low=None, high="100.00")
    response = call(
        client_as(users["wa"]), "PATCH", f"/api/v1/items/{open_item.pk}/", {"max_price": "120.00"}
    )
    assert response.status_code == 400 and response.json()["errors"][0]["field"] == "min_price"


def test_a_branch_override_gives_the_branch_a_minimum_even_when_the_base_has_none(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    open_item = make_item("SKU-NOMIN", low=None, high="100.00")
    stock(locations["a"], open_item, 5)
    override(open_item, locations["a"], "60.00", "95.00", users["sa"])
    row = call(client_as(users["ba"]), "GET", f"/api/v1/items/{open_item.pk}/").json()
    assert row["needs_minimum"] is False and row["min_price"] == "60.00"
    assert sell(client_as(users["ba"]), open_item, 1, "60.00").status_code == 201


def test_the_costed_list_shows_the_flag_to_sa_and_wa(users: dict[str, Any]) -> None:
    make_item("SKU-NOMIN", low=None, high="100.00")
    for key in ("sa", "wa"):
        rows = call(client_as(users[key]), "GET", "/api/v1/costed-items/").json()["results"]
        assert any(r["needs_minimum"] for r in rows)

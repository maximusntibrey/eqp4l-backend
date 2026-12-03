"""B12.8 (CR6, CR8): the base price range. 0 < min <= max, GHS 2 dp; the maximum is the list price.

`selling_price` stays only as a read-only alias of the maximum. The minimum is returned to SA and WA only
(B13.6 makes the serializers fully role-aware for the own branch's effective range).
"""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from audit.models import AuditEvent
from inventory.models import Brand, Item, ItemPrice
from tests.api import call, client_as
from tests.test_items_api import ITEMS, body, make_item

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _media(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def brand(db: None) -> Brand:
    return Brand.objects.create(name="HP")


def price(item_id: int) -> tuple[Decimal | None, Decimal]:
    row = ItemPrice.objects.get(item_id=item_id)
    return row.min_price, row.max_price


# ---- boundaries on the API ----------------------------------------------------------------------


@pytest.mark.parametrize("who", ["sa", "wa"])
def test_super_admin_and_warehouse_admin_set_the_base_range(
    who: str, users: dict[str, Any], brand: Brand
) -> None:
    client = client_as(users[who])
    made = make_item(client, brand, min_price="3000.00", max_price="3500.5")
    assert made["min_price"] == "3000.00" and made["max_price"] == "3500.50"
    assert made["selling_price"] == "3500.50"  # the read-only alias of the maximum
    assert price(made["id"]) == (Decimal("3000.00"), Decimal("3500.50"))
    got = call(
        client, "GET", f"/api/v1/costed-items/{made['id']}/"
    ).json()  # the SA/WA variant carries the minimum
    assert (got["min_price"], got["max_price"], got["selling_price"]) == ("3000.00", "3500.50", "3500.50")
    plain = call(
        client, "GET", f"{ITEMS}{made['id']}/"
    ).json()  # the plain item shows SA and WA the base range
    assert (plain["min_price"], plain["max_price"]) == ("3000.00", "3500.50")
    assert plain["needs_minimum"] is False


@pytest.mark.parametrize(
    ("low", "high", "ok"),
    [
        ("0.01", "0.01", True),  # the smallest legal range, min == max
        ("100.00", "100.00", True),
        ("99.99", "100.00", True),
        ("100.01", "100.00", False),  # min just above max
        ("0.00", "100.00", False),  # min must be greater than 0
        ("-1.00", "100.00", False),
        ("10.00", "0.00", False),
        ("10.00", "-5.00", False),
        ("10.001", "20.00", False),  # more than 2 decimals
        ("10.00", "20.005", False),
        ("10.00", "99999999999.00", False),  # more than 12 digits
        ("10.00", "9999999999.99", True),  # the largest value that fits
    ],
)
def test_range_boundaries(low: str, high: str, ok: bool, users: dict[str, Any], brand: Brand) -> None:
    response = call(client_as(users["sa"]), "POST", ITEMS, body(brand, min_price=low, max_price=high))
    assert (response.status_code == 201) is ok, response.content
    if not ok:
        assert (
            response.json()["code"] == "validation_error"
            and Item.objects.count() == 0
            and not ItemPrice.objects.exists()
        )


def test_min_above_max_names_the_field(users: dict[str, Any], brand: Brand) -> None:
    response = call(client_as(users["sa"]), "POST", ITEMS, body(brand, min_price="50.00", max_price="40.00"))
    assert response.status_code == 400 and response.json()["errors"][0]["field"] == "min_price"


def test_both_ends_or_neither_on_create_and_nothing_is_saved_on_refusal(
    users: dict[str, Any], brand: Brand
) -> None:
    sa = client_as(users["sa"])
    for over in ({"min_price": "5.00"}, {"max_price": "5.00"}):
        response = call(sa, "POST", ITEMS, body(brand, **over))
        assert response.status_code == 400, over
        assert response.json()["errors"][0]["field"] in ("min_price", "max_price")
    assert Item.objects.count() == 0
    plain = make_item(sa, brand)  # no price at all is still allowed (activation needs none)
    assert plain["min_price"] is None and plain["max_price"] is None and plain["selling_price"] is None


def test_patch_checks_the_new_end_against_the_stored_other_end(users: dict[str, Any], brand: Brand) -> None:
    wa = client_as(users["wa"])
    item = make_item(wa, brand, min_price="100.00", max_price="200.00")
    url = f"{ITEMS}{item['id']}/"
    assert call(wa, "PATCH", url, {"max_price": "150.00"}).status_code == 200
    assert price(item["id"]) == (Decimal("100.00"), Decimal("150.00"))
    assert call(wa, "PATCH", url, {"max_price": "99.99"}).status_code == 400  # below the stored min
    assert call(wa, "PATCH", url, {"min_price": "150.01"}).status_code == 400  # above the stored max
    assert call(wa, "PATCH", url, {"min_price": "150.00"}).status_code == 200  # equal is fine
    assert call(wa, "PATCH", url, {"min_price": "10.00", "max_price": "20.00"}).status_code == 200
    assert price(item["id"]) == (Decimal("10.00"), Decimal("20.00"))
    assert (
        call(wa, "PATCH", url, {"dynamic_attributes": {}}).status_code == 200
    )  # no price field: range untouched
    assert price(item["id"]) == (Decimal("10.00"), Decimal("20.00"))


def test_patching_one_end_of_an_item_without_a_range_needs_both(users: dict[str, Any], brand: Brand) -> None:
    sa = client_as(users["sa"])
    item = make_item(sa, brand)
    response = call(sa, "PATCH", f"{ITEMS}{item['id']}/", {"max_price": "10.00"})
    assert response.status_code == 400 and not ItemPrice.objects.exists()
    ok = call(sa, "PATCH", f"{ITEMS}{item['id']}/", {"min_price": "5.00", "max_price": "10.00"})
    assert ok.status_code == 200 and price(item["id"]) == (Decimal("5.00"), Decimal("10.00"))


def test_selling_price_is_read_only_on_write(users: dict[str, Any], brand: Brand) -> None:
    sa = client_as(users["sa"])
    refused = call(sa, "POST", ITEMS, body(brand, selling_price="10.00"))
    assert refused.status_code == 400 and refused.json()["errors"][0]["field"] == "selling_price"
    item = make_item(sa, brand, min_price="1.00", max_price="2.00")
    again = call(sa, "PATCH", f"{ITEMS}{item['id']}/", {"selling_price": "10.00"})
    assert again.status_code == 400 and price(item["id"]) == (Decimal("1.00"), Decimal("2.00"))


# ---- who may set, who sees the minimum ---------------------------------------------------------------


@pytest.mark.parametrize("who", ["ba", "fs", "cw"])
def test_no_other_role_can_write_a_range(who: str, users: dict[str, Any], brand: Brand) -> None:
    sa = client_as(users["sa"])
    item = make_item(sa, brand, min_price="1.00", max_price="2.00")
    client = client_as(users[who])
    assert call(client, "POST", ITEMS, body(brand, min_price="1.00", max_price="2.00")).status_code == 403
    assert call(client, "PATCH", f"{ITEMS}{item['id']}/", {"max_price": "9.00"}).status_code == 403
    assert price(item["id"]) == (Decimal("1.00"), Decimal("2.00"))


def test_a_stored_manage_prices_grant_no_longer_lets_branch_roles_write(
    users: dict[str, Any], brand: Brand
) -> None:
    from roles.models import UserPermission

    item = make_item(client_as(users["sa"]), brand, min_price="1.00", max_price="2.00")
    for key in ("ba", "fs"):
        UserPermission.objects.create(user=users[key], permission="manage_prices", granted_by=users["sa"])
        denied = call(client_as(users[key]), "PATCH", f"{ITEMS}{item['id']}/", {"max_price": "9.00"})
        assert denied.status_code == 403


@pytest.mark.parametrize("who", ["cw"])
def test_the_minimum_never_reaches_other_roles(who: str, users: dict[str, Any], brand: Brand) -> None:
    item = make_item(client_as(users["sa"]), brand, min_price="3000.00", max_price="3500.00")
    client = client_as(users[who])
    detail = call(client, "GET", f"{ITEMS}{item['id']}/").json()
    listing = call(client, "GET", ITEMS).json()["results"]
    for payload in (detail, *listing):
        assert "min_price" not in payload and payload["max_price"] == "3500.00"
        assert payload["selling_price"] == "3500.00"
    assert "3000.00" not in str(detail) + str(listing)
    find = call(client, "GET", "/api/v1/find/", {"q": "HP"})
    assert "3000.00" not in find.content.decode()


def test_the_price_change_is_audited_with_both_ends(users: dict[str, Any], brand: Brand) -> None:
    wa = client_as(users["wa"])
    item = make_item(wa, brand, min_price="100.00", max_price="200.00")
    call(wa, "PATCH", f"{ITEMS}{item['id']}/", {"max_price": "250.00"})
    event = AuditEvent.objects.filter(action="item_updated", target_ref=item["sku"]).latest("id")
    before, after = event.before_values or {}, event.after_values or {}
    assert (before["min_price"], before["max_price"]) == ("100.00", "200.00")
    assert (after["min_price"], after["max_price"]) == ("100.00", "250.00")
    assert "selling_price" not in after


# ---- database constraints -------------------------------------------------------------------------


@pytest.mark.parametrize(("low", "high"), [("0.00", "5.00"), ("-1.00", "5.00"), ("6.00", "5.00")])
def test_the_database_refuses_an_illegal_range(low: str, high: str, brand: Brand) -> None:
    from tests import factories

    item = Item.objects.create(sku="SKU-DB", name="DB", category=factories.category("Laptop"), brand=brand)
    with pytest.raises(IntegrityError), transaction.atomic():
        ItemPrice.objects.create(item=item, min_price=Decimal(low), max_price=Decimal(high))
    assert not ItemPrice.objects.exists()
    ItemPrice.objects.create(item=item, min_price=Decimal("5.00"), max_price=Decimal("5.00"))  # min == max


def test_selling_price_is_a_property_alias_of_the_maximum(brand: Brand) -> None:
    from tests import factories

    item = Item.objects.create(sku="SKU-AL", name="AL", category=factories.category("Laptop"), brand=brand)
    row = ItemPrice.objects.create(item=item, min_price=Decimal("1.00"), max_price=Decimal("9.00"))
    assert row.selling_price == Decimal("9.00")
    with pytest.raises(AttributeError):
        row.selling_price = Decimal("1.00")  # type: ignore[misc]  # read-only


# ---- the data migration: existing price -> min = max, reversible ------------------------------------

BEFORE = [("inventory", "0012_cr1_items_attributes_gin")]


AT_0016 = [("inventory", "0016_cr6_branch_prices")]  # the range steps (0013 to 0016); 0017 empties minimums


def _migrate(targets: list[tuple[str, str]]) -> Any:
    MigrationExecutor(connection).migrate(targets)
    loader = MigrationExecutor(connection).loader
    others = [n for n in loader.graph.leaf_nodes() if n[0] not in {t[0] for t in targets}]
    return loader.project_state(targets + others).apps


@pytest.fixture
def old_apps() -> Iterator[Any]:
    yield _migrate(BEFORE)
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


def _seed_old(apps: Any, prices: list[str]) -> None:
    Category = apps.get_model("inventory", "Category")
    Brand_ = apps.get_model("inventory", "Brand")
    Item_ = apps.get_model("inventory", "Item")
    Price = apps.get_model("inventory", "ItemPrice")
    cat = Category.objects.create(internal_key="mig", name="Mig")
    brand_ = Brand_.objects.create(name="MigBrand")
    for i, value in enumerate(prices):
        item = Item_.objects.create(sku=f"SKU-P{i}", name=f"P{i}", category=cat, brand=brand_)
        Price.objects.create(item=item, selling_price=Decimal(value))
    Item_.objects.create(sku="SKU-NOPRICE", name="None", category=cat, brand=brand_)


@pytest.mark.django_db(transaction=True)
def test_migration_turns_each_price_into_min_equals_max_and_reverses(old_apps: Any) -> None:
    _seed_old(old_apps, ["3500.00", "0.01", "9999999999.99"])
    new = _migrate(AT_0016)
    Price = new.get_model("inventory", "ItemPrice")
    rows = {r.item.sku: (r.min_price, r.max_price) for r in Price.objects.select_related("item")}
    assert rows == {
        "SKU-P0": (Decimal("3500.00"), Decimal("3500.00")),
        "SKU-P1": (Decimal("0.01"), Decimal("0.01")),
        "SKU-P2": (Decimal("9999999999.99"), Decimal("9999999999.99")),
    }
    assert Price.objects.count() == 3  # the item without a price stays without one
    Price.objects.filter(item__sku="SKU-P0").update(max_price=Decimal("4000.00"))  # a range chosen later
    back = _migrate(BEFORE)  # reverse: the list price (maximum) goes back to selling_price
    OldPrice = back.get_model("inventory", "ItemPrice")
    restored = {r.item.sku: r.selling_price for r in OldPrice.objects.select_related("item")}
    assert restored == {
        "SKU-P0": Decimal("4000.00"),
        "SKU-P1": Decimal("0.01"),
        "SKU-P2": Decimal("9999999999.99"),
    }
    again = _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())  # and forward once more
    assert again.get_model("inventory", "ItemPrice").objects.count() == 3


@pytest.mark.django_db(transaction=True)
def test_the_nullable_minimum_migration_empties_migrated_minimums_and_reverses(old_apps: Any) -> None:
    """B13.17 (owner OQ-54): an existing price keeps only its maximum; the reverse copies it back."""
    _seed_old(old_apps, ["3500.00", "10.00"])
    _migrate(AT_0016)
    new = _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
    Price = new.get_model("inventory", "ItemPrice")
    rows = {r.item.sku: (r.min_price, r.max_price) for r in Price.objects.select_related("item")}
    assert rows == {"SKU-P0": (None, Decimal("3500.00")), "SKU-P1": (None, Decimal("10.00"))}
    back = _migrate(AT_0016)  # reverse: every empty minimum becomes the maximum again, NOT NULL is restored
    restored = {
        r.item.sku: (r.min_price, r.max_price)
        for r in back.get_model("inventory", "ItemPrice").objects.select_related("item")
    }
    assert restored == {
        "SKU-P0": (Decimal("3500.00"), Decimal("3500.00")),
        "SKU-P1": (Decimal("10.00"), Decimal("10.00")),
    }


@pytest.mark.django_db(transaction=True)
def test_migration_refuses_a_zero_price_and_changes_nothing(old_apps: Any) -> None:
    """A price of 0 cannot be a range (0 < min): the migration stops with the items named, data untouched."""
    _seed_old(old_apps, ["10.00", "0.00"])
    with pytest.raises(Exception, match="SKU-P1") as exc:
        _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
    assert "0 < min" in str(exc.value) or "zero" in str(exc.value).lower()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='inventory_itemprice'"
        )
        columns = {r[0] for r in cursor.fetchall()}
    assert "selling_price" in columns and "min_price" not in columns  # atomic: rolled back
    assert ("inventory", "0013_cr6_price_range_add") not in MigrationExecutor(
        connection
    ).loader.applied_migrations
    old_apps.get_model("inventory", "ItemPrice").objects.filter(selling_price=0).update(
        selling_price=Decimal("1.00")
    )  # so the fixture can migrate forward again

"""B14.3: brand becomes an ordinary attribute (inventory 0018 copies the values, 0019 drops the column).

DATA MIGRATION, owner approval B11.5: these tests run it on the throwaway test database only. They migrate a
real PostgreSQL database back to inventory 0017 (the shape before the change), load items with brands plus
stock, ledger and audit rows, migrate forward and assert: the brand names are in `dynamic_attributes`, the
placeholder "Unbranded" is not, existing values are never overwritten, a select attribute gets the option,
nothing else moves, and the reverse path restores the brand rows.
"""

import uuid
from collections.abc import Iterator

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("inventory", "0017_cr8_min_price_nullable")]


def _migrate(targets: list[tuple[str, str]]) -> object:
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    loader = MigrationExecutor(connection).loader
    others = [n for n in loader.graph.leaf_nodes() if n[0] not in {t[0] for t in targets}]
    return loader.project_state(targets + others).apps


def _latest() -> object:
    return _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


def _before_cr18() -> object:
    """The state these tests judge: the brand migrations done, CR18 (0023 and 0024) not yet applied."""
    return _migrate([("inventory", "0022_b15_7_price_requests")])


@pytest.fixture
def old_apps() -> Iterator[object]:
    yield _migrate(BEFORE)
    _latest()


def _counts() -> dict[str, int]:
    tables = ["stock_ledger_stockmovement", "audit_auditevent", "inventory_stockbalance"]
    with connection.cursor() as cursor:
        out = {}
        for table in tables:
            cursor.execute(f"SELECT count(*) FROM {table}")  # noqa: S608 (fixed table names)
            out[table] = cursor.fetchone()[0]
        return out


def _world(apps: object) -> dict[str, object]:
    Category = apps.get_model("inventory", "Category")  # type: ignore[attr-defined]
    Attribute = apps.get_model("inventory", "Attribute")  # type: ignore[attr-defined]
    Brand = apps.get_model("inventory", "Brand")  # type: ignore[attr-defined]
    Item = apps.get_model("inventory", "Item")  # type: ignore[attr-defined]
    Balance = apps.get_model("inventory", "StockBalance")  # type: ignore[attr-defined]
    Location = apps.get_model("branches", "Location")  # type: ignore[attr-defined]
    Movement = apps.get_model("stock_ledger", "StockMovement")  # type: ignore[attr-defined]
    Audit = apps.get_model("audit", "AuditEvent")  # type: ignore[attr-defined]
    laptop = Category.objects.create(internal_key="laptop", name="Laptop")
    phone = Category.objects.create(internal_key="phone", name="Phone")
    empty = Category.objects.create(internal_key="empty", name="Only unbranded")
    # a select attribute named `brand` already exists in Phone, a number attribute in Laptop
    Attribute.objects.create(
        category=phone, internal_key="brand", name="Make", data_type="select", options=["Samsung"]
    )
    Attribute.objects.create(category=laptop, internal_key="brand", name="Brand no.", data_type="number")
    hp, dell = Brand.objects.create(name="HP"), Brand.objects.create(name="Dell")
    none = Brand.objects.create(name="Unbranded")
    keep = Item.objects.create(sku="B-KEEP", name="a", category=laptop, brand=hp, dynamic_attributes={"x": 1})
    Item.objects.create(sku="B-DELL", name="b", category=laptop, brand=dell)
    Item.objects.create(sku="B-NONE", name="c", category=empty, brand=none)
    Item.objects.create(sku="B-PH", name="d", category=phone, brand=hp)
    Item.objects.create(sku="B-SS", name="e", category=phone, brand=Brand.objects.create(name="Samsung"))
    location = Location.objects.create(kind="warehouse", code="WH-B", name="Brand WH")
    Balance.objects.create(location=location, item=keep, on_hand=4, reserved=1)
    Movement.objects.create(
        location=location, item=keep, bucket="on_hand", quantity_delta=4, balance_after=4,
        movement_type="opening_balance", source_type="csv_import", source_id=1, source_line_id=1,
        operation_id=uuid.uuid4(),
    )  # fmt: skip
    Audit.objects.create(action="stock.opening_balance", target_type="item", target_ref="B-KEEP")
    return {"laptop": laptop}


@pytest.mark.django_db(transaction=True)
def test_brand_names_become_a_brand_attribute_and_nothing_else_moves(old_apps: object) -> None:
    _world(old_apps)
    before = _counts()
    new_apps = _before_cr18()
    Item = new_apps.get_model("inventory", "Item")  # type: ignore[attr-defined]
    Attribute = new_apps.get_model("inventory", "Attribute")  # type: ignore[attr-defined]
    values = {i.sku: i.dynamic_attributes for i in Item.objects.all()}
    # the number attribute `brand` of Laptop cannot hold a name: the fallback key `brand_name` is used
    assert values["B-KEEP"] == {"x": 1, "brand_name": "HP"}
    assert values["B-DELL"] == {"brand_name": "Dell"}
    assert values["B-NONE"] == {}  # the placeholder is not a brand
    assert values["B-PH"] == {"brand": "HP"} and values["B-SS"] == {"brand": "Samsung"}
    made = Attribute.objects.get(category__internal_key="laptop", internal_key="brand_name")
    assert (made.name, made.data_type, made.required, made.is_searchable, made.show_in_list) == (
        "Brand",
        "text",
        False,
        True,
        True,
    )
    assert not Attribute.objects.filter(category__internal_key="empty").exists()  # no item with a brand there
    select = Attribute.objects.get(category__internal_key="phone", internal_key="brand")
    assert select.data_type == "select" and select.options == ["Samsung", "HP"]  # the option was added
    assert _counts() == before  # stock, ledger and audit rows untouched
    with connection.cursor() as cursor:
        cursor.execute("SELECT column_name FROM information_schema.columns WHERE table_name='inventory_item'")
        assert "brand_id" not in {r[0] for r in cursor.fetchall()}
        cursor.execute("SELECT to_regclass('inventory_brand')")
        assert cursor.fetchone()[0] is None


@pytest.mark.django_db(transaction=True)
def test_an_existing_brand_value_is_never_overwritten(old_apps: object) -> None:
    apps = old_apps
    Category = apps.get_model("inventory", "Category")  # type: ignore[attr-defined]
    Brand = apps.get_model("inventory", "Brand")  # type: ignore[attr-defined]
    Item = apps.get_model("inventory", "Item")  # type: ignore[attr-defined]
    cat = Category.objects.create(internal_key="c", name="C")
    Item.objects.create(sku="B-X", name="x", category=cat, brand=Brand.objects.create(name="HP"))
    new_apps = _migrate([("inventory", "0018_cr1_brand_to_attribute")])
    NewItem = new_apps.get_model("inventory", "Item")  # type: ignore[attr-defined]
    NewItem.objects.filter(sku="B-X").update(dynamic_attributes={"brand": "Manual"})
    _migrate(BEFORE)  # back and forward again: the typed value stays
    final = _before_cr18()
    assert final.get_model("inventory", "Item").objects.get(sku="B-X").dynamic_attributes["brand"] == "Manual"  # type: ignore[attr-defined]


@pytest.mark.django_db(transaction=True)
def test_the_migration_reverses_and_gives_every_item_a_brand_again(old_apps: object) -> None:
    _world(old_apps)
    _before_cr18()
    old = _migrate(BEFORE)
    Item = old.get_model("inventory", "Item")  # type: ignore[attr-defined]
    brands = {i.sku: i.brand.name for i in Item.objects.select_related("brand")}
    assert brands == {
        "B-KEEP": "HP",
        "B-DELL": "Dell",
        "B-NONE": "Unbranded",
        "B-PH": "HP",
        "B-SS": "Samsung",
    }
    assert Item.objects.get(sku="B-KEEP").dynamic_attributes["brand_name"] == "HP"  # values stay in place


@pytest.mark.django_db(transaction=True)
def test_reversing_prefers_brand_over_brand_name_when_a_category_has_both(old_apps: object) -> None:
    """Deterministic reverse: `brand` wins over the fallback key `brand_name`, whatever the row order."""
    latest = _before_cr18()
    Category = latest.get_model("inventory", "Category")  # type: ignore[attr-defined]
    Attribute = latest.get_model("inventory", "Attribute")  # type: ignore[attr-defined]
    Item = latest.get_model("inventory", "Item")  # type: ignore[attr-defined]
    cat = Category.objects.create(internal_key="both", name="Both")
    Attribute.objects.create(category=cat, internal_key="brand", name="Brand", data_type="text")
    Attribute.objects.create(category=cat, internal_key="brand_name", name="Brand 2", data_type="text")
    Item.objects.create(
        sku="B-BOTH", name="x", category=cat, dynamic_attributes={"brand": "Right", "brand_name": "Wrong"}
    )
    old = _migrate(BEFORE)
    row = old.get_model("inventory", "Item").objects.select_related("brand").get(sku="B-BOTH")  # type: ignore[attr-defined]
    assert row.brand.name == "Right"

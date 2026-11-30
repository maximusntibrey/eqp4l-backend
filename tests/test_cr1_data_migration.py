"""B11.1 migration safety: legacy item fields are copied into dynamic attributes before they are dropped.

Migrates a real PostgreSQL database back to inventory 0002 (the Sprint 2 shape), loads items holding every
legacy value plus stock, ledger and audit rows, migrates forward, and asserts the values survived and
nothing else moved.
"""

import uuid
from collections.abc import Iterator

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

OLD = [("inventory", "0002_import_batches_immutable")]


def _migrate(targets: list[tuple[str, str]]) -> object:
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    loader = MigrationExecutor(connection).loader
    others = [n for n in loader.graph.leaf_nodes() if n[0] not in {t[0] for t in targets}]
    return loader.project_state(targets + others).apps


@pytest.fixture
def old_apps() -> Iterator[object]:
    yield _migrate(OLD)
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    _migrate(latest)


def _counts() -> dict[str, int]:
    tables = ["stock_ledger_stockmovement", "audit_auditevent", "inventory_stockbalance"]
    with connection.cursor() as cursor:
        out = {}
        for table in tables:
            cursor.execute(f"SELECT count(*) FROM {table}")  # noqa: S608 (fixed table names)
            out[table] = cursor.fetchone()[0]
        return out


@pytest.mark.django_db(transaction=True)
def test_legacy_fields_copied_to_dynamic_attributes_and_stock_untouched(old_apps: object) -> None:
    apps = old_apps
    Category = apps.get_model("inventory", "Category")  # type: ignore[attr-defined]
    Subtype = apps.get_model("inventory", "Subtype")  # type: ignore[attr-defined]
    Brand = apps.get_model("inventory", "Brand")  # type: ignore[attr-defined]
    Item = apps.get_model("inventory", "Item")  # type: ignore[attr-defined]
    Balance = apps.get_model("inventory", "StockBalance")  # type: ignore[attr-defined]
    Location = apps.get_model("branches", "Location")  # type: ignore[attr-defined]
    Movement = apps.get_model("stock_ledger", "StockMovement")  # type: ignore[attr-defined]
    Audit = apps.get_model("audit", "AuditEvent")  # type: ignore[attr-defined]

    laptop, _ = Category.objects.get_or_create(name="Laptop")
    part, _ = Category.objects.get_or_create(name="Laptop Part")
    gaming = Subtype.objects.create(category=laptop, name="Gaming")
    battery = Subtype.objects.create(category=part, name="Battery")
    brand = Brand.objects.create(name="HP")
    full = Item.objects.create(
        sku="SKU-M1", name="Full", category=laptop, brand=brand, subtype=gaming,
        model_name="Omen 16", mpn="OM16-X", condition="refurbished", grade="B",
    )  # fmt: skip
    Item.objects.create(sku="SKU-M2", name="Bare", category=part, brand=brand, model_name="", mpn="")
    Item.objects.create(sku="SKU-M3", name="Imported", category=laptop, brand=brand, subtype=None)
    Item.objects.create(
        sku="SKU-M4", name="Battery", category=part, brand=brand, subtype=battery, condition="used"
    )
    location = Location.objects.create(kind="warehouse", code="WH-M", name="Migration WH")
    Balance.objects.create(location=location, item=full, on_hand=7, reserved=2)
    Movement.objects.create(
        location=location, item=full, bucket="on_hand", quantity_delta=7, balance_after=7,
        movement_type="opening_balance", source_type="csv_import", source_id=1, source_line_id=1,
        operation_id=uuid.uuid4(),
    )  # fmt: skip
    Audit.objects.create(action="stock.opening_balance", target_type="item", target_ref="SKU-M1")
    before = _counts()
    assert before == {"stock_ledger_stockmovement": 1, "audit_auditevent": 1, "inventory_stockbalance": 1}

    # forward to the newest state
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    new_apps = _migrate(latest)
    NewItem = new_apps.get_model("inventory", "Item")  # type: ignore[attr-defined]
    NewAttribute = new_apps.get_model("inventory", "Attribute")  # type: ignore[attr-defined]
    NewCategory = new_apps.get_model("inventory", "Category")  # type: ignore[attr-defined]

    assert NewItem.objects.get(sku="SKU-M1").dynamic_attributes == {
        "subtype": "Gaming",
        "model_name": "Omen 16",
        "mpn": "OM16-X",
        "condition": "refurbished",
        "grade": "B",
    }
    # empty strings, null sub-type and null grade are not stored; condition default is kept
    assert NewItem.objects.get(sku="SKU-M2").dynamic_attributes == {"condition": "new"}
    assert NewItem.objects.get(sku="SKU-M3").dynamic_attributes == {"condition": "new"}
    assert NewItem.objects.get(sku="SKU-M4").dynamic_attributes == {"subtype": "Battery", "condition": "used"}

    # definitions exist for every category, with the category's own sub-type names as options
    for name, expected_subtypes in (("Laptop", ["Gaming"]), ("Laptop Part", ["Battery"])):
        category = NewCategory.objects.get(name=name)
        definitions = {a.internal_key: a for a in NewAttribute.objects.filter(category=category)}
        assert set(definitions) == {"subtype", "model_name", "mpn", "condition", "grade"}
        assert definitions["subtype"].data_type == "select"
        assert definitions["subtype"].options == expected_subtypes
        assert definitions["condition"].options == ["new", "refurbished", "used"]
        assert definitions["grade"].options == ["A", "B", "C"]
        assert not any(a.required for a in definitions.values())
    assert NewCategory.objects.get(name="Laptop").internal_key == "laptop"
    assert NewCategory.objects.get(name="Laptop Part").internal_key == "laptop-part"

    # no stock, ledger or audit row was added, removed or changed
    assert _counts() == before
    balance = new_apps.get_model("inventory", "StockBalance").objects.get()  # type: ignore[attr-defined]
    assert (balance.on_hand, balance.reserved, balance.quarantined) == (7, 2, 0)
    legacy_cols = {"subtype_id", "model_name", "mpn", "condition", "grade"}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'inventory_item'"
        )
        assert not legacy_cols & {row[0] for row in cursor.fetchall()}


@pytest.mark.django_db(transaction=True)
def test_migration_is_reversible_without_losing_values(old_apps: object) -> None:
    apps = old_apps
    Category = apps.get_model("inventory", "Category")  # type: ignore[attr-defined]
    Subtype = apps.get_model("inventory", "Subtype")  # type: ignore[attr-defined]
    Brand = apps.get_model("inventory", "Brand")  # type: ignore[attr-defined]
    Item = apps.get_model("inventory", "Item")  # type: ignore[attr-defined]
    laptop, _ = Category.objects.get_or_create(name="Laptop")
    gaming = Subtype.objects.create(category=laptop, name="Gaming")
    brand = Brand.objects.create(name="Dell")
    Item.objects.create(
        sku="SKU-R1", name="R", category=laptop, brand=brand, subtype=gaming,
        model_name="G15", mpn="G15-1", condition="used", grade="C",
    )  # fmt: skip

    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    _migrate(latest)
    back = _migrate(OLD)
    row = back.get_model("inventory", "Item").objects.get(sku="SKU-R1")  # type: ignore[attr-defined]
    assert (row.model_name, row.mpn, row.condition, row.grade) == ("G15", "G15-1", "used", "C")
    assert row.subtype is not None and row.subtype.name == "Gaming"

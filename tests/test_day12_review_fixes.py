"""Sprint 3 Day 12 review fixes: 0010 pre-check, locked price read, audit scope pin, audit queries."""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test.utils import CaptureQueriesContext

from audit.models import AuditEvent
from audit.services import record_event
from inventory import pricing
from inventory.models import Brand, Item, ItemPrice
from tests import factories
from tests.api import call, client_as
from tests.test_items_api import ITEMS, make_item


@pytest.fixture(autouse=True)
def _media(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = tmp_path


# ---- FIX-1: 0010 refuses case-clashing category names, naming them ---------------------------------------


def _migrate(targets: list[tuple[str, str]]) -> object:
    MigrationExecutor(connection).migrate(targets)
    loader = MigrationExecutor(connection).loader
    others = [n for n in loader.graph.leaf_nodes() if n[0] not in {t[0] for t in targets}]
    return loader.project_state(targets + others).apps


@pytest.fixture
def before_0010() -> Iterator[object]:
    yield _migrate([("inventory", "0009_cr1_drop_key_specs")])
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


@pytest.mark.django_db(transaction=True)
def test_0010_stops_naming_categories_that_differ_only_in_letter_case(before_0010: Any) -> None:
    Category = before_0010.get_model("inventory", "Category")
    Category.objects.create(name="Laptop", internal_key="laptop-a", display_order=1)
    Category.objects.create(name="laptop", internal_key="laptop-b", display_order=2)
    Category.objects.create(name="Phone", internal_key="phone", display_order=3)
    with pytest.raises(RuntimeError) as raised:
        MigrationExecutor(connection).migrate([("inventory", "0010_category_name_unique_ci")])
    message = str(raised.value)
    assert "Laptop" in message and "laptop" in message and "Phone" not in message
    Category.objects.filter(name="laptop").delete()  # the owner fixes the data, then it migrates
    MigrationExecutor(connection).loader.build_graph()
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


# ---- FIX-3: the base price is read under the row lock ----------------------------------------------------


@pytest.fixture
def brand(db: None) -> Brand:
    return Brand.objects.create(name="HP")


@pytest.mark.django_db
def test_resolve_base_range_reads_the_stored_price_with_select_for_update(brand: Brand) -> None:
    item = Item.objects.create(sku="SKU-LK", name="Lock", category=_category(), brand=brand)
    ItemPrice.objects.create(item=item, min_price="100.00", max_price="200.00")
    with transaction.atomic(), CaptureQueriesContext(connection) as queries:
        pricing.resolve_base_range({"max_price": Decimal("150.00")}, item)
    locked = [q for q in queries.captured_queries if "inventory_itemprice" in q["sql"]]
    assert locked and all("FOR UPDATE" in q["sql"] for q in locked)


def _category() -> Any:
    return factories.category("Laptop")


@pytest.mark.django_db
def test_patch_with_only_max_below_the_stored_min_is_refused(users: dict[str, Any], brand: Brand) -> None:
    wa = client_as(users["wa"])
    item = make_item(wa, brand, min_price="100.00", max_price="200.00")
    response = call(wa, "PATCH", f"{ITEMS}{item['id']}/", {"max_price": "99.99"})
    assert response.status_code == 400
    assert response.json()["errors"][0]["field"] == "min_price"
    row = ItemPrice.objects.get(item_id=item["id"])
    assert (str(row.min_price), str(row.max_price)) == ("100.00", "200.00")


# ---- FIX-4: OQ-53 pin, a Super Admin price override at a branch is not in the Branch Admin's log ----------


@pytest.mark.django_db
def test_super_admin_price_override_at_a_branch_is_visible_to_that_branch_admin_only(
    make_user: Any, users: dict[str, Any], locations: dict[str, Any], brand: Brand
) -> None:
    """OQ-53 (owner, 2026-12-01): an SA price change at a branch IS visible to that branch's BA."""
    item = Item.objects.create(sku="SKU-OQ53", name="Pin", category=_category(), brand=brand, status="active")
    ItemPrice.objects.create(item=item, min_price="80.00", max_price="100.00")
    pricing.set_branch_overrides(None, users["sa"], item.pk, [locations["a"].pk], None, None, "Local market")
    event = AuditEvent.objects.get(action="price_override_set")
    assert event.location_id == locations["a"].pk
    ba = call(client_as(users["ba"]), "GET", "/api/v1/activity-log/")
    assert "price_override_set" in {r["action"] for r in ba.json()["results"]}
    other = call(client_as(make_user("branch_admin", "b")), "GET", "/api/v1/activity-log/")
    assert "price_override_set" not in {r["action"] for r in other.json()["results"]}  # another branch
    sa = call(client_as(users["sa"]), "GET", "/api/v1/activity-log/")
    assert "price_override_set" in {r["action"] for r in sa.json()["results"]}


# ---- FIX-5: a caller that knows the role pays no extra query ---------------------------------------------


@pytest.mark.django_db
def test_record_event_with_actor_role_skips_the_role_lookup(
    users: dict[str, Any], locations: dict[str, Any], django_assert_num_queries: Any
) -> None:
    ba = users["ba"]
    with django_assert_num_queries(1):  # the insert only
        event = record_event("probe_hot", actor=ba, actor_role="branch_admin", location=locations["a"])
    assert event.actor_role == "branch_admin"
    with django_assert_num_queries(2):  # lookup of the role plus the insert
        record_event("probe_cold", actor=ba, location=locations["a"])

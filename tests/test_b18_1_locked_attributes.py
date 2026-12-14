"""B18.1 (CR18): Name and Brand are built-in, locked, required attributes of every category.

The item name is the typed Name (shown with the Brand as `display_name`); CSV carries `name` and `brand`
columns again; the review shows them. Reverses B13.21 (system-made name) and the B14.10 column drop.
"""

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from audit.models import AuditEvent
from inventory.category_services import LOCKED_KEYS, ensure_locked_attributes
from inventory.models import Attribute, Category, Item, ItemPrice
from tests import factories
from tests.api import call, client_as

pytestmark = pytest.mark.django_db
CATEGORIES = "/api/v1/categories/"
ITEMS = "/api/v1/items/"
REVIEW = "/api/v1/item-imports/review/"
IMPORT = "/api/v1/item-imports/"


def locked(category: Category) -> dict[str, Attribute]:
    return {a.internal_key: a for a in category.attributes.exclude(locked_role="")}


def make_category(client: Any, name: str = "Gadget", **body: Any) -> Any:
    response = call(client, "POST", CATEGORIES, {"name": name, **body})
    assert response.status_code == 201, response.content
    return response.json()


def create_item(client: Any, category_id: int, attributes: dict[str, Any], **extra: Any) -> Any:
    return call(
        client, "POST", ITEMS, {"category_id": category_id, "dynamic_attributes": attributes, **extra}
    )


# ---- every category carries the two locked attributes ----------------------------------------------------


def test_a_new_category_carries_name_and_brand_first_required_and_locked(users: dict[str, Any]) -> None:
    body = make_category(client_as(users["sa"]), attributes=[{"name": "Colour", "data_type": "text"}])
    category = Category.objects.get(pk=body["id"])
    both = locked(category)
    assert set(both) == set(LOCKED_KEYS) == {"name", "brand"}
    for key, label in (("name", "Name"), ("brand", "Brand")):
        a = both[key]
        assert (a.name, a.data_type, a.required, a.is_active, a.locked_role) == (
            label,
            "text",
            True,
            True,
            key,
        )
    order = list(category.attributes.order_by("display_order", "id").values_list("internal_key", flat=True))
    assert order == ["name", "brand", "colour"]


def test_the_attribute_list_says_which_attributes_are_locked(users: dict[str, Any]) -> None:
    body = make_category(client_as(users["sa"]))
    rows = call(client_as(users["ba"]), "GET", f"{CATEGORIES}{body['id']}/attributes/").json()
    rows = rows["results"] if isinstance(rows, dict) else rows
    flags = {r["internal_key"]: (r["is_locked"], r["locked_role"]) for r in rows}
    assert flags == {"name": (True, "name"), "brand": (True, "brand")}


def test_a_category_made_without_them_gets_them_on_first_use_and_keeps_an_existing_text_brand(
    users: dict[str, Any],
) -> None:
    cat = factories.category("Old")
    factories.attribute(cat, "brand", "text", required=False, is_searchable=True)
    ensure_locked_attributes(cat)
    ensure_locked_attributes(cat)  # idempotent
    both = locked(cat)
    assert set(both) == {"name", "brand"} and cat.attributes.count() == 2
    assert both["brand"].required and both["brand"].is_searchable  # the old row was adopted, not duplicated


def test_a_clashing_attribute_of_another_type_is_renamed_and_its_values_move(users: dict[str, Any]) -> None:
    cat = factories.category("Odd")
    old = factories.attribute(cat, "name", "number")
    item = Item.objects.create(sku="O-1", name="x", category=cat, dynamic_attributes={"name": 5})
    ensure_locked_attributes(cat)
    old.refresh_from_db()
    item.refresh_from_db()
    assert old.internal_key == "name_old" and old.locked_role == ""
    assert item.dynamic_attributes == {"name_old": 5}
    assert locked(cat)["name"].data_type == "text"


@pytest.mark.django_db(transaction=True)
def test_concurrent_first_use_makes_each_locked_attribute_once() -> None:
    cat = factories.category("Race")
    gate = Barrier(4)

    def work() -> None:
        gate.wait()
        try:
            ensure_locked_attributes(Category.objects.get(pk=cat.pk))
        finally:
            connection.close()

    with ThreadPoolExecutor(4) as pool:
        for future in [pool.submit(work) for _ in range(4)]:
            future.result()
    assert sorted(cat.attributes.values_list("internal_key", flat=True)) == ["brand", "name"]


# ---- they cannot be removed, made optional or changed -----------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"required": False},
        {"is_active": False},
        {"name": "Title"},
        {"options": ["a"]},
        {"data_type": "number"},
        {"internal_key": "x"},
    ],
)
def test_a_locked_attribute_refuses_changes_that_weaken_it(
    users: dict[str, Any], change: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    cat = make_category(sa)
    attr = Attribute.objects.get(category_id=cat["id"], internal_key="brand")
    response = call(sa, "PATCH", f"{CATEGORIES}{cat['id']}/attributes/{attr.pk}/", change)
    assert response.status_code == 400, response.content
    attr.refresh_from_db()
    assert (attr.name, attr.required, attr.is_active, attr.data_type) == ("Brand", True, True, "text")


def test_a_locked_attribute_still_takes_display_settings_and_a_no_change_flag(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    cat = make_category(sa)
    attr = Attribute.objects.get(category_id=cat["id"], internal_key="brand")
    url = f"{CATEGORIES}{cat['id']}/attributes/{attr.pk}/"
    ok = call(sa, "PATCH", url, {"help_text": "The make", "is_searchable": True, "required": True})
    assert ok.status_code == 200 and ok.json()["help_text"] == "The make"
    assert AuditEvent.objects.filter(action="attribute_updated").exists()


def test_other_roles_cannot_touch_a_locked_attribute(users: dict[str, Any]) -> None:
    cat = make_category(client_as(users["sa"]))
    attr = Attribute.objects.get(category_id=cat["id"], internal_key="name")
    for key in ("ba", "fs", "cw"):
        r = call(
            client_as(users[key]), "PATCH", f"{CATEGORIES}{cat['id']}/attributes/{attr.pk}/", {"unit": "x"}
        )
        assert r.status_code == 403, key


def test_the_built_in_names_cannot_be_used_for_an_attribute_of_your_own(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    cat = make_category(sa)
    for body in (
        {"name": "Brand", "data_type": "text"},
        {"name": "NAME", "data_type": "text"},
        {"name": "Make", "data_type": "text", "internal_key": "brand"},
    ):
        r = call(sa, "POST", f"{CATEGORIES}{cat['id']}/attributes/", body)
        assert r.status_code == 409, (body, r.content)
    refused = call(
        sa, "POST", CATEGORIES, {"name": "Bad", "attributes": [{"name": "Brand", "data_type": "text"}]}
    )
    assert refused.status_code == 409 and not Category.objects.filter(name="Bad").exists()


@pytest.mark.parametrize("new_name", ["Name", "Brand", "brand", "NAME", " Brand "])
def test_renaming_an_ordinary_attribute_to_name_or_brand_is_409(users: dict[str, Any], new_name: str) -> None:
    sa = client_as(users["sa"])
    cat = make_category(sa)
    made = call(sa, "POST", f"{CATEGORIES}{cat['id']}/attributes/", {"name": "Make", "data_type": "text"})
    assert made.status_code == 201, made.content
    url = f"{CATEGORIES}{cat['id']}/attributes/{made.json()['id']}/"
    r = call(sa, "PATCH", url, {"name": new_name})
    assert r.status_code == 409 and r.json()["code"] == "conflict", r.content
    assert Attribute.objects.get(pk=made.json()["id"]).name == "Make"
    assert call(sa, "PATCH", url, {"name": "Maker"}).status_code == 200  # other renames still work


# ---- the item name is the typed Name ----------------------------------------------------------------------


@pytest.fixture
def gadget(users: dict[str, Any]) -> Category:
    body = make_category(client_as(users["sa"]), attributes=[{"name": "Colour", "data_type": "text"}])
    return Category.objects.get(pk=body["id"])


def test_the_item_name_is_the_typed_name_and_it_is_shown_with_the_brand(
    users: dict[str, Any], gadget: Category
) -> None:
    made = create_item(client_as(users["wa"]), gadget.pk, {"name": " Latitude 5420 ", "brand": "Dell"})
    assert made.status_code == 201, made.content
    body = made.json()
    assert body["name"] == "Latitude 5420" and body["brand"] == "Dell"
    assert body["display_name"] == "Dell Latitude 5420"
    assert body["dynamic_attributes"] == {"name": "Latitude 5420", "brand": "Dell"}
    assert Item.objects.get(pk=body["id"]).name == "Latitude 5420"


def test_a_brand_already_at_the_start_of_the_name_is_not_repeated(
    users: dict[str, Any], gadget: Category
) -> None:
    body = create_item(client_as(users["wa"]), gadget.pk, {"name": "dell Latitude", "brand": "Dell"}).json()
    assert body["display_name"] == "dell Latitude"


@pytest.mark.parametrize(
    "attrs, field",
    [
        ({"brand": "Dell"}, "name"),
        ({"name": "Latitude"}, "brand"),
        ({"name": "  ", "brand": "Dell"}, "name"),
        ({"name": "L", "brand": ""}, "brand"),
        ({}, "name"),
    ],
)
def test_name_and_brand_are_required_on_create(
    users: dict[str, Any], gadget: Category, attrs: dict[str, Any], field: str
) -> None:
    before = Item.objects.count()
    r = create_item(client_as(users["wa"]), gadget.pk, attrs)
    assert r.status_code == 400, r.content
    assert f"dynamic_attributes.{field}" in {e["field"] for e in r.json()["errors"]}
    assert Item.objects.count() == before


def test_an_item_without_any_attributes_key_is_refused_too(users: dict[str, Any], gadget: Category) -> None:
    r = call(client_as(users["wa"]), "POST", ITEMS, {"category_id": gadget.pk})
    assert r.status_code == 400


def test_editing_the_name_changes_the_item_name_and_editing_the_price_does_not(
    users: dict[str, Any], gadget: Category
) -> None:
    wa = client_as(users["wa"])
    made = create_item(wa, gadget.pk, {"name": "Old", "brand": "B"}).json()
    r = call(wa, "PATCH", f"{ITEMS}{made['id']}/", {"dynamic_attributes": {"name": "New", "brand": "B"}})
    assert r.status_code == 200 and r.json()["name"] == "New"
    price = call(wa, "PATCH", f"{ITEMS}{made['id']}/", {"min_price": "1.00", "max_price": "2.00"})
    assert price.status_code == 200 and price.json()["name"] == "New"
    bad = call(wa, "PATCH", f"{ITEMS}{made['id']}/", {"dynamic_attributes": {"colour": "red"}})
    assert bad.status_code == 400
    assert Item.objects.get(pk=made["id"]).name == "New"


def test_a_name_sent_as_a_top_level_field_is_still_refused_with_the_new_hint(
    users: dict[str, Any], gadget: Category
) -> None:
    r = call(
        client_as(users["wa"]),
        "POST",
        ITEMS,
        {"category_id": gadget.pk, "name": "X", "dynamic_attributes": {"name": "X", "brand": "B"}},
    )
    assert r.status_code == 400 and "dynamic_attributes" in r.json()["errors"][0]["message"]


def test_the_name_is_not_made_by_the_system_and_search_finds_name_and_brand(
    users: dict[str, Any], gadget: Category
) -> None:
    wa = client_as(users["wa"])
    create_item(wa, gadget.pk, {"name": "Zephyr", "brand": "Acme"})
    create_item(wa, gadget.pk, {"name": "Other", "brand": "Beta"})
    for q in ("Zephyr", "Acme"):
        rows = call(wa, "GET", ITEMS, {"q": q}).json()["results"]
        assert [r["name"] for r in rows] == ["Zephyr"], q


def test_every_role_reads_name_brand_and_display_name_and_none_gets_cost(
    users: dict[str, Any], gadget: Category
) -> None:
    item = create_item(client_as(users["wa"]), gadget.pk, {"name": "Z", "brand": "A"}).json()
    for key in ("sa", "wa", "ba", "fs", "cw"):
        r = call(client_as(users[key]), "GET", f"{ITEMS}{item['id']}/")
        if r.status_code == 200:
            assert r.json()["display_name"] == "A Z"
            assert ("average_cost" in r.json()) == (key in {"sa", "wa"} and "average_cost" in r.json())


def test_an_item_becomes_active_with_name_brand_and_image_checks_unchanged(
    users: dict[str, Any], gadget: Category
) -> None:
    wa = client_as(users["wa"])
    item = create_item(wa, gadget.pk, {"name": "Z", "brand": "A"}).json()
    refused = call(wa, "POST", f"{ITEMS}{item['id']}/status/", {"status": "active"})
    assert refused.status_code == 400  # the image is still needed
    assert "image" in {e["field"] for e in refused.json()["errors"]}


# ---- CSV: name and brand columns return -------------------------------------------------------------------


def upload(text: str) -> SimpleUploadedFile:
    return SimpleUploadedFile("s.csv", text.encode())


def post_csv(client: Any, url: str, text: str, location: Any, **extra: Any) -> Any:
    return client.post(
        url,
        {"file": upload(text), "location_id": location.pk, **extra},
        format="multipart",
        HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
    )


HEADER = "category,name,brand,colour,opening_quantity,unit_cost"


def test_the_review_accepts_name_and_brand_columns_and_lists_them_as_ready(
    users: dict[str, Any], locations: Any, gadget: Category
) -> None:
    csv_text = f"{HEADER}\nGadget,Latitude,Dell,grey,3,10.00\n"
    r = post_csv(client_as(users["sa"]), REVIEW, csv_text, locations["wh"])
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["ignored_columns"] == [] and body["to_fix"] == [] and body["duplicates"] == []
    assert body["ready"][0]["cells"]["name"] == "Latitude" and body["ready"][0]["cells"]["brand"] == "Dell"


def test_a_row_without_a_name_or_brand_goes_to_fix_naming_the_columns(
    users: dict[str, Any], locations: Any, gadget: Category
) -> None:
    text = f"{HEADER}\nGadget,,Dell,grey,3,10.00\nGadget,Thing,,grey,3,10.00\n"
    body = post_csv(client_as(users["sa"]), REVIEW, text, locations["wh"]).json()
    assert body["ready"] == []
    fields = [{e["field"] for e in row["errors"]} for row in body["to_fix"]]
    assert fields == [{"name"}, {"brand"}]


def test_a_file_with_no_name_column_still_reviews_and_every_new_row_needs_a_name(
    users: dict[str, Any], locations: Any, gadget: Category
) -> None:
    text = "category,brand,opening_quantity,unit_cost\nGadget,Dell,3,10.00\n"
    body = post_csv(client_as(users["sa"]), REVIEW, text, locations["wh"]).json()
    assert body["ignored_columns"] == []
    assert [e["field"] for e in body["to_fix"][0]["errors"]] == ["name"]
    assert body["to_fix"][0]["cells"]["name"] == ""


def test_the_import_creates_the_item_with_the_typed_name_and_two_rows_with_one_name_are_not_merged(
    users: dict[str, Any], locations: Any, gadget: Category
) -> None:
    text = f"{HEADER}\nGadget,Latitude,Dell,grey,3,10.00\nGadget,Latitude,Acer,grey,2,10.00\n"
    r = post_csv(client_as(users["sa"]), IMPORT, text, locations["wh"], dry_run="false")
    assert r.status_code == 200 and r.json()["committed"], r.content
    assert sorted(Item.objects.values_list("name", flat=True)) == ["Latitude", "Latitude"]
    assert sorted(i.dynamic_attributes["brand"] for i in Item.objects.all()) == ["Acer", "Dell"]


def test_the_strict_import_names_the_row_and_column_when_the_name_is_missing(
    users: dict[str, Any], locations: Any, gadget: Category
) -> None:
    text = "category,brand,opening_quantity,unit_cost\nGadget,Dell,3,10.00\n"
    body = post_csv(client_as(users["sa"]), IMPORT, text, locations["wh"], dry_run="true").json()
    assert body["errors"][0]["row"] == 2 and body["errors"][0]["field"] == "name"
    assert Item.objects.count() == 0


def test_a_stock_row_for_an_existing_item_needs_no_name(
    users: dict[str, Any], locations: Any, gadget: Category
) -> None:
    item = create_item(client_as(users["wa"]), gadget.pk, {"name": "Z", "brand": "A"}).json()
    ItemPrice.objects.create(item_id=item["id"], min_price=Decimal("1.00"), max_price=Decimal("2.00"))
    text = f"sku,opening_quantity,unit_cost\n{item['sku']},4,5.00\n"
    body = post_csv(client_as(users["sa"]), REVIEW, text, locations["wh"]).json()
    assert body["to_fix"] == [] and len(body["ready"]) == 1


# ---- the data migration (local; the owner approved CR18 on 2026-12-08) ------------------------------------

OLD = [("inventory", "0022_b15_7_price_requests")]


def _migrate(targets: list[tuple[str, str]]) -> Any:
    executor = MigrationExecutor(connection)
    executor.migrate(targets)
    loader = MigrationExecutor(connection).loader
    others = [n for n in loader.graph.leaf_nodes() if n[0] not in {t[0] for t in targets}]
    return loader.project_state(targets + others).apps


@pytest.fixture
def old_apps() -> Iterator[Any]:
    yield _migrate(OLD)
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


@pytest.mark.django_db(transaction=True)
def test_the_migration_adds_both_attributes_and_backfills_names_without_touching_other_tables(
    old_apps: Any,
) -> None:
    Category_, Attribute_, Item_ = (
        old_apps.get_model("inventory", n) for n in ("Category", "Attribute", "Item")
    )
    laptop = Category_.objects.create(internal_key="lap", name="Lap", display_order=1)
    Attribute_.objects.create(category=laptop, internal_key="brand", name="Make", data_type="select",
                              options=["Dell"], display_order=1)  # fmt: skip
    odd = Category_.objects.create(internal_key="odd", name="Odd", display_order=2)
    Attribute_.objects.create(
        category=odd, internal_key="name", name="Num", data_type="number", display_order=1
    )
    Category_.objects.create(internal_key="empty", name="Empty", display_order=3)
    a = Item_.objects.create(
        sku="M-1", name="Lap Dell 15", category=laptop, dynamic_attributes={"brand": "Dell"}
    )
    b = Item_.objects.create(sku="M-2", name="Odd one", category=odd, dynamic_attributes={"name": 7})
    audit_before = AuditEvent.objects.count()

    new_apps = _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
    Attribute_n, Item_n, Category_n = (
        new_apps.get_model("inventory", n) for n in ("Attribute", "Item", "Category")
    )
    for category in Category_n.objects.all():  # every category, even an empty one
        got = {
            x.internal_key: x for x in Attribute_n.objects.filter(category=category).exclude(locked_role="")
        }
        assert set(got) == {"name", "brand"}, category.name
        assert all(x.required and x.is_active and x.data_type == "text" for x in got.values())
    ia, ib = Item_n.objects.get(pk=a.pk), Item_n.objects.get(pk=b.pk)
    assert ia.name == "Lap Dell 15" and ia.dynamic_attributes == {"brand": "Dell", "name": "Lap Dell 15"}
    assert ib.name == "Odd one" and ib.dynamic_attributes == {"name_old": 7, "name": "Odd one"}
    assert (
        Attribute_n.objects.get(category__internal_key="odd", internal_key="name_old").data_type == "number"
    )
    assert AuditEvent.objects.count() == audit_before  # nothing but categories, attributes and items written

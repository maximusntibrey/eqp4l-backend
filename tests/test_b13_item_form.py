"""B13.20, B18.1, B13.5 (CR1, CR18): the item form is a category, its attributes and a price range.

The name is the typed Name (B18.1 reversed the system-made name of B13.21); an option still in use cannot
be removed.
"""

from decimal import Decimal
from typing import Any

import pytest

from audit.models import AuditEvent
from inventory.models import Category, Item, ItemPrice
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

pytestmark = pytest.mark.django_db
ITEMS = "/api/v1/items/"


@pytest.fixture
def phone() -> Category:
    cat = factories.category("Phone")
    factories.attribute(cat, "model", "text", show_in_list=True, required=True)
    factories.attribute(cat, "storage_gb", "number", show_in_list=True, unit="GB")
    factories.attribute(cat, "colour", "select", options=["Black", "Blue"])
    factories.attribute(cat, "five_g", "boolean", show_in_list=True, name="5G")
    return cat


def create(client: Any, category: Category, attributes: dict[str, Any] | None = None, **extra: Any) -> Any:
    """Name and Brand are built in and required (B18.1): a test that does not care gets defaults."""
    given = attributes or {}
    typed = {"name": f"{category.name} {given.get('model', 'item')}", "brand": "Acme", **given}
    return call(client, "POST", ITEMS, {"category_id": category.pk, "dynamic_attributes": typed, **extra})


# ---- B13.20: the form takes a category, attributes and the price range only ------------------------------


def test_an_item_saves_with_only_a_category_attributes_and_a_price(
    users: dict[str, Any], phone: Category
) -> None:
    response = create(
        client_as(users["wa"]),
        phone,
        {"name": "Galaxy S23", "brand": "Samsung", "model": "Galaxy S23", "storage_gb": 128},
        min_price="900.00",
        max_price="1100.00",
    )
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["status"] == "draft" and body["sku"].startswith("SKU-")
    assert (body["min_price"], body["max_price"], body["needs_minimum"]) == ("900.00", "1100.00", False)
    assert body["dynamic_attributes"] == {
        "name": "Galaxy S23",
        "brand": "Samsung",
        "model": "Galaxy S23",
        "storage_gb": 128,
    }
    assert body["name"] == "Galaxy S23" and body["display_name"] == "Samsung Galaxy S23"
    assert "brand_id" not in body and "brand_name" not in body  # the brand is an attribute (B14.3, B18.1)


def test_an_item_needs_a_category_a_name_and_a_brand(users: dict[str, Any], phone: Category) -> None:
    assert create(client_as(users["sa"]), phone).status_code == 201
    missing = call(client_as(users["sa"]), "POST", ITEMS, {})
    assert missing.status_code == 400 and missing.json()["errors"][0]["field"] == "category_id"


@pytest.mark.parametrize(
    "field",
    ["name", "description", "show_on_website", "search_keywords", "key_specs", "selling_price", "brand_id"],
)
def test_a_retired_field_is_refused_naming_it_on_create_and_on_edit(
    field: str, users: dict[str, Any], phone: Category
) -> None:
    sa = client_as(users["sa"])
    value: Any = {} if field == "key_specs" else (True if field == "show_on_website" else "x")
    refused = create(sa, phone, {"model": "A"}, **{field: value})
    assert refused.status_code == 400 and refused.json()["errors"][0]["field"] == field
    assert not Item.objects.exists()
    made = create(sa, phone, {"model": "A"}).json()
    again = call(sa, "PATCH", f"{ITEMS}{made['id']}/", {field: value})
    assert again.status_code == 400 and again.json()["errors"][0]["field"] == field


def test_the_brand_is_a_required_locked_attribute(users: dict[str, Any], phone: Category) -> None:
    made = create(client_as(users["wa"]), phone, {"model": "A", "brand": "Samsung"})
    assert made.status_code == 201 and made.json()["dynamic_attributes"]["brand"] == "Samsung"
    without = call(
        client_as(users["wa"]),
        "POST",
        ITEMS,
        {"category_id": phone.pk, "dynamic_attributes": {"name": "B", "model": "B"}},
    )  # B18.1: not creatable without a brand
    assert without.status_code == 400


@pytest.mark.parametrize("key", ["ba", "fs", "cw"])
def test_other_roles_cannot_write_items(key: str, users: dict[str, Any], phone: Category) -> None:
    assert create(client_as(users[key]), phone, {"model": "A"}).status_code == 403


# ---- B18.1: the typed name ------------------------------------------------------------------------------


def test_the_name_is_what_was_typed_whatever_the_other_attributes_say(
    users: dict[str, Any], phone: Category
) -> None:
    made = create(
        client_as(users["sa"]),
        phone,
        {"name": "Galaxy S23", "model": "x", "storage_gb": 128, "colour": "Blue", "five_g": True},
    )
    assert made.json()["name"] == "Galaxy S23"  # not made from the category and its main attributes


def test_a_false_value_adds_nothing_to_the_name(users: dict[str, Any], phone: Category) -> None:
    made = create(
        client_as(users["sa"]), phone, {"name": "Galaxy", "model": "Galaxy", "five_g": False}
    ).json()
    assert made["name"] == "Galaxy" and made["display_name"] == "Acme Galaxy"


def test_the_name_follows_what_is_typed_and_a_category_change_needs_it_again(
    users: dict[str, Any], phone: Category
) -> None:
    sa = client_as(users["sa"])
    made = create(sa, phone, {"name": "Galaxy 64", "model": "Galaxy", "storage_gb": 64}).json()
    typed = {"name": "Galaxy 256", "brand": "Acme", "model": "Galaxy", "storage_gb": 256}
    edited = call(sa, "PATCH", f"{ITEMS}{made['id']}/", {"dynamic_attributes": typed})
    assert edited.status_code == 200 and edited.json()["name"] == "Galaxy 256"
    price_only = call(sa, "PATCH", f"{ITEMS}{made['id']}/", {"min_price": "5.00", "max_price": "9.00"})
    assert price_only.json()["name"] == "Galaxy 256"  # untouched attributes keep their name
    other = factories.category("Tablet")
    factories.attribute(other, "screen", "decimal", show_in_list=True, unit="in")
    refused = call(
        sa,
        "PATCH",
        f"{ITEMS}{made['id']}/",
        {"category_id": other.pk, "dynamic_attributes": {"screen": "10.5"}},
    )
    assert refused.status_code == 400  # the old values do not carry over: type the name and brand again
    moved = call(
        sa,
        "PATCH",
        f"{ITEMS}{made['id']}/",
        {
            "category_id": other.pk,
            "dynamic_attributes": {"name": "Tab 10", "brand": "Acme", "screen": "10.5"},
        },
    )
    assert moved.status_code == 200, moved.content
    assert moved.json()["name"] == "Tab 10"


def test_the_typed_name_is_what_sales_stock_search_show(
    users: dict[str, Any], locations: dict[str, Any], phone: Category
) -> None:
    sa = client_as(users["sa"])
    made = create(
        sa, phone, {"name": "Galaxy S23 128 GB", "model": "S23"}, min_price="10.00", max_price="10.00"
    ).json()
    Item.objects.filter(pk=made["id"]).update(status="active")
    item = Item.objects.get(pk=made["id"])
    stock(locations["a"], item, 3)
    assert [r["id"] for r in call(sa, "GET", ITEMS, {"q": "galaxy s23"}).json()["results"]] == [item.pk]
    sale = call(
        client_as(users["ba"]),
        "POST",
        "/api/v1/sales/",
        {
            "payment_method": "cash",
            "customer": {"name": "Ama", "phone": "0244123456"},
            "lines": [{"item_id": item.pk, "quantity": 1}],
        },
    )
    assert sale.json()["lines"][0]["item_name"] == "Galaxy S23 128 GB"
    stock_rows = call(client_as(users["ba"]), "GET", "/api/v1/stock/").json()["results"]
    assert stock_rows[0]["item_name"] == "Galaxy S23 128 GB"
    branches = call(client_as(users["ba"]), "GET", f"{ITEMS}{item.pk}/branch-availability/")
    assert (
        branches.status_code == 200
        and call(client_as(users["ba"]), "GET", ITEMS, {"q": "Galaxy"}).json()["count"] == 1
    )


def test_the_image_is_still_needed_to_activate_and_activation_still_needs_the_required_attributes(
    users: dict[str, Any], phone: Category
) -> None:
    sa = client_as(users["sa"])
    made = create(sa, phone, {"storage_gb": 64}).json()  # `model` is required and missing
    refused = call(sa, "POST", f"{ITEMS}{made['id']}/status/", {"status": "active"})
    assert refused.status_code == 400
    fields = {e["field"] for e in refused.json()["errors"]}
    assert {"image", "dynamic_attributes.model"} <= fields or {"image", "dynamic_attributes"} <= fields


def test_the_duplicate_warning_uses_the_typed_name(users: dict[str, Any], phone: Category) -> None:
    sa = client_as(users["sa"])
    one = create(sa, phone, {"name": "Galaxy 128", "model": "Galaxy"}).json()
    two = create(sa, phone, {"name": "Galaxy 128", "model": "Galaxy"}).json()
    assert two["warnings"][0]["code"] == "duplicate_name_model" and two["warnings"][0]["item_id"] == one["id"]


def test_an_item_with_a_price_and_only_the_built_in_attributes_saves_and_audits(
    users: dict[str, Any], phone: Category
) -> None:
    made = create(client_as(users["wa"]), phone, None, min_price="1.00", max_price="2.00").json()
    assert ItemPrice.objects.get(item_id=made["id"]).max_price == Decimal("2.00")
    event = AuditEvent.objects.get(action="item_created")
    assert event.after_values["name"] == made["name"] and event.after_values["category_id"] == phone.pk  # type: ignore[index]


# ---- B13.5: option safety --------------------------------------------------------------------------------


@pytest.fixture
def stored(users: dict[str, Any], phone: Category) -> dict[str, Any]:
    sa = client_as(users["sa"])
    storage = factories.attribute(phone, "storage_type", "select", options=["SSD", "HDD", "eMMC"])
    tags = factories.attribute(phone, "tags", "multiselect", options=["new", "used", "open box"])
    create(sa, phone, {"model": "A", "storage_type": "HDD", "tags": ["new", "used"]})
    create(sa, phone, {"model": "B", "storage_type": "HDD", "tags": ["used"]})
    create(sa, phone, {"model": "C", "storage_type": "SSD"})
    return {"category": phone, "storage": storage, "tags": tags, "sa": sa}


def patch(w: dict[str, Any], attribute: Any, options: list[str], key: str = "sa") -> Any:
    url = f"/api/v1/categories/{w['category'].pk}/attributes/{attribute.pk}/"
    return call(w[key] if key != "sa" else w["sa"], "PATCH", url, {"options": options})


def test_removing_an_option_in_use_is_a_409_with_the_count(stored: dict[str, Any]) -> None:
    response = patch(stored, stored["storage"], ["SSD", "eMMC"])  # HDD is on 2 items
    assert response.status_code == 409 and response.json()["code"] == "conflict"
    assert response.json()["errors"][0]["field"] == "options" and "HDD (2)" in response.json()["message"]
    stored["storage"].refresh_from_db()
    assert stored["storage"].options == ["SSD", "HDD", "eMMC"]  # nothing changed


def test_an_unused_option_can_be_removed_and_options_can_be_added_any_time(stored: dict[str, Any]) -> None:
    assert patch(stored, stored["storage"], ["SSD", "HDD"]).status_code == 200  # eMMC is on no item
    assert patch(stored, stored["storage"], ["SSD", "HDD", "NVMe"]).status_code == 200
    stored["storage"].refresh_from_db()
    assert stored["storage"].options == ["SSD", "HDD", "NVMe"]


def test_a_multiselect_option_in_use_is_counted_per_option_and_in_total(stored: dict[str, Any]) -> None:
    response = patch(stored, stored["tags"], ["new", "open box"])  # "used" is on 2 items
    assert response.status_code == 409 and "used (2)" in response.json()["message"]
    assert patch(stored, stored["tags"], ["used", "open box"]).status_code == 409  # "new" is on 1 item
    assert patch(stored, stored["tags"], ["new", "used"]).status_code == 200  # only "open box" goes


def test_a_deactivated_items_option_is_still_protected_and_other_categories_are_not_counted(
    stored: dict[str, Any], users: dict[str, Any]
) -> None:
    other = factories.category("Tablet")
    factories.attribute(other, "storage_type", "select", options=["HDD", "SSD"])
    create(client_as(users["sa"]), other, {"storage_type": "HDD"})  # another category's HDD
    Item.objects.filter(category=stored["category"]).update(status="discontinued")
    assert (
        patch(stored, stored["storage"], ["SSD", "eMMC"]).status_code == 409
    )  # discontinued items keep values
    Item.objects.filter(category=stored["category"], dynamic_attributes__storage_type="HDD").delete()
    assert (
        patch(stored, stored["storage"], ["SSD", "eMMC"]).status_code == 200
    )  # the tablet's HDD does not count


def test_the_data_type_cannot_change(stored: dict[str, Any]) -> None:
    url = f"/api/v1/categories/{stored['category'].pk}/attributes/{stored['storage'].pk}/"
    response = call(stored["sa"], "PATCH", url, {"data_type": "text"})
    assert response.status_code == 400 and response.json()["errors"][0]["field"] == "data_type"


@pytest.mark.parametrize("key", ["ba", "fs", "cw"])
def test_other_roles_cannot_change_options(key: str, stored: dict[str, Any], users: dict[str, Any]) -> None:
    url = f"/api/v1/categories/{stored['category'].pk}/attributes/{stored['storage'].pk}/"
    assert (
        call(client_as(users[key]), "PATCH", url, {"options": ["SSD", "HDD", "eMMC", "x"]}).status_code == 403
    )

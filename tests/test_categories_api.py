"""B11.1, B11.2 (CR1): generic categories and attributes, management API, item attribute validation."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest
from django.db import IntegrityError, connection

from audit.models import AuditEvent
from config.errors import ApiError
from inventory import category_services as svc
from inventory.models import Attribute, AttributeDataType, Brand, Category, Item
from tests import factories
from tests.api import call, client_as
from tests.test_items_api import ITEMS

CATS = "/api/v1/categories/"
ALLOWED = ("sa", "wa")
REFUSED = ("ba", "fs")


def body(brand: Brand, **over: Any) -> dict[str, Any]:
    """An item in the plain "Laptop" category: it has only the attributes a test adds itself."""
    data: dict[str, Any] = {
        "category_id": factories.category("Laptop").pk,
        "brand_id": brand.pk,
    }
    data.update(over)
    return data


def attrs_url(category: Category, tail: str = "") -> str:
    return f"{CATS}{category.pk}/attributes/{tail}"


@pytest.fixture
def laptop(db: None) -> Category:
    return factories.category("Laptop")


@pytest.fixture
def brand(db: None) -> Brand:
    return Brand.objects.create(name="HP")


def add(category: Category, key: str, kind: str, **over: Any) -> Attribute:
    values: dict[str, Any] = {"internal_key": key, "name": key.title(), "data_type": kind}
    values.update(over)
    return Attribute.objects.create(category=category, **values)


# ---- data model -----------------------------------------------------------------------------------------


def test_attribute_key_is_unique_per_category_but_reusable_in_another(laptop: Category) -> None:
    other = factories.category("Accessory")
    add(laptop, "colour", "text")
    add(other, "colour", "text")
    with pytest.raises(IntegrityError):
        add(laptop, "colour", "text")


def test_a_fresh_database_has_no_categories_and_the_internal_key_is_unique(db: None) -> None:
    assert Category.objects.count() == 0
    factories.category("Laptop")
    with pytest.raises(IntegrityError):
        Category.objects.create(internal_key="laptop", name="Dupe")


# ---- permission matrix ----------------------------------------------------------------------------------


def test_anonymous_is_refused_everywhere(api: Any, laptop: Category) -> None:
    for method, url in (
        ("GET", CATS),
        ("POST", CATS),
        ("PATCH", f"{CATS}{laptop.pk}/"),
        ("GET", attrs_url(laptop)),
    ):
        assert call(api, method, url, {}).status_code in (401, 403), (method, url)


@pytest.mark.parametrize("role", ["sa", "wa", "ba", "fs"])
def test_every_role_can_read_the_schema(users: dict[str, Any], laptop: Category, role: str) -> None:
    add(laptop, "colour", "text")
    client = client_as(users[role])
    listed = client.get(CATS)
    assert listed.status_code == 200 and next(c["internal_key"] for c in listed.json()) == "laptop"
    assert client.get(f"{CATS}{laptop.pk}/").json()["attributes"][0]["internal_key"] == "colour"
    assert [a["internal_key"] for a in client.get(attrs_url(laptop)).json()] == ["colour"]
    assert client.get(f"{CATS}99999/").status_code == 404
    assert client.get(attrs_url(Category(pk=99999))).status_code == 404


@pytest.mark.parametrize("role", REFUSED)
def test_branch_admin_and_front_staff_cannot_write(
    users: dict[str, Any], laptop: Category, role: str
) -> None:
    attribute = add(laptop, "colour", "text")
    client = client_as(users[role])
    calls = [
        ("POST", CATS, {"internal_key": "tablet", "name": "Tablet"}),
        ("PATCH", f"{CATS}{laptop.pk}/", {"name": "X"}),
        ("POST", f"{CATS}reorder/", {"ids": [1]}),
        ("POST", attrs_url(laptop), {"internal_key": "ram", "name": "RAM", "data_type": "text"}),
        ("PATCH", attrs_url(laptop, f"{attribute.pk}/"), {"name": "X"}),
        ("POST", attrs_url(laptop, "reorder/"), {"ids": [attribute.pk]}),
    ]
    for method, url, payload in calls:
        response = call(client, method, url, payload)
        assert response.status_code == 403 and response.json()["code"] == "permission_denied", (method, url)
    assert Category.objects.count() == 1 and Attribute.objects.count() == 1
    assert not AuditEvent.objects.filter(action__startswith="categor").exists()
    assert not AuditEvent.objects.filter(action__startswith="attribute").exists()


# ---- category management --------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ALLOWED)
def test_sa_and_wa_create_update_and_deactivate_a_category(users: dict[str, Any], role: str) -> None:
    client = client_as(users[role])
    created = call(client, "POST", CATS, {"internal_key": "tablet", "name": " Tablet "})
    assert created.status_code == 201, created.content
    data = created.json()
    assert data["name"] == "Tablet" and data["is_active"] is True and data["display_order"] == 1
    assert data["attributes"] == []
    url = f"{CATS}{data['id']}/"
    renamed = call(client, "PATCH", url, {"name": "Tablets"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Tablets"
    off = call(client, "PATCH", url, {"is_active": False})
    assert off.json()["is_active"] is False
    assert call(client, "PATCH", url, {"is_active": True}).json()["is_active"] is True
    created_event = AuditEvent.objects.get(action="category_created", target_ref="tablet")
    assert created_event.actor_id == users[role].pk and created_event.after_values["name"] == "Tablet"  # type: ignore[index]
    updates = AuditEvent.objects.filter(action="category_updated", target_ref="tablet").order_by("id")
    assert updates.count() == 3
    assert updates[1].before_values["is_active"] is True and updates[1].after_values["is_active"] is False  # type: ignore[index]


@pytest.mark.parametrize(
    "payload, field",
    [
        ({"internal_key": "Bad Key", "name": "X"}, "internal_key"),
        ({"internal_key": "1abc", "name": "X"}, "internal_key"),
        ({"name": "X"}, "internal_key"),
        ({"internal_key": "ok"}, "name"),
        ({"internal_key": "ok", "name": "   "}, "name"),
        ({"internal_key": "ok", "name": "x" * 51}, "name"),
        ({"internal_key": "laptop", "name": "Other"}, "internal_key"),
        ({"internal_key": "ok", "name": "laptop"}, "name"),
    ],
)
def test_category_bad_input_gets_the_standard_error(
    users: dict[str, Any], laptop: Category, payload: dict[str, Any], field: str
) -> None:
    response = call(client_as(users["sa"]), "POST", CATS, payload)
    assert response.status_code in (400, 409), response.content
    assert field in [e["field"] for e in response.json()["errors"]]
    assert Category.objects.count() == 1


def test_category_patch_rules(users: dict[str, Any], laptop: Category) -> None:
    sa = client_as(users["sa"])
    factories.category("Accessory")
    url = f"{CATS}{laptop.pk}/"
    assert call(sa, "PATCH", url, {}).status_code == 400
    assert call(sa, "PATCH", url, {"internal_key": "computer"}).json()["errors"][0]["field"] == "internal_key"
    assert call(sa, "PATCH", url, {"name": "Accessory"}).status_code == 409
    assert call(sa, "PATCH", f"{CATS}99999/", {"name": "Q"}).status_code == 404
    assert call(sa, "PATCH", url, {"is_active": "maybe"}).status_code == 400
    laptop.refresh_from_db()
    assert laptop.internal_key == "laptop" and laptop.name == "Laptop"


def test_there_is_no_delete(users: dict[str, Any], laptop: Category) -> None:
    sa = client_as(users["sa"])
    assert call(sa, "DELETE", f"{CATS}{laptop.pk}/").status_code == 405
    assert call(sa, "DELETE", attrs_url(laptop, "1/")).status_code == 405


def test_idempotent_create_replays_and_conflicting_body_is_refused(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    key = str(uuid.uuid4())
    first = call(sa, "POST", CATS, {"internal_key": "tablet", "name": "Tablet"}, key=key)
    again = call(sa, "POST", CATS, {"internal_key": "tablet", "name": "Tablet"}, key=key)
    assert first.status_code == 201 and again.status_code == 201 and again.json() == first.json()
    assert Category.objects.filter(internal_key="tablet").count() == 1
    assert AuditEvent.objects.filter(action="category_created").count() == 1
    clash = call(sa, "POST", CATS, {"internal_key": "other", "name": "Other"}, key=key)
    assert clash.status_code == 409 and clash.json()["code"] == "idempotency_conflict"
    assert call(sa, "POST", CATS, {"internal_key": "z", "name": "Z"}, key=False).status_code == 400


@pytest.mark.parametrize("role", ALLOWED)
def test_reorder_categories(users: dict[str, Any], role: str) -> None:
    client = client_as(users[role])
    for name in ("Laptop", "Laptop Part", "Accessory"):
        factories.category(name)
    ids = list(Category.objects.order_by("display_order").values_list("pk", flat=True))
    new_order = [ids[2], ids[0], ids[1]]
    response = call(client, "POST", f"{CATS}reorder/", {"ids": new_order})
    assert response.status_code == 200 and [c["id"] for c in response.json()] == new_order
    assert [c["id"] for c in client.get(CATS).json()] == new_order
    event = AuditEvent.objects.get(action="categories_reordered")
    assert event.actor_id == users[role].pk
    for bad in ([ids[0]], [ids[0], ids[0], ids[1]], [*ids, 99999], []):
        refused = call(client, "POST", f"{CATS}reorder/", {"ids": bad})
        assert refused.status_code == 400, bad
    assert [c["id"] for c in client.get(CATS).json()] == new_order  # a refusal changes nothing


# ---- attribute management -------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ALLOWED)
def test_sa_and_wa_manage_attributes(users: dict[str, Any], laptop: Category, role: str) -> None:
    client = client_as(users[role])
    ram = call(
        client,
        "POST",
        attrs_url(laptop),
        {"internal_key": "ram_gb", "name": "RAM", "data_type": "number", "required": True},
    )
    assert ram.status_code == 201, ram.content
    assert ram.json()["required"] is True and ram.json()["is_active"] is True and ram.json()["options"] == []
    kind = call(
        client,
        "POST",
        attrs_url(laptop),
        {"internal_key": "storage", "name": "Storage", "data_type": "select", "options": ["SSD", " HDD "]},
    )
    assert kind.status_code == 201 and kind.json()["options"] == ["SSD", "HDD"]
    assert kind.json()["display_order"] == ram.json()["display_order"] + 1
    url = attrs_url(laptop, f"{kind.json()['id']}/")
    changed = call(
        client, "PATCH", url, {"name": "Storage type", "options": ["SSD", "HDD", "eMMC"], "required": True}
    )
    assert changed.status_code == 200 and changed.json()["options"] == ["SSD", "HDD", "eMMC"]
    off = call(client, "PATCH", url, {"is_active": False})
    assert off.json()["is_active"] is False
    listed = [a["internal_key"] for a in client.get(attrs_url(laptop)).json()]
    assert listed == ["ram_gb", "storage"]  # deactivated attributes stay listed for the manager screen
    assert AuditEvent.objects.filter(action="attribute_created", actor_id=users[role].pk).count() == 2
    event = AuditEvent.objects.filter(action="attribute_updated").order_by("id").last()
    assert event is not None and event.target_ref == "laptop.storage"
    assert event.before_values["is_active"] is True and event.after_values["is_active"] is False  # type: ignore[index]


@pytest.mark.parametrize(
    "payload, field",
    [
        ({"internal_key": "Ram", "name": "RAM", "data_type": "text"}, "internal_key"),
        ({"internal_key": "ram-gb", "name": "RAM", "data_type": "text"}, "internal_key"),
        ({"internal_key": "ram", "data_type": "text"}, "name"),
        ({"internal_key": "ram", "name": "RAM"}, "data_type"),
        ({"internal_key": "ram", "name": "RAM", "data_type": "datetime"}, "data_type"),
        ({"internal_key": "ram", "name": "RAM", "data_type": "select"}, "options"),
        ({"internal_key": "ram", "name": "RAM", "data_type": "select", "options": ["a", "A"]}, "options"),
        ({"internal_key": "ram", "name": "RAM", "data_type": "text", "options": ["a"]}, "options"),
        ({"internal_key": "ram", "name": "RAM", "data_type": "text", "required": "perhaps"}, "required"),
    ],
)
def test_attribute_bad_input_gets_the_standard_error(
    users: dict[str, Any], laptop: Category, payload: dict[str, Any], field: str
) -> None:
    response = call(client_as(users["sa"]), "POST", attrs_url(laptop), payload)
    assert response.status_code == 400, response.content
    assert response.json()["code"] == "validation_error"
    assert field in [e["field"] for e in response.json()["errors"]]
    assert Attribute.objects.count() == 0


def test_duplicate_attribute_key_in_a_category_is_a_conflict(users: dict[str, Any], laptop: Category) -> None:
    sa = client_as(users["sa"])
    payload = {"internal_key": "colour", "name": "Colour", "data_type": "text"}
    assert call(sa, "POST", attrs_url(laptop), payload).status_code == 201
    dup = call(sa, "POST", attrs_url(laptop), payload)
    assert dup.status_code == 409 and dup.json()["errors"][0]["field"] == "internal_key"
    other = factories.category("Accessory")
    assert call(sa, "POST", attrs_url(other), payload).status_code == 201  # same key, other category
    assert call(sa, "POST", attrs_url(Category(pk=99999)), payload).status_code == 404


def test_attribute_key_and_type_are_fixed_and_it_must_belong_to_the_category(
    users: dict[str, Any], laptop: Category
) -> None:
    sa = client_as(users["sa"])
    attribute = add(laptop, "colour", "text")
    url = attrs_url(laptop, f"{attribute.pk}/")
    assert call(sa, "PATCH", url, {"internal_key": "color"}).json()["errors"][0]["field"] == "internal_key"
    assert call(sa, "PATCH", url, {"data_type": "number"}).json()["errors"][0]["field"] == "data_type"
    assert call(sa, "PATCH", url, {}).status_code == 400
    assert call(sa, "PATCH", url, {"options": ["x"]}).status_code == 400  # text has no options
    other = factories.category("Accessory")
    assert call(sa, "PATCH", attrs_url(other, f"{attribute.pk}/"), {"name": "X"}).status_code == 404
    assert call(sa, "PATCH", attrs_url(laptop, "99999/"), {"name": "X"}).status_code == 404


@pytest.mark.parametrize("role", ALLOWED)
def test_reorder_attributes(users: dict[str, Any], laptop: Category, role: str) -> None:
    a, b, c = (add(laptop, key, "text", display_order=i) for i, key in enumerate(["a", "b", "c"], 1))
    client = client_as(users[role])
    url = attrs_url(laptop, "reorder/")
    done = call(client, "POST", url, {"ids": [c.pk, a.pk, b.pk]})
    assert done.status_code == 200 and [x["internal_key"] for x in done.json()] == ["c", "a", "b"]
    assert [x["internal_key"] for x in client.get(attrs_url(laptop)).json()] == ["c", "a", "b"]
    assert AuditEvent.objects.filter(action="attributes_reordered", actor_id=users[role].pk).count() == 1
    other = add(factories.category("Accessory"), "z", "text")
    for bad in ([a.pk], [a.pk, b.pk, other.pk], [a.pk, a.pk, b.pk, c.pk]):
        assert call(client, "POST", url, {"ids": bad}).status_code == 400, bad
    assert call(client, "POST", attrs_url(Category(pk=99999), "reorder/"), {"ids": [1]}).status_code == 404


def test_two_concurrent_creates_of_one_attribute_key_exactly_one_wins(
    transactional_db: None, users: dict[str, Any], laptop: Category
) -> None:
    barrier = Barrier(2)

    def create(_: int) -> str:
        try:
            barrier.wait()
            request = None  # the audit client meta tolerates no request
            svc.create_attribute(
                request,  # type: ignore[arg-type]
                users["sa"],
                laptop.pk,
                {"internal_key": "colour", "name": "C", "data_type": "text"},
            )
            return "ok"
        except ApiError as exc:
            return exc.code
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(create, [1, 2])) == ["conflict", "ok"]
    assert Attribute.objects.filter(category=laptop, internal_key="colour").count() == 1
    assert AuditEvent.objects.filter(action="attribute_created").count() == 1


# ---- item attribute values ------------------------------------------------------------------------------


def schema(category: Category) -> None:
    add(category, "label", "text")
    add(category, "cores", "number")
    add(category, "weight", "decimal")
    add(category, "backlit", "boolean")
    add(category, "storage", "select", options=["SSD", "HDD"])
    add(category, "ports", "multiselect", options=["USB-A", "USB-C", "HDMI"])


def create_item(client: Any, brand: Brand, attributes: Any, **over: Any) -> Any:
    return call(client, "POST", ITEMS, body(brand, dynamic_attributes=attributes, **over))


@pytest.mark.parametrize("role", ALLOWED)
def test_valid_values_are_stored_and_returned(
    users: dict[str, Any], laptop: Category, brand: Brand, role: str
) -> None:
    schema(laptop)
    values = {
        "label": " Office ",
        "cores": 8,
        "weight": 1.85,
        "backlit": False,
        "storage": "SSD",
        "ports": ["USB-C", "HDMI"],
    }
    response = create_item(client_as(users[role]), brand, values)
    assert response.status_code == 201, response.content
    stored = response.json()["dynamic_attributes"]
    assert stored == {**values, "label": "Office", "weight": "1.85"}
    assert Item.objects.get(pk=response.json()["id"]).dynamic_attributes == stored
    assert (
        client_as(users["fs"]).get(f"{ITEMS}{response.json()['id']}/").json()["dynamic_attributes"] == stored
    )


@pytest.mark.parametrize(
    "attributes, field",
    [
        ({"nope": 1}, "dynamic_attributes.nope"),
        ({"label": 5}, "dynamic_attributes.label"),
        ({"label": "x" * 201}, "dynamic_attributes.label"),
        ({"cores": "8"}, "dynamic_attributes.cores"),
        ({"cores": True}, "dynamic_attributes.cores"),
        ({"cores": 1.5}, "dynamic_attributes.cores"),
        ({"weight": "heavy"}, "dynamic_attributes.weight"),
        ({"weight": True}, "dynamic_attributes.weight"),
        ({"weight": "NaN"}, "dynamic_attributes.weight"),
        ({"backlit": "yes"}, "dynamic_attributes.backlit"),
        ({"storage": "Tape"}, "dynamic_attributes.storage"),
        ({"storage": ["SSD"]}, "dynamic_attributes.storage"),
        ({"ports": "USB-C"}, "dynamic_attributes.ports"),
        ({"ports": ["USB-C", "VGA"]}, "dynamic_attributes.ports"),
        ({"ports": ["USB-C", "USB-C"]}, "dynamic_attributes.ports"),
    ],
)
def test_bad_attribute_values_get_the_standard_error(
    users: dict[str, Any], laptop: Category, brand: Brand, attributes: dict[str, Any], field: str
) -> None:
    schema(laptop)
    response = create_item(client_as(users["sa"]), brand, attributes)
    assert response.status_code == 400, response.content
    assert response.json()["code"] == "validation_error"
    assert field in [e["field"] for e in response.json()["errors"]]
    assert Item.objects.count() == 0


def test_attributes_must_be_an_object_and_empty_values_are_dropped(
    users: dict[str, Any], laptop: Category, brand: Brand
) -> None:
    schema(laptop)
    sa = client_as(users["sa"])
    assert create_item(sa, brand, ["label"]).status_code == 400
    ok = create_item(sa, brand, {"label": "", "cores": None, "ports": [], "backlit": True})
    assert ok.status_code == 201 and ok.json()["dynamic_attributes"] == {"backlit": True}


def test_a_deactivated_attribute_cannot_be_set_but_its_stored_value_survives(
    users: dict[str, Any], laptop: Category, brand: Brand
) -> None:
    schema(laptop)
    sa = client_as(users["sa"])
    item = create_item(sa, brand, {"label": "Old", "cores": 4}).json()
    Attribute.objects.filter(category=laptop, internal_key="label").update(is_active=False)
    url = f"{ITEMS}{item['id']}/"
    assert call(sa, "PATCH", url, {"dynamic_attributes": {"label": "New"}}).status_code == 400
    assert create_item(sa, brand, {"label": "Fresh"}).status_code == 400
    kept = call(sa, "PATCH", url, {"dynamic_attributes": {"label": "Old", "cores": 6}})
    assert kept.status_code == 200 and kept.json()["dynamic_attributes"] == {"label": "Old", "cores": 6}
    assert call(sa, "PATCH", url, {"min_price": "1.00", "max_price": "2.00"}).json()[
        "dynamic_attributes"
    ] == {
        "label": "Old",
        "cores": 6,
    }


def test_inactive_category_cannot_be_chosen_for_a_new_item_but_existing_items_keep_it(
    users: dict[str, Any], laptop: Category, brand: Brand
) -> None:
    sa = client_as(users["sa"])
    item = call(sa, "POST", ITEMS, body(brand)).json()
    Category.objects.filter(pk=laptop.pk).update(is_active=False)
    refused = call(sa, "POST", ITEMS, body(brand))
    assert refused.status_code == 400 and refused.json()["errors"][0]["field"] == "category_id"
    assert (
        call(sa, "PATCH", f"{ITEMS}{item['id']}/", {"min_price": "1.00", "max_price": "2.00"}).status_code
        == 200
    )
    other = factories.category("Accessory")
    Category.objects.filter(pk=other.pk).update(is_active=False)
    moved = call(sa, "PATCH", f"{ITEMS}{item['id']}/", {"category_id": other.pk})
    assert moved.status_code == 400


def test_changing_category_drops_values_of_the_old_schema(
    users: dict[str, Any], laptop: Category, brand: Brand
) -> None:
    schema(laptop)
    other = factories.category("Accessory")
    add(other, "colour", "text")
    sa = client_as(users["sa"])
    item = create_item(sa, brand, {"label": "X"}).json()
    moved = call(sa, "PATCH", f"{ITEMS}{item['id']}/", {"category_id": other.pk})
    assert moved.status_code == 200 and moved.json()["dynamic_attributes"] == {}
    bad = call(
        sa,
        "PATCH",
        f"{ITEMS}{item['id']}/",
        {"category_id": laptop.pk, "dynamic_attributes": {"colour": "red"}},
    )
    assert bad.status_code == 400


def test_required_attributes_block_activation_only(
    users: dict[str, Any], laptop: Category, brand: Brand
) -> None:
    add(laptop, "label", "text", required=True)
    add(laptop, "colour", "text", required=True, is_active=False)  # inactive: never required
    sa = client_as(users["sa"])
    item = create_item(sa, brand, {})
    assert item.status_code == 201  # a draft may be incomplete
    Item.objects.filter(pk=item.json()["id"]).update(image="items/x.png")
    url = f"{ITEMS}{item.json()['id']}/status/"
    refused = call(sa, "POST", url, {"status": "active"})
    assert refused.status_code == 400 and "dynamic_attributes.label" in [
        e["field"] for e in refused.json()["errors"]
    ]
    assert "dynamic_attributes.colour" not in [e["field"] for e in refused.json()["errors"]]
    call(sa, "PATCH", f"{ITEMS}{item.json()['id']}/", {"dynamic_attributes": {"label": "ok"}})
    assert call(sa, "POST", url, {"status": "active"}).status_code == 200


def test_item_edit_audit_records_the_attribute_values(
    users: dict[str, Any], laptop: Category, brand: Brand
) -> None:
    schema(laptop)
    sa = client_as(users["sa"])
    item = create_item(sa, brand, {"cores": 4}).json()
    call(sa, "PATCH", f"{ITEMS}{item['id']}/", {"dynamic_attributes": {"cores": 8}})
    event = AuditEvent.objects.get(action="item_updated", target_ref=item["sku"])
    assert event.before_values["dynamic_attributes"] == {"cores": 4}  # type: ignore[index]
    assert event.after_values["dynamic_attributes"] == {"cores": 8}  # type: ignore[index]


def test_every_data_type_is_covered_by_the_validator(db: None) -> None:
    assert set(AttributeDataType.values) == {
        "text",
        "number",
        "decimal",
        "boolean",
        "select",
        "multiselect",
        "date",
    }
    category = factories.category("Laptop")
    schema(category)
    assert svc.validate_attribute_values(category, {"cores": 0, "weight": "0.50"}) == {
        "cores": 0,
        "weight": "0.50",
    }
    assert svc.missing_required(category, {}) == {}


def test_reorder_replay_with_the_same_key_returns_the_first_list(users: dict[str, Any]) -> None:
    """Regression: the idempotency replay used to crash (500) when the stored answer was a list."""
    client = client_as(users["sa"])
    for name in ("Laptop", "Laptop Part", "Accessory"):
        factories.category(name)
    ids = list(Category.objects.order_by("display_order").values_list("pk", flat=True))
    key = uuid.uuid4()
    first = call(client, "POST", f"{CATS}reorder/", {"ids": ids[::-1]}, key=key)
    again = call(client, "POST", f"{CATS}reorder/", {"ids": ids[::-1]}, key=key)
    assert first.status_code == again.status_code == 200
    assert again.json() == first.json() and [c["id"] for c in again.json()] == ids[::-1]
    assert AuditEvent.objects.filter(action="categories_reordered").count() == 1
    other = call(client, "POST", f"{CATS}reorder/", {"ids": ids}, key=key)
    assert other.status_code == 409 and other.json()["code"] == "idempotency_conflict"

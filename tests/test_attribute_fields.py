"""B12.3 (CR1): attribute fields unit, help text, searchable, show in list; the date type; generated keys."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

import pytest
from django.db import connection

from audit.models import AuditEvent
from inventory import category_services as svc
from inventory.models import Attribute, Brand, Category, Item
from tests import factories
from tests.api import call, client_as

CATS = "/api/v1/categories/"
ITEMS = "/api/v1/items/"


@pytest.fixture
def cat(db: None) -> Category:
    return factories.category("Gear")


def url(category: Category, tail: str = "") -> str:
    return f"{CATS}{category.pk}/attributes/{tail}"


# ---- generated internal key ----


@pytest.mark.parametrize(
    ("label", "key"),
    [
        ("Wheel Size", "wheel_size"),
        ("  Screen (in)  ", "screen_in"),
        ("Café size", "cafe_size"),
        ("3D print", "attr_3d_print"),
        ("***", "attr"),
        ("RAM / Memory -- GB", "ram_memory_gb"),
    ],
)
def test_key_is_generated_from_the_label(users: dict[str, Any], cat: Category, label: str, key: str) -> None:
    response = call(client_as(users["sa"]), "POST", url(cat), {"name": label, "data_type": "text"})
    assert response.status_code == 201, response.content
    assert response.json()["internal_key"] == key
    event = AuditEvent.objects.get(action="attribute_created")
    assert event.target_ref == f"gear.{key}"


def test_a_clash_gets_a_numbered_suffix_and_the_same_label_works_in_another_category(
    users: dict[str, Any], cat: Category
) -> None:
    sa = client_as(users["sa"])
    keys = [
        call(sa, "POST", url(cat), {"name": "Colour", "data_type": "text"}).json()["internal_key"]
        for _ in range(3)
    ]
    assert keys == ["colour", "colour_2", "colour_3"]
    other = factories.category("Other")
    again = call(sa, "POST", url(other), {"name": "Colour", "data_type": "text"})
    assert again.json()["internal_key"] == "colour"


def test_a_long_label_is_cut_to_the_key_limit_and_clashes_stay_inside_it(
    users: dict[str, Any], cat: Category
) -> None:
    sa = client_as(users["sa"])
    label = ("Very long label " * 10)[:100]
    first = call(sa, "POST", url(cat), {"name": label, "data_type": "text"}).json()["internal_key"]
    second = call(sa, "POST", url(cat), {"name": label, "data_type": "text"}).json()["internal_key"]
    assert len(first) <= 50 and len(second) <= 50 and first != second and second.endswith("_2")


def test_an_explicit_key_is_still_accepted_and_validated(users: dict[str, Any], cat: Category) -> None:
    sa = client_as(users["sa"])
    ok = call(sa, "POST", url(cat), {"internal_key": "my_key", "name": "Anything", "data_type": "text"})
    assert ok.status_code == 201 and ok.json()["internal_key"] == "my_key"
    bad = call(sa, "POST", url(cat), {"internal_key": "My Key", "name": "X", "data_type": "text"})
    assert bad.status_code == 400 and bad.json()["errors"][0]["field"] == "internal_key"
    dup = call(sa, "POST", url(cat), {"internal_key": "my_key", "name": "Y", "data_type": "text"})
    assert dup.status_code == 409


def test_a_name_is_still_required(users: dict[str, Any], cat: Category) -> None:
    sa = client_as(users["sa"])
    response = call(sa, "POST", url(cat), {"data_type": "text"})
    assert response.status_code == 400 and response.json()["errors"][0]["field"] == "name"
    assert Attribute.objects.count() == 0


def test_concurrent_creates_with_the_same_label_get_two_different_keys(
    transactional_db: None, users: dict[str, Any], cat: Category
) -> None:
    barrier = Barrier(2)

    def create(_: int) -> str:
        try:
            barrier.wait()
            request = None  # the audit client meta tolerates no request
            made = svc.create_attribute(
                request,  # type: ignore[arg-type]
                users["sa"],
                cat.pk,
                {"name": "Weight", "data_type": "decimal"},
            )
            return made.internal_key
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(create, [1, 2])) == ["weight", "weight_2"]


# ---- display fields ----


@pytest.mark.parametrize("role", ["sa", "wa"])
def test_unit_help_text_searchable_and_show_in_list_roundtrip(
    users: dict[str, Any], cat: Category, role: str
) -> None:
    client = client_as(users[role])
    made = call(
        client,
        "POST",
        url(cat),
        {
            "name": "Weight",
            "data_type": "decimal",
            "unit": " kg ",
            "help_text": "Without the box",
            "is_searchable": True,
            "show_in_list": True,
        },
    )
    assert made.status_code == 201, made.content
    body = made.json()
    assert (body["unit"], body["help_text"], body["is_searchable"], body["show_in_list"]) == (
        "kg",
        "Without the box",
        True,
        True,
    )
    listed = client.get(CATS).json()[0]["attributes"][0]
    assert listed["unit"] == "kg" and listed["is_searchable"] is True
    changed = call(
        client,
        "PATCH",
        url(cat, f"{body['id']}/"),
        {"unit": "g", "help_text": "", "is_searchable": False, "show_in_list": False},
    )
    assert changed.status_code == 200
    assert (changed.json()["unit"], changed.json()["help_text"]) == ("g", "")
    assert changed.json()["is_searchable"] is False and changed.json()["show_in_list"] is False
    event = AuditEvent.objects.filter(action="attribute_updated").get()
    assert event.before_values["unit"] == "kg" and event.after_values["unit"] == "g"  # type: ignore[index]
    assert event.before_values["is_searchable"] is True  # type: ignore[index]


def test_defaults_are_empty_and_off(users: dict[str, Any], cat: Category) -> None:
    made = call(client_as(users["sa"]), "POST", url(cat), {"name": "Plain", "data_type": "text"}).json()
    shown = (made["unit"], made["help_text"], made["is_searchable"], made["show_in_list"])
    assert shown == ("", "", False, False)


@pytest.mark.parametrize(
    ("over", "field"),
    [
        ({"unit": "x" * 21}, "unit"),
        ({"help_text": "x" * 201}, "help_text"),
        ({"is_searchable": "sometimes"}, "is_searchable"),
        ({"show_in_list": 7}, "show_in_list"),
    ],
)
def test_bad_display_fields_get_the_standard_error(
    users: dict[str, Any], cat: Category, over: dict[str, Any], field: str
) -> None:
    sa = client_as(users["sa"])
    response = call(sa, "POST", url(cat), {"name": "W", "data_type": "text", **over})
    assert response.status_code == 400 and field in [e["field"] for e in response.json()["errors"]]
    assert Attribute.objects.count() == 0
    existing = factories.attribute(cat, "w", "text")
    patched = call(sa, "PATCH", url(cat, f"{existing.pk}/"), over)
    assert patched.status_code == 400 and field in [e["field"] for e in patched.json()["errors"]]


@pytest.mark.parametrize("role", ["ba", "fs"])
def test_branch_roles_cannot_set_the_new_fields(users: dict[str, Any], cat: Category, role: str) -> None:
    client = client_as(users[role])
    attribute = factories.attribute(cat, "w", "text")
    new = {"name": "N", "data_type": "text", "unit": "kg", "is_searchable": True}
    assert call(client, "POST", url(cat), new).status_code == 403
    assert call(client, "PATCH", url(cat, f"{attribute.pk}/"), {"unit": "kg"}).status_code == 403
    attribute.refresh_from_db()
    assert attribute.unit == "" and Attribute.objects.count() == 1


def test_idempotent_create_with_a_generated_key_replays_once(users: dict[str, Any], cat: Category) -> None:
    sa, key = client_as(users["sa"]), uuid.uuid4()
    body = {"name": "Voltage", "data_type": "number"}
    first = call(sa, "POST", url(cat), body, key=key)
    again = call(sa, "POST", url(cat), body, key=key)
    assert first.status_code == again.status_code == 201 and first.json() == again.json()
    assert Attribute.objects.filter(category=cat).count() == 1


# ---- date type ----


@pytest.fixture
def dated(users: dict[str, Any], cat: Category) -> dict[str, Any]:
    made = call(client_as(users["sa"]), "POST", url(cat), {"name": "Released", "data_type": "date"})
    assert made.status_code == 201 and made.json()["data_type"] == "date" and made.json()["options"] == []
    return {"cat": cat, "brand": Brand.objects.create(name="B")}


def item(client: Any, ctx: dict[str, Any], value: Any) -> Any:
    return call(
        client,
        "POST",
        ITEMS,
        {
            "name": "Thing",
            "category_id": ctx["cat"].pk,
            "brand_id": ctx["brand"].pk,
            "dynamic_attributes": {"released": value},
        },
    )


@pytest.mark.parametrize("value", ["2026-11-30", "2024-02-29", " 2026-01-01 "])
def test_valid_iso_dates_are_stored_as_text(users: dict[str, Any], dated: dict[str, Any], value: str) -> None:
    response = item(client_as(users["sa"]), dated, value)
    assert response.status_code == 201, response.content
    assert response.json()["dynamic_attributes"]["released"] == value.strip()
    assert Item.objects.get().dynamic_attributes["released"] == value.strip()


BAD_DATES = [
    "30/11/2026",
    "2026-13-01",
    "2026-02-30",
    "2025-02-29",
    "20261130",
    "2026-11-30T10:00:00",
    20261130,
    True,
    ["2026-11-30"],
    "x",
]


@pytest.mark.parametrize("value", BAD_DATES)
def test_bad_dates_are_refused_on_the_attribute_field(
    users: dict[str, Any], dated: dict[str, Any], value: Any
) -> None:
    response = item(client_as(users["sa"]), dated, value)
    assert response.status_code == 400, response.content
    assert "dynamic_attributes.released" in [e["field"] for e in response.json()["errors"]]
    assert Item.objects.count() == 0


def test_a_required_date_blocks_activation_until_set(users: dict[str, Any], dated: dict[str, Any]) -> None:
    Attribute.objects.filter(internal_key="released").update(required=True)
    sa = client_as(users["sa"])
    plain = {"name": "T", "category_id": dated["cat"].pk, "brand_id": dated["brand"].pk}
    made = call(sa, "POST", ITEMS, plain)
    Item.objects.filter(pk=made.json()["id"]).update(image="items/x.png")
    status_url = f"{ITEMS}{made.json()['id']}/status/"
    blocked = call(sa, "POST", status_url, {"status": "active"})
    assert blocked.status_code == 400
    assert blocked.json()["errors"][0]["field"] == "dynamic_attributes.released"
    call(sa, "PATCH", f"{ITEMS}{made.json()['id']}/", {"dynamic_attributes": {"released": "2026-05-05"}})
    assert call(sa, "POST", status_url, {"status": "active"}).status_code == 200


def test_the_date_type_is_fixed_after_creation_and_has_no_options(
    users: dict[str, Any], cat: Category
) -> None:
    sa = client_as(users["sa"])
    bad = call(sa, "POST", url(cat), {"name": "D", "data_type": "date", "options": ["2026-01-01"]})
    assert bad.status_code == 400 and bad.json()["errors"][0]["field"] == "options"
    made = call(sa, "POST", url(cat), {"name": "D", "data_type": "date"}).json()
    changed = call(sa, "PATCH", url(cat, f"{made['id']}/"), {"data_type": "text"})
    assert changed.status_code == 400

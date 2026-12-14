"""B17.3 (CR11): a category is written with a name and its attributes only; the key is derived."""

from typing import Any

import pytest

from audit.models import AuditEvent
from inventory.models import Attribute, Category
from tests import factories
from tests.api import call, client_as

CATS = "/api/v1/categories/"


def test_create_takes_name_only_and_derives_the_key(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    made = call(sa, "POST", CATS, {"name": " Gaming Laptop "})
    assert made.status_code == 201, made.content
    assert made.json()["name"] == "Gaming Laptop" and made.json()["internal_key"] == "gaming-laptop"
    assert AuditEvent.objects.filter(action="category_created", target_ref="gaming-laptop").count() == 1


def test_a_key_sent_by_the_client_is_ignored(users: dict[str, Any]) -> None:
    made = call(client_as(users["sa"]), "POST", CATS, {"name": "Tablet", "internal_key": "zzz"})
    assert made.status_code == 201 and made.json()["internal_key"] == "tablet"
    assert not Category.objects.filter(internal_key="zzz").exists()


def test_derived_key_gets_a_suffix_when_taken_even_by_a_retired_name(users: dict[str, Any]) -> None:
    factories.category("Phone")
    sa = client_as(users["sa"])
    Category.objects.filter(internal_key="phone").update(name="Mobiles")  # key stays, name moves on
    again = call(sa, "POST", CATS, {"name": "Phone"})
    assert again.status_code == 201 and again.json()["internal_key"] == "phone-2"


def test_non_ascii_name_still_gets_a_valid_key(users: dict[str, Any]) -> None:
    made = call(client_as(users["sa"]), "POST", CATS, {"name": "123 ###"})
    assert made.status_code == 201
    assert made.json()["internal_key"].startswith("c")


def test_create_with_attributes_is_all_or_nothing(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    ok = call(
        sa,
        "POST",
        CATS,
        {
            "name": "Monitor",
            "attributes": [
                {"name": "Screen size", "data_type": "number", "unit": "in", "required": True},
                {"name": "Panel", "data_type": "select", "options": ["IPS", "VA"]},
            ],
        },
    )
    assert ok.status_code == 201, ok.content
    assert [a["internal_key"] for a in ok.json()["attributes"]] == ["name", "brand", "screen_size", "panel"]
    bad = call(
        sa,
        "POST",
        CATS,
        {
            "name": "Printer",
            "attributes": [{"name": "Ink", "data_type": "text"}, {"name": "X", "data_type": "nope"}],
        },
    )
    assert bad.status_code == 400
    assert not Category.objects.filter(name="Printer").exists()
    assert not Attribute.objects.filter(name="Ink").exists()


def test_duplicate_attribute_names_in_one_request_are_refused(users: dict[str, Any]) -> None:
    resp = call(
        client_as(users["sa"]),
        "POST",
        CATS,
        {
            "name": "Cable",
            "attributes": [{"name": "Length", "data_type": "text"}, {"name": "length", "data_type": "text"}],
        },
    )
    assert resp.status_code == 400 and not Category.objects.filter(name="Cable").exists()


@pytest.mark.parametrize(
    "payload, field", [({}, "name"), ({"name": "  "}, "name"), ({"name": "x" * 51}, "name")]
)
def test_bad_name_gets_the_standard_error(users: dict[str, Any], payload: dict[str, Any], field: str) -> None:
    resp = call(client_as(users["sa"]), "POST", CATS, payload)
    assert resp.status_code == 400 and field in [e["field"] for e in resp.json()["errors"]]


def test_only_sa_and_wa_may_create_and_the_key_cannot_be_patched(users: dict[str, Any]) -> None:
    for role in ("ba", "fs"):
        assert call(client_as(users[role]), "POST", CATS, {"name": "Nope"}).status_code == 403
    cat = factories.category("Laptop")
    sa = client_as(users["sa"])
    assert call(sa, "PATCH", f"{CATS}{cat.pk}/", {"internal_key": "other"}).status_code == 400
    cat.refresh_from_db()
    assert cat.internal_key == "laptop"
    renamed = call(sa, "PATCH", f"{CATS}{cat.pk}/", {"name": "Notebook"})
    assert renamed.json()["internal_key"] == "laptop" and renamed.json()["name"] == "Notebook"

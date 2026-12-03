"""B12.2 (CR1): a fresh database has no categories; names are unique in any letter case at the database."""

from typing import Any

import pytest
from django.db import IntegrityError, transaction

from inventory.models import Attribute, Category
from tests import factories
from tests.api import call, client_as


@pytest.mark.django_db
def test_a_fresh_database_has_no_categories_attributes_or_items() -> None:
    assert Category.objects.count() == 0 and Attribute.objects.count() == 0


@pytest.mark.parametrize("role", ["sa", "wa", "ba", "fs", "cw"])
def test_category_lists_are_empty_for_every_role_on_a_fresh_system(users: dict[str, Any], role: str) -> None:
    client = client_as(users[role])
    assert client.get("/api/v1/categories/").json() == []
    assert client.get("/api/v1/item-categories/").status_code == 404  # removed by B13.4


@pytest.mark.django_db
def test_category_name_is_unique_in_any_letter_case_in_the_database() -> None:
    factories.category("Laptop")
    for clash in ("laptop", "LAPTOP", "LaPtOp"):
        with pytest.raises(IntegrityError), transaction.atomic():
            Category.objects.create(internal_key=f"other-{clash}", name=clash)
    assert Category.objects.count() == 1
    assert Category.objects.create(internal_key="laptops", name="Laptops").pk  # a different name is fine


def test_the_api_still_answers_409_for_a_letter_case_clash(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    first = call(sa, "POST", "/api/v1/categories/", {"internal_key": "bikes", "name": "Bikes"})
    assert first.status_code == 201 and first.json()["display_order"] == 1
    clash = call(sa, "POST", "/api/v1/categories/", {"internal_key": "bikes-2", "name": "BIKES"})
    assert clash.status_code == 409 and clash.json()["errors"][0]["field"] == "name"
    renamed = call(sa, "POST", "/api/v1/categories/", {"internal_key": "cars", "name": "Cars"}).json()
    rename = call(sa, "PATCH", f"/api/v1/categories/{renamed['id']}/", {"name": "bikes"})
    assert rename.status_code == 409
    assert Category.objects.count() == 2

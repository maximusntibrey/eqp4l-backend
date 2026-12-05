"""B12.5 (CR1): the empty-state hint for the frontend, in /auth/me/ (and the login answer, same payload)."""

from typing import Any

import pytest
from rest_framework.test import APIClient

from inventory.models import Category
from tests import factories
from tests.api import client_as
from tests.conftest import login

ROLES = [("sa", True), ("wa", True), ("ba", False), ("fs", False), ("cw", False)]


@pytest.mark.parametrize(("role", "can_create"), ROLES)
def test_a_fresh_system_reports_no_category_and_who_may_create_one(
    users: dict[str, Any], role: str, can_create: bool
) -> None:
    me = client_as(users[role]).get("/api/v1/auth/me/").json()
    assert me["catalog"] == {"has_active_category": False, "can_create_categories": can_create}


@pytest.mark.parametrize(("role", "can_create"), ROLES)
def test_the_hint_flips_once_an_active_category_exists(
    users: dict[str, Any], role: str, can_create: bool
) -> None:
    category = factories.category("Bikes")
    client = client_as(users[role])
    assert client.get("/api/v1/auth/me/").json()["catalog"] == {
        "has_active_category": True,
        "can_create_categories": can_create,
    }
    Category.objects.filter(pk=category.pk).update(is_active=False)  # nothing can be chosen any more
    assert client.get("/api/v1/auth/me/").json()["catalog"]["has_active_category"] is False


def test_the_login_answer_carries_the_same_hint(users: dict[str, Any]) -> None:
    client = APIClient()
    response = login(client, users["wa"])
    assert response.status_code == 200
    assert response.json()["catalog"] == {"has_active_category": False, "can_create_categories": True}


def test_the_hint_holds_no_category_data(users: dict[str, Any]) -> None:
    factories.category("Secret Name")
    catalog = client_as(users["fs"]).get("/api/v1/auth/me/").json()["catalog"]
    assert set(catalog) == {"has_active_category", "can_create_categories"}


def test_an_anonymous_caller_gets_no_hint(api: APIClient) -> None:
    assert api.get("/api/v1/auth/me/").status_code in (401, 403)

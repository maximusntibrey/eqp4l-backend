"""B16.3 (NC-2): the Django admin login surface does not exist; /admin/ is a plain 404."""

import pytest
from rest_framework.test import APIClient

from tests.api import client_as


@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/admin/", "/admin/login/", "/admin/accounts/user/", "/admin"])
def test_admin_is_404_for_everyone(path: str, users: dict[str, object]) -> None:
    assert APIClient().get(path).status_code == 404
    assert client_as(users["sa"]).get(path).status_code == 404
    assert APIClient().post(path, {"username": "x", "password": "y"}).status_code == 404

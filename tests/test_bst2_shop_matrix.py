"""BST2.1 and BST2.2 (CR17): every `/shop/...` operation in the contract, for every kind of caller.

The staff matrix (tests/test_api_matrix.py) is for operations that need a staff role; the customer
operations sign in with a customer token, so they have this table. For each published operation: the
signed-in customer is served (2xx and a body that matches the published schema), an anonymous caller and a
staff session are refused (401) where a customer is needed, and the generated schema agrees with the
published one."""

import re
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import jsonschema  # type: ignore[import-untyped]
import pytest
import yaml
from django.core.management import call_command
from rest_framework.test import APIClient

from inventory.models import Item, ItemPrice, ItemStatus
from shop_accounts.models import ShopAddress
from shop_accounts.sms import FakeSmsAdapter
from tests import factories
from tests.api import client_as
from tests.test_api_matrix import SPEC, _inline
from tests.test_b6_sales import stock

pytestmark = pytest.mark.django_db
PREFIX = "/api/v1/shop/"
CONTRACT = Path(__file__).resolve().parent.parent / "docs" / "api" / "openapi.yaml"
PUBLIC = {
    ("POST", "/api/v1/shop/auth/request-code/"),
    ("POST", "/api/v1/shop/auth/verify-code/"),
    ("POST", "/api/v1/shop/guest-carts/"),
}
GUEST_OK = "guest"  # operations a guest cart token can also use


@pytest.fixture(autouse=True)
def _outbox() -> Iterator[None]:
    FakeSmsAdapter.outbox.clear()
    yield
    FakeSmsAdapter.outbox.clear()


class World:
    def __init__(self, locations: dict[str, Any]) -> None:
        self.locations = locations
        self.item = Item.objects.create(
            sku="MX-1",
            name="Matrix laptop",
            category=factories.category("Laptop"),
            status=ItemStatus.ACTIVE,
            show_on_website=True,
        )
        ItemPrice.objects.create(item=self.item, min_price=Decimal("700.00"), max_price=Decimal("1000.00"))
        stock(locations["a"], self.item, 5)
        client = APIClient()
        client.post(PREFIX + "auth/request-code/", {"phone": "0241234567"}, format="json")
        code = re.search(r"\b(\d{6})\b", FakeSmsAdapter.outbox[-1].text)
        assert code is not None
        signed = client.post(
            PREFIX + "auth/verify-code/",
            {"phone": "0241234567", "code": code.group(1), "name": "Ama"},
            format="json",
        ).json()
        self.token = signed["token"]
        self.member = APIClient()
        self.member.credentials(HTTP_AUTHORIZATION=f"Customer {self.token}")
        self.address = self.member.post(
            PREFIX + "me/addresses/",
            {"recipient_name": "Ama", "line1": "1 Road", "city": "Accra"},
            format="json",
        ).json()["id"]
        self.member.put(PREFIX + f"cart/lines/{self.item.pk}/", {"quantity": 1}, format="json")


Build = Callable[[World], tuple[str, str, Any]]  # (method, url, body)


def op(method: str, path: str, build: Build, *, ok: int = 200) -> tuple[tuple[str, str], Build, int]:
    return (method, path), build, ok


OPS = [
    op(
        "POST",
        "/api/v1/shop/auth/request-code/",
        lambda w: ("post", PREFIX + "auth/request-code/", {"phone": "0551112222"}),
        ok=202,
    ),
    op(
        "POST",
        "/api/v1/shop/auth/verify-code/",
        lambda w: ("post", PREFIX + "auth/verify-code/", {"phone": "0551112222", "code": "123456"}),
        ok=400,  # a wrong code: the documented refusal (the success path is tested in test_bst2_1_accounts)
    ),
    op("POST", "/api/v1/shop/auth/logout/", lambda w: ("post", PREFIX + "auth/logout/", {}), ok=204),
    op("GET", "/api/v1/shop/me/", lambda w: ("get", PREFIX + "me/", None)),
    op("PATCH", "/api/v1/shop/me/", lambda w: ("patch", PREFIX + "me/", {"name": "Ama K"})),
    op(
        "POST",
        "/api/v1/shop/me/delete/",
        lambda w: ("post", PREFIX + "me/delete/", {"confirm": "DELETE"}),
        ok=204,
    ),
    op("GET", "/api/v1/shop/me/export/", lambda w: ("get", PREFIX + "me/export/", None)),
    op("GET", "/api/v1/shop/me/addresses/", lambda w: ("get", PREFIX + "me/addresses/", None)),
    op(
        "POST",
        "/api/v1/shop/me/addresses/",
        lambda w: (
            "post",
            PREFIX + "me/addresses/",
            {"recipient_name": "B", "line1": "2 Road", "city": "Accra"},
        ),
        ok=201,
    ),
    op(
        "PATCH",
        "/api/v1/shop/me/addresses/{id}/",
        lambda w: ("patch", PREFIX + f"me/addresses/{w.address}/", {"city": "Kumasi"}),
    ),
    op(
        "DELETE",
        "/api/v1/shop/me/addresses/{id}/",
        lambda w: ("delete", PREFIX + f"me/addresses/{w.address}/", None),
        ok=204,
    ),
    op("POST", "/api/v1/shop/guest-carts/", lambda w: ("post", PREFIX + "guest-carts/", {}), ok=201),
    op("GET", "/api/v1/shop/cart/", lambda w: ("get", PREFIX + "cart/", None)),
    op(
        "PATCH",
        "/api/v1/shop/cart/",
        lambda w: ("patch", PREFIX + "cart/", {"pickup_branch_id": w.locations["a"].pk}),
    ),
    op("DELETE", "/api/v1/shop/cart/", lambda w: ("delete", PREFIX + "cart/", None)),
    op(
        "POST",
        "/api/v1/shop/cart/merge/",
        lambda w: ("post", PREFIX + "cart/merge/", {"guest_cart_token": ""}),
    ),
    op(
        "PUT",
        "/api/v1/shop/cart/lines/{item_id}/",
        lambda w: ("put", PREFIX + f"cart/lines/{w.item.pk}/", {"quantity": 2}),
    ),
    op(
        "DELETE",
        "/api/v1/shop/cart/lines/{item_id}/",
        lambda w: ("delete", PREFIX + f"cart/lines/{w.item.pk}/", None),
    ),
]
TABLE = {key: (build, ok) for key, build, ok in OPS}
GUEST_OPS = {
    ("GET", "/api/v1/shop/cart/"),
    ("PATCH", "/api/v1/shop/cart/"),
    ("DELETE", "/api/v1/shop/cart/"),
    ("PUT", "/api/v1/shop/cart/lines/{item_id}/"),
    ("DELETE", "/api/v1/shop/cart/lines/{item_id}/"),
}


def send(client: APIClient, method: str, url: str, body: Any) -> Any:
    if method == "get":
        return client.get(url)
    if method == "delete":
        return client.delete(url)
    return getattr(client, method)(url, body, format="json")


def test_the_table_covers_every_shop_operation_in_the_contract() -> None:
    spec_ops = {
        (m.upper(), p)
        for p, item in SPEC["paths"].items()
        if p.startswith(PREFIX)
        for m in item
        if m in ("get", "post", "put", "patch", "delete")
    }
    assert spec_ops == set(TABLE) and len(spec_ops) == 18


@pytest.mark.parametrize("key", [k for k, _, _ in OPS], ids=lambda k: f"{k[0]} {k[1]}")
def test_the_signed_in_customer_is_served_and_the_body_matches_the_published_schema(
    key: tuple[str, str], locations: dict[str, Any]
) -> None:
    build, ok = TABLE[key]
    world = World(locations)
    method, url, body = build(world)
    client = world.member if key not in PUBLIC else APIClient()
    r = send(client, method, url, body)
    assert r.status_code == ok, (key, r.status_code, r.content)
    codes = SPEC["paths"][key[1]][key[0].lower()]["responses"]
    assert str(r.status_code) in codes, (key, r.status_code)
    content = codes[str(r.status_code)].get("content", {})
    if "application/json" in content and r.content:
        jsonschema.validate(r.json(), _inline(content["application/json"]["schema"]))


@pytest.mark.parametrize("key", [k for k, _, _ in OPS if k not in PUBLIC], ids=lambda k: f"{k[0]} {k[1]}")
def test_anonymous_and_staff_callers_are_refused(
    key: tuple[str, str], locations: dict[str, Any], users: dict[str, Any]
) -> None:
    build, _ = TABLE[key]
    world = World(locations)
    method, url, body = build(world)
    assert send(APIClient(), method, url, body).status_code == 401, key
    staff = client_as(users["sa"])
    expected = 401
    r = send(staff, method, url, body)
    assert r.status_code == expected, (key, r.status_code)
    assert r.json()["code"] in ("not_authenticated", "authentication_failed", "unauthorized")


@pytest.mark.parametrize("key", sorted(GUEST_OPS), ids=lambda k: f"{k[0]} {k[1]}")
def test_a_guest_cart_token_opens_the_cart_operations(
    key: tuple[str, str], locations: dict[str, Any]
) -> None:
    build, ok = TABLE[key]
    world = World(locations)
    created = APIClient().post(PREFIX + "guest-carts/", {}, format="json").json()
    guest = APIClient()
    guest.credentials(HTTP_X_GUEST_CART=created["token"])
    guest.put(PREFIX + f"cart/lines/{world.item.pk}/", {"quantity": 1}, format="json")
    method, url, body = build(world)
    assert send(guest, method, url, body).status_code == ok


def test_the_customers_data_endpoints_never_accept_a_guest_token(locations: dict[str, Any]) -> None:
    world = World(locations)
    created = APIClient().post(PREFIX + "guest-carts/", {}, format="json").json()
    guest = APIClient()
    guest.credentials(HTTP_X_GUEST_CART=created["token"])
    for path in ("me/", "me/addresses/", "me/export/"):
        assert guest.get(PREFIX + path).status_code == 401, path
    assert guest.post(PREFIX + "cart/merge/", {"guest_cart_token": ""}, format="json").status_code == 401
    assert world.member.get(PREFIX + "me/").status_code == 200


def test_an_address_is_never_returned_to_another_customer(locations: dict[str, Any]) -> None:
    world = World(locations)
    other = APIClient()
    other.post(PREFIX + "auth/request-code/", {"phone": "0551112222"}, format="json")
    code = re.search(r"\b(\d{6})\b", FakeSmsAdapter.outbox[-1].text)
    assert code is not None
    token = other.post(
        PREFIX + "auth/verify-code/",
        {"phone": "0551112222", "code": code.group(1), "name": "Kofi"},
        format="json",
    ).json()["token"]
    other.credentials(HTTP_AUTHORIZATION=f"Customer {token}")
    assert other.get(PREFIX + "me/addresses/").json() == []
    assert ShopAddress.objects.filter(pk=world.address).exists()
    assert (
        other.patch(PREFIX + f"me/addresses/{world.address}/", {"city": "X"}, format="json").status_code
        == 404
    )


def test_the_generated_schema_matches_the_published_contract_for_every_shop_operation(tmp_path: Path) -> None:
    out = tmp_path / "schema.yaml"
    call_command("spectacular", file=str(out))
    generated = yaml.safe_load(out.read_text(encoding="utf-8"))
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))

    def ops(spec: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
        return {
            (p, m): o
            for p, i in spec["paths"].items()
            if p.startswith(PREFIX)
            for m, o in i.items()
            if m in ("get", "post", "put", "patch", "delete")
        }

    gen, ref = ops(generated), ops(contract)
    assert set(gen) == set(ref) and len(ref) == 18
    for key, published in ref.items():
        assert gen[key]["operationId"] == published["operationId"], key
        assert set(gen[key]["responses"]) <= set(published["responses"]), key
        if "requestBody" in published:
            assert "requestBody" in gen[key], key


def test_the_contract_publishes_the_customer_security_scheme() -> None:
    scheme = SPEC["components"]["securitySchemes"]["shopCustomerAuth"]
    assert scheme["in"] == "header" and scheme["name"] == "Authorization"
    for path, item in SPEC["paths"].items():
        if not path.startswith(PREFIX):
            continue
        for method, operation in item.items():
            if method in ("get", "post", "put", "patch", "delete"):
                security = operation.get("security")
                assert security is not None, (path, method)

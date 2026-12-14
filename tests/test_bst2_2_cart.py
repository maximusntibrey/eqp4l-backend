"""BST2.2 (CR17): the server-side cart, re-validated for price and stock, and the guest cart merge.

Written from docs/STOREFRONT_PLAN.md sections 4 (principles 2 to 4), 5.4 and 8 and the build defaults in
tasks.md OQ-BST2-3 (at most 20 lines, 1 to 10 of an item), not from the code under test."""

import re
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditEvent
from branches.models import Location, LocationKind
from inventory.models import BranchPrice, Item, ItemPrice, ItemStatus, StockBalance
from shop_accounts.models import ShopCart, ShopCartLine, ShopCustomer
from shop_accounts.sms import FakeSmsAdapter
from tests import factories
from tests.test_b6_sales import stock

pytestmark = pytest.mark.django_db
BASE = "/api/v1/shop/"


@pytest.fixture(autouse=True)
def _outbox() -> Iterator[None]:
    FakeSmsAdapter.outbox.clear()
    yield
    FakeSmsAdapter.outbox.clear()


def item(sku: str, *, web: bool = True, max_price: str = "1000.00", status: str = ItemStatus.ACTIVE) -> Item:
    made = Item.objects.create(
        sku=sku,
        name=f"Laptop {sku}",
        category=factories.category("Laptop"),
        status=status,
        show_on_website=web,
    )
    ItemPrice.objects.create(item=made, min_price=Decimal("700.00"), max_price=Decimal(max_price))
    return made


def sign_in(phone: str = "0241234567", **extra: Any) -> dict[str, Any]:
    client = APIClient()
    assert client.post(BASE + "auth/request-code/", {"phone": phone}, format="json").status_code == 202
    code = re.search(r"\b(\d{6})\b", FakeSmsAdapter.outbox[-1].text)
    assert code is not None
    r = client.post(
        BASE + "auth/verify-code/",
        {"phone": phone, "code": code.group(1), "name": "Ama", **extra},
        format="json",
    )
    assert r.status_code == 200, r.content
    body: dict[str, Any] = r.json()
    return body


def member(phone: str = "0241234567") -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Customer {sign_in(phone)['token']}")
    return client


def member_header(phone: str = "0241234567") -> tuple[APIClient, str]:
    """A signed-in client and its Authorization header value (to build more clients for the same customer)."""
    header = f"Customer {sign_in(phone)['token']}"
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=header)
    return client, header


def guest() -> tuple[APIClient, str]:
    created = APIClient().post(BASE + "guest-carts/", {}, format="json")
    assert created.status_code == 201
    token = created.json()["token"]
    client = APIClient()
    client.credentials(HTTP_X_GUEST_CART=token)
    return client, token


def put(client: APIClient, item_id: int, quantity: int) -> Any:
    return client.put(BASE + f"cart/lines/{item_id}/", {"quantity": quantity}, format="json")


def pickup(client: APIClient, branch: Location | None) -> Any:
    return client.patch(BASE + "cart/", {"pickup_branch_id": branch.pk if branch else None}, format="json")


@pytest.fixture
def shop(locations: dict[str, Any]) -> dict[str, Any]:
    a, b = item("CART-A"), item("CART-B", max_price="2500.00")
    stock(locations["a"], a, 10)
    stock(locations["a"], b, 2)
    stock(locations["b"], a, 1)
    return {"a": a, "b": b, "loc": locations}


# ---- the cart and its re-validation ---------------------------------------------------------------------


def test_an_empty_cart_is_shown_without_creating_one() -> None:
    client = member()
    body = client.get(BASE + "cart/").json()
    assert body["lines"] == [] and body["subtotal"] == "0.00" and body["can_checkout"] is False
    assert body["issues"] == ["cart_empty", "pickup_branch_required"] and body["pickup_branch"] is None
    assert not ShopCart.objects.exists()


def test_a_customer_builds_a_cart_and_sees_live_prices_and_states(shop: dict[str, Any]) -> None:
    client = member()
    assert put(client, shop["a"].pk, 2).status_code == 200
    body = put(client, shop["b"].pk, 1).json()
    assert [(row["sku"], row["quantity"], row["unit_price"], row["line_total"]) for row in body["lines"]] == [
        ("CART-A", 2, "1000.00", "2000.00"),
        ("CART-B", 1, "2500.00", "2500.00"),
    ]
    assert body["subtotal"] == "4500.00" and body["currency"] == "GHS" and body["line_count"] == 2
    # no branch yet: the best state over the branches, and checkout is not possible
    assert body["pickup_branch"] is None and body["can_checkout"] is False
    assert "pickup_branch_required" in body["issues"]
    done = pickup(client, shop["loc"]["a"]).json()
    assert done["pickup_branch"] == {"id": shop["loc"]["a"].pk, "name": "Branch A"}
    assert done["can_checkout"] is True and done["issues"] == []
    assert {row["sku"]: row["availability"] for row in done["lines"]} == {
        "CART-A": "in_stock",
        "CART-B": "few",
    }


def test_quantity_limits_and_unknown_items(shop: dict[str, Any]) -> None:
    client = member()
    for quantity in (0, -1, 11, 1000):
        r = put(client, shop["a"].pk, quantity)
        assert r.status_code == 400 and r.json()["errors"][0]["field"] == "quantity", quantity
    assert (
        client.put(BASE + f"cart/lines/{shop['a'].pk}/", {"quantity": "x"}, format="json").status_code == 400
    )
    assert client.put(BASE + f"cart/lines/{shop['a'].pk}/", {}, format="json").status_code == 400
    assert put(client, 999999, 1).status_code == 404
    assert put(client, shop["a"].pk, 10).status_code == 200
    assert not ShopCartLine.objects.filter(quantity__gt=10).exists()


@pytest.mark.parametrize("case", ["not_on_website", "draft", "no_price", "discontinued"])
def test_an_item_that_is_not_public_cannot_be_added(case: str, shop: dict[str, Any]) -> None:
    hidden = item(
        f"HID-{case}", web=case != "not_on_website", status="draft" if case == "draft" else "active"
    )
    if case == "no_price":
        ItemPrice.objects.filter(item=hidden).delete()
    if case == "discontinued":
        Item.objects.filter(pk=hidden.pk).update(status="discontinued")
    r = put(member(), hidden.pk, 1)
    assert r.status_code == 404 and r.json()["code"] == "not_found"


def test_the_same_item_is_one_line(shop: dict[str, Any]) -> None:
    client = member()
    put(client, shop["a"].pk, 2)
    body = put(client, shop["a"].pk, 5).json()
    assert [(r["sku"], r["quantity"]) for r in body["lines"]] == [("CART-A", 5)]
    assert ShopCartLine.objects.count() == 1


def test_remove_one_line_and_clear_the_cart(shop: dict[str, Any]) -> None:
    client = member()
    put(client, shop["a"].pk, 1)
    put(client, shop["b"].pk, 1)
    pickup(client, shop["loc"]["a"])
    after = client.delete(BASE + f"cart/lines/{shop['a'].pk}/")
    assert after.status_code == 200 and [r["sku"] for r in after.json()["lines"]] == ["CART-B"]
    assert client.delete(BASE + f"cart/lines/{shop['a'].pk}/").status_code == 200  # removing twice is fine
    cleared = client.delete(BASE + "cart/").json()
    assert cleared["lines"] == [] and cleared["pickup_branch"] is None
    assert not ShopCartLine.objects.exists()


def test_the_price_is_the_maximum_at_the_pickup_branch_and_never_the_minimum_or_cost(
    shop: dict[str, Any],
) -> None:
    BranchPrice.objects.create(
        item=shop["a"],
        location=shop["loc"]["b"],
        min_price=Decimal("900.00"),
        max_price=Decimal("1150.00"),
        reason="Branch B costs more",
    )
    client = member()
    put(client, shop["a"].pk, 1)
    at_a = pickup(client, shop["loc"]["a"]).json()["lines"][0]["unit_price"]
    at_b = pickup(client, shop["loc"]["b"]).json()["lines"][0]["unit_price"]
    assert (at_a, at_b) == ("1000.00", "1150.00")
    raw = client.get(BASE + "cart/").content.decode().lower()
    for secret in ("700.00", "900.00", "min_price", "cost", "reorder", "on_hand", "reserved"):
        assert secret not in raw, secret


def test_a_price_change_shows_on_the_next_read(shop: dict[str, Any]) -> None:
    client = member()
    put(client, shop["a"].pk, 2)
    pickup(client, shop["loc"]["a"])
    ItemPrice.objects.filter(item=shop["a"]).update(max_price=Decimal("1200.00"))
    body = client.get(BASE + "cart/").json()
    assert body["lines"][0]["unit_price"] == "1200.00" and body["subtotal"] == "2400.00"


def test_stock_is_rechecked_at_the_pickup_branch_without_showing_a_number(shop: dict[str, Any]) -> None:
    client = member()
    put(client, shop["b"].pk, 2)
    body = pickup(client, shop["loc"]["a"]).json()
    assert body["can_checkout"] is True
    StockBalance.objects.filter(item=shop["b"], location=shop["loc"]["a"]).update(reserved=1)  # one left
    row = client.get(BASE + "cart/").json()
    assert row["lines"][0]["issues"] == ["quantity_unavailable"] and row["can_checkout"] is False
    assert row["subtotal"] == "0.00"  # a line that cannot be bought is not in the total
    StockBalance.objects.filter(item=shop["b"], location=shop["loc"]["a"]).update(reserved=2)
    gone = client.get(BASE + "cart/").json()
    assert (
        gone["lines"][0]["issues"] == ["out_of_stock"] and gone["lines"][0]["availability"] == "out_of_stock"
    )
    # the other branch has none of it at all
    other = pickup(client, shop["loc"]["b"]).json()
    assert other["lines"][0]["issues"] == ["out_of_stock"]


def test_an_item_unpublished_after_it_was_added_is_flagged_not_bought(shop: dict[str, Any]) -> None:
    client = member()
    put(client, shop["a"].pk, 1)
    put(client, shop["b"].pk, 1)
    pickup(client, shop["loc"]["a"])
    Item.objects.filter(pk=shop["a"].pk).update(show_on_website=False)
    body = client.get(BASE + "cart/").json()
    flagged = {r["sku"]: r for r in body["lines"]}
    assert flagged["CART-A"]["issues"] == ["unavailable"] and flagged["CART-A"]["unit_price"] is None
    assert flagged["CART-A"]["availability"] is None and body["subtotal"] == "2500.00"
    assert body["can_checkout"] is False
    client.delete(BASE + f"cart/lines/{shop['a'].pk}/")
    assert client.get(BASE + "cart/").json()["can_checkout"] is True


def test_an_item_whose_price_was_removed_is_flagged(shop: dict[str, Any]) -> None:
    client = member()
    put(client, shop["a"].pk, 1)
    ItemPrice.objects.filter(item=shop["a"]).delete()
    assert client.get(BASE + "cart/").json()["lines"][0]["issues"] == ["unavailable"]


def test_reserved_stock_for_other_customers_is_not_available(shop: dict[str, Any]) -> None:
    client = member()
    put(client, shop["a"].pk, 10)
    pickup(client, shop["loc"]["a"])
    assert client.get(BASE + "cart/").json()["can_checkout"] is True
    StockBalance.objects.filter(item=shop["a"], location=shop["loc"]["a"]).update(reserved=1)
    assert client.get(BASE + "cart/").json()["lines"][0]["issues"] == ["quantity_unavailable"]


@pytest.mark.parametrize("branch", ["warehouse", "inactive", "missing"])
def test_the_pickup_branch_must_be_an_active_branch(branch: str, shop: dict[str, Any]) -> None:
    client = member()
    if branch == "warehouse":
        target = shop["loc"]["wh"].pk
    elif branch == "inactive":
        shop["loc"]["b"].is_active = False
        shop["loc"]["b"].save()
        target = shop["loc"]["b"].pk
    else:
        target = 99999
    r = client.patch(BASE + "cart/", {"pickup_branch_id": target}, format="json")
    assert r.status_code == 400 and r.json()["errors"][0]["field"] == "pickup_branch_id"
    assert client.patch(BASE + "cart/", {}, format="json").status_code == 400


def test_a_branch_closed_after_it_was_chosen_must_be_chosen_again(shop: dict[str, Any]) -> None:
    client = member()
    put(client, shop["a"].pk, 1)
    pickup(client, shop["loc"]["b"])
    Location.objects.filter(pk=shop["loc"]["b"].pk).update(is_active=False)
    body = client.get(BASE + "cart/").json()
    assert body["pickup_branch"] is None and "pickup_branch_required" in body["issues"]


def test_a_cart_holds_at_most_twenty_different_items() -> None:
    client = member()
    items = [item(f"BULK-{n:02d}") for n in range(21)]
    for made in items[:20]:
        assert put(client, made.pk, 1).status_code == 200
    r = put(client, items[20].pk, 1)
    assert r.status_code == 409 and r.json()["code"] == "cart_full"
    assert put(client, items[0].pk, 3).status_code == 200  # changing a line in a full cart is allowed
    assert ShopCartLine.objects.count() == 20


# ---- who can reach which cart ----------------------------------------------------------------------------


def test_the_cart_needs_a_customer_or_a_guest_token() -> None:
    anon = APIClient()
    assert anon.get(BASE + "cart/").status_code == 401
    assert anon.put(BASE + "cart/lines/1/", {"quantity": 1}, format="json").status_code == 401
    assert anon.patch(BASE + "cart/", {"pickup_branch_id": None}, format="json").status_code == 401
    assert anon.delete(BASE + "cart/").status_code == 401
    assert anon.post(BASE + "cart/merge/", {"guest_cart_token": ""}, format="json").status_code == 401
    bad = APIClient()
    bad.credentials(HTTP_X_GUEST_CART="not-a-real-token")
    assert bad.get(BASE + "cart/").status_code == 404
    assert put(bad, 1, 1).status_code == 404


def test_a_bad_customer_token_is_refused_even_with_a_guest_token(shop: dict[str, Any]) -> None:
    _, token = guest()
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION="Customer nonsense", HTTP_X_GUEST_CART=token)
    assert client.get(BASE + "cart/").status_code == 401


def test_customers_never_see_each_others_carts(shop: dict[str, Any]) -> None:
    a, b = member("0241234567"), member("0551112222")
    put(a, shop["a"].pk, 3)
    assert b.get(BASE + "cart/").json()["lines"] == []
    put(b, shop["b"].pk, 1)
    assert [r["sku"] for r in a.get(BASE + "cart/").json()["lines"]] == ["CART-A"]


def test_a_staff_session_cannot_use_the_cart(users: dict[str, Any]) -> None:
    from tests.api import client_as

    assert client_as(users["sa"]).get(BASE + "cart/").status_code == 401


# ---- guest cart --------------------------------------------------------------------------------------------


def test_a_guest_cart_works_without_signing_in_and_stores_only_a_hash(shop: dict[str, Any]) -> None:
    client, token = guest()
    assert put(client, shop["a"].pk, 2).status_code == 200
    pickup(client, shop["loc"]["a"])
    body = client.get(BASE + "cart/").json()
    assert body["lines"][0]["quantity"] == 2 and body["can_checkout"] is True
    row = ShopCart.objects.get()
    assert row.customer_id is None and row.guest_token_hash and token not in row.guest_token_hash


def test_creating_guest_carts_is_throttled(settings: Any) -> None:
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "shop_guest_cart": "3/hour"}
    codes = [APIClient().post(BASE + "guest-carts/", {}, format="json").status_code for _ in range(4)]
    assert codes == [201, 201, 201, 429]


def test_the_account_throttle_applies_to_cart_calls(settings: Any, shop: dict[str, Any]) -> None:
    settings.THROTTLE_RATES = {**settings.THROTTLE_RATES, "shop_account": "5/min"}
    client = member()
    codes = [client.get(BASE + "cart/").status_code for _ in range(6)]
    assert codes == [200] * 5 + [429]


# ---- merge at sign-in --------------------------------------------------------------------------------


def test_signing_in_with_a_guest_cart_merges_it(shop: dict[str, Any]) -> None:
    g, token = guest()
    put(g, shop["a"].pk, 2)
    put(g, shop["b"].pk, 1)
    pickup(g, shop["loc"]["a"])
    signed = sign_in(guest_cart_token=token)
    cart = signed["cart"]
    assert [(r["sku"], r["quantity"]) for r in cart["lines"]] == [("CART-A", 2), ("CART-B", 1)]
    assert cart["pickup_branch"]["name"] == "Branch A"
    assert not ShopCart.objects.filter(customer__isnull=True).exists()  # the guest cart is gone
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Customer {signed['token']}")
    assert client.get(BASE + "cart/").json()["line_count"] == 2
    assert g.get(BASE + "cart/").status_code == 404  # the old guest token no longer opens anything


def test_merging_adds_quantities_up_to_the_limit_and_keeps_the_customers_branch(shop: dict[str, Any]) -> None:
    mine = member()
    put(mine, shop["a"].pk, 7)
    pickup(mine, shop["loc"]["b"])
    g, token = guest()
    put(g, shop["a"].pk, 6)
    put(g, shop["b"].pk, 1)
    pickup(g, shop["loc"]["a"])
    merged = mine.post(BASE + "cart/merge/", {"guest_cart_token": token}, format="json").json()
    assert {r["sku"]: r["quantity"] for r in merged["lines"]} == {"CART-A": 10, "CART-B": 1}
    assert merged["pickup_branch"]["name"] == "Branch B"


def test_the_guest_branch_is_used_when_the_customer_has_none(shop: dict[str, Any]) -> None:
    mine = member()
    g, token = guest()
    put(g, shop["a"].pk, 1)
    pickup(g, shop["loc"]["a"])
    merged = mine.post(BASE + "cart/merge/", {"guest_cart_token": token}, format="json").json()
    assert merged["pickup_branch"]["name"] == "Branch A"


def test_merging_twice_or_with_an_unknown_token_changes_nothing(shop: dict[str, Any]) -> None:
    mine = member()
    put(mine, shop["b"].pk, 1)
    g, token = guest()
    put(g, shop["a"].pk, 4)
    first = mine.post(BASE + "cart/merge/", {"guest_cart_token": token}, format="json")
    again = mine.post(BASE + "cart/merge/", {"guest_cart_token": token}, format="json")
    nonsense = mine.post(BASE + "cart/merge/", {"guest_cart_token": "does-not-exist"}, format="json")
    blank = mine.post(BASE + "cart/merge/", {"guest_cart_token": ""}, format="json")
    assert first.status_code == again.status_code == nonsense.status_code == blank.status_code == 200
    assert again.json() == nonsense.json() == blank.json() == first.json()
    assert {r["sku"]: r["quantity"] for r in first.json()["lines"]} == {"CART-A": 4, "CART-B": 1}


def test_a_merge_never_pushes_a_cart_past_twenty_lines() -> None:
    mine = member()
    items = [item(f"FULL-{n:02d}") for n in range(25)]
    for made in items[:19]:
        put(mine, made.pk, 1)
    g, token = guest()
    for made in items[19:25]:
        put(g, made.pk, 1)
    merged = mine.post(BASE + "cart/merge/", {"guest_cart_token": token}, format="json").json()
    assert merged["line_count"] == 20
    assert ShopCartLine.objects.filter(cart__customer__isnull=False).count() == 20


def test_a_wrong_guest_token_at_sign_in_does_not_fail_the_sign_in(shop: dict[str, Any]) -> None:
    signed = sign_in(guest_cart_token="made-up")
    assert signed["cart"]["lines"] == [] and signed["token"]


# ---- account deletion, export, purge -----------------------------------------------------------------------


def test_the_export_shows_the_cart_and_deletion_removes_it(shop: dict[str, Any]) -> None:
    client = member()
    put(client, shop["a"].pk, 2)
    pickup(client, shop["loc"]["a"])
    data = client.get(BASE + "me/export/").json()
    assert data["cart"] == {"pickup_branch": "Branch A", "lines": [{"sku": "CART-A", "quantity": 2}]}
    assert client.post(BASE + "me/delete/", {"confirm": "DELETE"}, format="json").status_code == 204
    assert not ShopCart.objects.exists() and not ShopCartLine.objects.exists()


def test_stale_guest_carts_are_purged_with_the_unverified_accounts(shop: dict[str, Any]) -> None:
    old, old_token = guest()
    fresh, fresh_token = guest()
    put(old, shop["a"].pk, 1)
    mine = member()
    put(mine, shop["a"].pk, 1)
    from shop_accounts.auth import hash_token

    ShopCart.objects.filter(guest_token_hash=hash_token(old_token)).update(
        updated_at=timezone.now() - timedelta(days=31)
    )
    ShopCart.objects.filter(customer__isnull=False).update(updated_at=timezone.now() - timedelta(days=400))
    out = StringIO()
    call_command("purge_unverified_shop_accounts", "--dry-run", stdout=out)
    assert "would delete 1 stale guest cart" in out.getvalue() and ShopCart.objects.count() == 3
    call_command("purge_unverified_shop_accounts", stdout=out)
    assert ShopCart.objects.count() == 2  # a signed-in customer's cart is never purged by age
    assert old.get(BASE + "cart/").status_code == 404 and fresh.get(BASE + "cart/").status_code == 200
    assert fresh_token and ShopCustomer.objects.filter(phone_verified_at__isnull=False).count() == 1


def test_cart_endpoints_write_no_audit_rows_with_personal_data(shop: dict[str, Any]) -> None:
    client = member()
    put(client, shop["a"].pk, 1)
    assert not AuditEvent.objects.filter(action__startswith="shop_cart").exists()


# ---- concurrency -------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_adds_of_the_same_new_item_make_one_line() -> None:
    made = item("RACE-1")
    _, token = member_header()
    barrier = threading.Barrier(2)

    def run(quantity: int) -> int:
        try:
            c = APIClient()
            c.credentials(HTTP_AUTHORIZATION=token)
            barrier.wait(timeout=10)
            return int(put(c, made.pk, quantity).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(run, [2, 3]))
    assert results == [200, 200]
    assert ShopCartLine.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_adds_racing_for_the_last_line_slot_let_exactly_one_in() -> None:
    items = [item(f"SLOT-{n:02d}") for n in range(21)]
    client, token = member_header()
    for made in items[:19]:
        put(client, made.pk, 1)
    barrier = threading.Barrier(2)

    def run(made: Item) -> int:
        try:
            c = APIClient()
            c.credentials(HTTP_AUTHORIZATION=token)
            barrier.wait(timeout=10)
            return int(put(c, made.pk, 1).status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        results = sorted(pool.map(run, items[19:21]))
    assert results == [200, 409]
    assert ShopCartLine.objects.count() == 20


@pytest.mark.django_db(transaction=True)
def test_two_merges_of_one_guest_cart_add_it_once() -> None:
    made = item("RACE-2")
    _, token = member_header()
    g, guest_token = guest()
    put(g, made.pk, 4)
    barrier = threading.Barrier(2)

    def run(_: int) -> int:
        try:
            c = APIClient()
            c.credentials(HTTP_AUTHORIZATION=token)
            barrier.wait(timeout=10)
            r = c.post(BASE + "cart/merge/", {"guest_cart_token": guest_token}, format="json")
            return int(r.status_code)
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(run, [1, 2])) == [200, 200]
    assert ShopCartLine.objects.get().quantity == 4


def test_money_in_the_cart_is_exact_decimal(shop: dict[str, Any]) -> None:
    ItemPrice.objects.filter(item=shop["a"]).update(min_price=Decimal("100.00"), max_price=Decimal("333.33"))
    client = member()
    body = put(client, shop["a"].pk, 3).json()
    assert body["lines"][0]["line_total"] == "999.99" and body["subtotal"] == "999.99"
    pickup(client, shop["loc"]["a"])
    assert client.get(BASE + "cart/").json()["subtotal"] == "999.99"
    assert Decimal(client.get(BASE + "cart/").json()["subtotal"]) == Decimal("333.33") * 3


def test_a_warehouse_only_item_is_out_of_stock_at_every_branch(
    shop: dict[str, Any], locations: dict[str, Any]
) -> None:
    only_wh = item("WH-ONLY")
    stock(locations["wh"], only_wh, 50)
    client = member()
    put(client, only_wh.pk, 1)
    assert pickup(client, locations["a"]).json()["lines"][0]["issues"] == ["out_of_stock"]
    assert Location.objects.filter(kind=LocationKind.WAREHOUSE).exists()

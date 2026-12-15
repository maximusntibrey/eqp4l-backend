"""BST1.2 (CR17): publish-online flag and fields, the public catalogue, hashed API keys, limits, caching."""

import uuid
from decimal import Decimal
from typing import Any

import pytest
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from audit.models import AuditEvent
from inventory.models import BranchPrice, Item, ItemPrice, ItemStatus, StockBalance
from shop import availability
from shop.apikeys import hash_key
from shop.models import ApiKey, ItemOnline
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock

pytestmark = pytest.mark.django_db
ITEMS = "/api/v1/public/items/"
KEYS = "/api/v1/api-keys/"
ONLINE = "/api/v1/online-items/"


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()


def make_item(sku: str, *, status: str = ItemStatus.ACTIVE, price: bool = True, web: bool = False) -> Item:
    item = Item.objects.create(
        sku=sku,
        name=f"Laptop {sku}",
        category=factories.category("Laptop"),
        status=status,
        show_on_website=web,
        description="A good laptop",
    )
    if price:
        ItemPrice.objects.create(item=item, min_price=Decimal("700.00"), max_price=Decimal("1000.00"))
    return item


@pytest.fixture
def wsa(make_user: Any) -> Any:
    return make_user("website_admin")


# ---- availability states ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("available", "level", "state"),
    [
        (0, None, "out_of_stock"),
        (-2, None, "out_of_stock"),
        (1, None, "few"),
        (3, None, "few"),
        (4, None, "in_stock"),
        (5, 5, "few"),
        (6, 5, "in_stock"),
        (1, 0, "in_stock"),
        (0, 5, "out_of_stock"),
    ],
)
def test_three_states_from_available_and_the_reorder_level(
    available: int, level: int | None, state: str
) -> None:
    assert availability.state_for(available, level) == state


def test_reserved_stock_is_not_available(locations: dict[str, Any]) -> None:
    item = make_item("RES-1", web=True)
    stock(locations["a"], item, 10)
    StockBalance.objects.filter(item=item, location=locations["a"]).update(reserved=9)
    assert availability.per_branch([item.pk])[item.pk][locations["a"].pk] == "few"
    StockBalance.objects.filter(item=item, location=locations["a"]).update(reserved=10)
    assert availability.per_branch([item.pk])[item.pk][locations["a"].pk] == "out_of_stock"


def test_the_best_state_wins_overall() -> None:
    assert availability.overall(["out_of_stock", "few"]) == "few"
    assert availability.overall(["few", "in_stock"]) == "in_stock"
    assert availability.overall([]) == "out_of_stock"


def test_warehouse_stock_never_counts(locations: dict[str, Any]) -> None:
    item = make_item("WH-1", web=True)
    stock(locations["wh"], item, 50)
    assert availability.per_branch([item.pk]) == {}


# ---- publishing -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["sa", "wsa"])
def test_super_admin_and_website_admin_publish_and_unpublish(
    key: str, users: dict[str, Any], wsa: Any
) -> None:
    who = wsa if key == "wsa" else users["sa"]
    item = make_item("PUB-1")
    client = client_as(who)
    r = call(
        client, "patch", f"{ONLINE}{item.pk}/", {"published": True, "featured": True, "seo_title": "Buy"}
    )
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["published"] is True and body["featured"] is True and body["seo_title"] == "Buy"
    assert body["published_at"] is not None
    assert [r["sku"] for r in APIClient().get(ITEMS).json()["results"]] == ["PUB-1"]
    assert call(client, "patch", f"{ONLINE}{item.pk}/", {"published": False}).json()["published"] is False
    assert APIClient().get(ITEMS).json()["results"] == []
    actions = list(AuditEvent.objects.filter(target_ref="PUB-1").values_list("action", flat=True))
    assert {"item_published_online", "item_unpublished_online", "item_online_fields_changed"} <= set(actions)


@pytest.mark.parametrize("key", ["wa", "ba", "fs", "cw"])
def test_other_roles_cannot_publish_or_list(key: str, users: dict[str, Any]) -> None:
    item = make_item("PUB-2")
    client = client_as(users[key])
    assert call(client, "patch", f"{ONLINE}{item.pk}/", {"published": True}).status_code == 403
    assert client.get(ONLINE).status_code == 403
    assert not Item.objects.get(pk=item.pk).show_on_website


def test_a_draft_or_unpriced_item_cannot_be_published(users: dict[str, Any]) -> None:
    client = client_as(users["sa"])
    draft = make_item("D-1", status=ItemStatus.DRAFT)
    unpriced = make_item("NP-1", price=False)
    for item in (draft, unpriced):
        r = call(client, "patch", f"{ONLINE}{item.pk}/", {"published": True})
        assert r.status_code == 409 and r.json()["code"] == "item_not_publishable"
        assert not Item.objects.get(pk=item.pk).show_on_website


def test_publishing_twice_is_quiet_and_unpublishing_an_unpublished_item_too(users: dict[str, Any]) -> None:
    item = make_item("TW-1")
    client = client_as(users["sa"])
    assert call(client, "patch", f"{ONLINE}{item.pk}/", {"published": False}).status_code == 200
    call(client, "patch", f"{ONLINE}{item.pk}/", {"published": True})
    call(client, "patch", f"{ONLINE}{item.pk}/", {"published": True})
    assert AuditEvent.objects.filter(action="item_published_online").count() == 1
    assert not AuditEvent.objects.filter(action="item_unpublished_online").exists()


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"published": "maybe"},
        {"seo_title": "x" * 71},
        {"seo_description": "x" * 161},
        {"featured": "perhaps"},
    ],
)
def test_bad_input_is_the_standard_400(bad: dict[str, Any], users: dict[str, Any]) -> None:
    item = make_item("BAD-1")
    r = call(client_as(users["sa"]), "patch", f"{ONLINE}{item.pk}/", bad)
    assert r.status_code == 400 and r.json()["code"] == "validation_error"


def test_an_unknown_item_is_404(users: dict[str, Any]) -> None:
    client = client_as(users["sa"])
    assert call(client, "patch", f"{ONLINE}99999/", {"published": True}).status_code == 404
    assert client.get(f"{ONLINE}99999/").status_code == 404


def test_the_item_form_still_cannot_set_the_flag(users: dict[str, Any]) -> None:
    item = make_item("FORM-1")
    r = call(client_as(users["sa"]), "patch", f"/api/v1/items/{item.pk}/", {"show_on_website": True})
    assert r.status_code == 400
    assert not Item.objects.get(pk=item.pk).show_on_website


def test_the_online_list_filters_and_never_shows_cost_or_stock(users: dict[str, Any], wsa: Any) -> None:
    a, b = make_item("L-1", web=True), make_item("L-2")
    stock_cost = "4242.4242"
    from inventory.models import ItemCost

    ItemCost.objects.create(item=a, average_cost=Decimal(stock_cost))
    client = client_as(wsa)
    rows = client.get(ONLINE, {"published": "true"}).json()["results"]
    assert [r["sku"] for r in rows] == ["L-1"]
    assert [r["sku"] for r in client.get(ONLINE, {"published": "false"}).json()["results"]] == ["L-2"]
    assert [r["sku"] for r in client.get(ONLINE, {"q": "L-2"}).json()["results"]] == ["L-2"]
    text = client.get(ONLINE).content.decode()
    assert stock_cost not in text and "min_price" not in text and "cost" not in text and b.sku in text
    assert rows[0]["max_price"] == "1000.00" and rows[0]["publishable"] is True


def test_the_online_row_is_retrievable(users: dict[str, Any]) -> None:
    item = make_item("ONE-1")
    body = client_as(users["sa"]).get(f"{ONLINE}{item.pk}/").json()
    assert body["sku"] == "ONE-1" and body["published"] is False


def test_a_retry_with_the_same_key_publishes_once(users: dict[str, Any]) -> None:
    item = make_item("IDEM-1")
    client, key = client_as(users["sa"]), uuid.uuid4()
    for _ in range(2):
        assert call(client, "patch", f"{ONLINE}{item.pk}/", {"published": True}, key=key).status_code == 200
    assert AuditEvent.objects.filter(action="item_published_online").count() == 1


# ---- the public catalogue ---------------------------------------------------------------------------------


@pytest.fixture
def shop(locations: dict[str, Any], users: dict[str, Any]) -> dict[str, Item]:
    one, two = make_item("S-1", web=True), make_item("S-2", web=True)
    make_item("S-HIDDEN")
    stock(locations["a"], one, 10)
    stock(locations["b"], one, 2)
    BranchPrice.objects.create(
        item=one,
        location=locations["b"],
        min_price=Decimal("650.00"),
        max_price=Decimal("900.00"),
        reason="Promo",
        created_by=users["sa"],
    )
    ItemOnline.objects.create(item=one, seo_title="Buy S-1", seo_description="Great", featured=True)
    return {"one": one, "two": two}


def test_the_list_carries_availability_and_featured(shop: dict[str, Item], locations: dict[str, Any]) -> None:
    rows = {r["sku"]: r for r in APIClient().get(ITEMS).json()["results"]}
    assert rows["S-1"]["availability"] == "in_stock" and rows["S-1"]["featured"] is True
    assert rows["S-2"]["availability"] == "out_of_stock" and rows["S-2"]["featured"] is False
    only_b = {r["sku"]: r for r in APIClient().get(ITEMS, {"branch_id": locations["b"].pk}).json()["results"]}
    assert only_b["S-1"]["availability"] == "few"


def test_the_featured_filter(shop: dict[str, Item]) -> None:
    rows = APIClient().get(ITEMS, {"featured": "true"}).json()["results"]
    assert [r["sku"] for r in rows] == ["S-1"]
    assert APIClient().get(ITEMS, {"featured": "false"}).status_code == 400


def test_detail_shows_each_branch_with_its_own_state_and_maximum(
    shop: dict[str, Item], locations: dict[str, Any]
) -> None:
    r = APIClient().get(f"{ITEMS}{shop['one'].pk}/")
    assert r.status_code == 200, r.content
    body = r.json()
    assert (
        body["seo_title"] == "Buy S-1" and body["featured"] is True and body["description"] == "A good laptop"
    )
    by = {b["branch_id"]: b for b in body["branches"]}
    assert (
        by[locations["a"].pk]["availability"] == "in_stock"
        and by[locations["a"].pk]["max_price"] == "1000.00"
    )
    assert by[locations["b"].pk]["availability"] == "few" and by[locations["b"].pk]["max_price"] == "900.00"
    assert body["availability"] == "in_stock" and body["max_price"] == "1000.00"


@pytest.mark.parametrize("sku", ["S-HIDDEN", "DRAFTED", "NOPRICE"])
def test_detail_of_something_unpublished_is_the_same_404_as_a_missing_one(
    sku: str, shop: dict[str, Item]
) -> None:
    drafted = make_item("DRAFTED", status=ItemStatus.DRAFT, web=True)
    noprice = make_item("NOPRICE", price=False, web=True)
    target = {"S-HIDDEN": Item.objects.get(sku="S-HIDDEN"), "DRAFTED": drafted, "NOPRICE": noprice}[sku]
    missing = APIClient().get(f"{ITEMS}999999/")
    r = APIClient().get(f"{ITEMS}{target.pk}/")
    assert r.status_code == 404 and r.json() == missing.json()


def test_categories_list_only_those_with_published_items(shop: dict[str, Item]) -> None:
    other = factories.category("Printer")
    hidden = Item.objects.create(sku="P-1", name="Printer", category=other, status="active")
    ItemPrice.objects.create(item=hidden, min_price=Decimal("1"), max_price=Decimal("2"))
    rows = APIClient().get("/api/v1/public/categories/").json()
    assert [r["name"] for r in rows] == ["Laptop"] and rows[0]["item_count"] == 2
    assert set(rows[0]) == {"id", "name", "item_count"}


def test_branches_list_is_active_branches_only(locations: dict[str, Any]) -> None:
    from branches.models import Location

    Location.objects.filter(pk=locations["b"].pk).update(is_active=False)
    rows = APIClient().get("/api/v1/public/branches/").json()
    assert [r["code"] for r in rows] == ["A"] and set(rows[0]) == {
        "id",
        "name",
        "code",
        "address",
        "phone",
        "map_url",
        "opening_hours",
        "pickup_enabled",
    }


# ---- caching ---------------------------------------------------------------------------------------------


def test_responses_carry_cache_headers_and_an_etag(shop: dict[str, Item]) -> None:
    r = APIClient().get(ITEMS)
    assert "max-age=30" in r["Cache-Control"] and "stale-while-revalidate" in r["Cache-Control"]
    assert r["ETag"].startswith('"')


@pytest.mark.parametrize("url", [ITEMS, "/api/v1/public/categories/", "/api/v1/public/branches/"])
def test_a_matching_etag_gets_304_and_a_change_gets_the_new_body(url: str, shop: dict[str, Item]) -> None:
    client = APIClient()
    first = client.get(url)
    again = client.get(url, HTTP_IF_NONE_MATCH=first["ETag"])
    assert again.status_code == 304 and again.content == b""
    assert client.get(url, HTTP_IF_NONE_MATCH='"other"').status_code == 200


def test_unpublishing_changes_the_etag_and_the_item_disappears(
    shop: dict[str, Item], users: dict[str, Any]
) -> None:
    client = APIClient()
    before = client.get(ITEMS)
    call(client_as(users["sa"]), "patch", f"{ONLINE}{shop['two'].pk}/", {"published": False})
    after = client.get(ITEMS, HTTP_IF_NONE_MATCH=before["ETag"])
    assert after.status_code == 200 and after["ETag"] != before["ETag"]
    assert [r["sku"] for r in after.json()["results"]] == ["S-1"]


def test_errors_are_not_cacheable(shop: dict[str, Item]) -> None:
    r = APIClient().get(f"{ITEMS}999999/")
    assert r.status_code == 404 and "max-age=30" not in r.get("Cache-Control", "")
    assert "max-age=30" not in APIClient().get(ITEMS, {"branch_id": "x"}).get("Cache-Control", "")


# ---- API keys ---------------------------------------------------------------------------------------------


def test_a_key_is_shown_once_and_only_its_hash_is_stored(users: dict[str, Any], wsa: Any) -> None:
    client = client_as(wsa)
    r = call(client, "post", KEYS, {"name": "Storefront"})
    assert r.status_code == 201, r.content
    raw = r.json()["key"]
    assert raw.startswith("p4l_") and len(raw) > 20
    row = ApiKey.objects.get()
    assert row.key_hash == hash_key(raw) and raw not in (row.key_hash, row.prefix, row.name)
    assert row.prefix == raw[:10]
    assert raw not in client.get(KEYS).content.decode()
    assert "key_hash" not in client.get(KEYS).content.decode()
    assert AuditEvent.objects.filter(action="api_key_created").count() == 1
    assert raw not in str(list(AuditEvent.objects.values_list("after_values", flat=True)))


def test_a_retry_shows_the_same_key_without_storing_a_second(users: dict[str, Any]) -> None:
    client, key = client_as(users["sa"]), uuid.uuid4()
    first = call(client, "post", KEYS, {"name": "Store"}, key=key).json()
    again = call(client, "post", KEYS, {"name": "Store"}, key=key).json()
    assert first["key"] == again["key"] and ApiKey.objects.count() == 1


@pytest.mark.parametrize("key", ["wa", "ba", "fs", "cw"])
def test_other_roles_cannot_manage_keys(key: str, users: dict[str, Any]) -> None:
    client = client_as(users[key])
    assert call(client, "post", KEYS, {"name": "x"}).status_code == 403
    assert client.get(KEYS).status_code == 403
    assert ApiKey.objects.count() == 0


@pytest.mark.parametrize("bad", [{}, {"name": ""}, {"name": "x" * 81}, {"name": "ok", "rate_limit": "fast"}])
def test_bad_key_input_is_the_standard_400(bad: dict[str, Any], users: dict[str, Any]) -> None:
    assert call(client_as(users["sa"]), "post", KEYS, bad).status_code == 400


def make_key(users: dict[str, Any], **body: Any) -> str:
    return str(call(client_as(users["sa"]), "post", KEYS, {"name": "k", **body}).json()["key"])


def test_a_valid_key_works_and_records_last_use(shop: dict[str, Item], users: dict[str, Any]) -> None:
    raw = make_key(users)
    r = APIClient().get(ITEMS, HTTP_X_API_KEY=raw)
    assert r.status_code == 200
    assert ApiKey.objects.get().last_used_at is not None


@pytest.mark.parametrize("header", ["p4l_wrong", "nonsense", "p4l_" + "x" * 200])
def test_a_wrong_key_is_401_not_a_silent_anonymous(header: str, shop: dict[str, Item]) -> None:
    r = APIClient().get(ITEMS, HTTP_X_API_KEY=header)
    assert r.status_code == 401 and r.json()["code"] == "invalid_api_key"


def test_a_revoked_key_stops_working_and_cannot_be_revoked_twice(
    shop: dict[str, Item], users: dict[str, Any]
) -> None:
    raw = make_key(users)
    key = ApiKey.objects.get()
    client = client_as(users["sa"])
    assert call(client, "post", f"{KEYS}{key.pk}/revoke/", {}).status_code == 200
    assert APIClient().get(ITEMS, HTTP_X_API_KEY=raw).status_code == 401
    assert call(client, "post", f"{KEYS}{key.pk}/revoke/", {}).status_code == 409
    assert call(client, "post", f"{KEYS}99999/revoke/", {}).status_code == 404
    assert AuditEvent.objects.filter(action="api_key_revoked").count() == 1


def test_an_empty_key_header_is_anonymous(shop: dict[str, Item]) -> None:
    assert APIClient().get(ITEMS, HTTP_X_API_KEY="").status_code == 200


# ---- rate limits ------------------------------------------------------------------------------------------


def test_a_key_has_its_own_higher_limit_and_anonymous_keeps_the_low_one(
    shop: dict[str, Item], users: dict[str, Any]
) -> None:
    raw = make_key(users, rate_limit="5/min")
    rates = {"auth": "20/min", "writes": "240/min", "public": "2/min", "public_key": "100/min"}
    with override_settings(THROTTLE_RATES=rates):
        cache.clear()
        anon = [APIClient().get(ITEMS).status_code for _ in range(3)]
        keyed = [APIClient().get(ITEMS, HTTP_X_API_KEY=raw).status_code for _ in range(6)]
    assert anon == [200, 200, 429]
    assert keyed == [200] * 5 + [429]  # the key's own 5/min, not the address limit


def test_a_key_without_its_own_rate_uses_the_default_key_rate(
    shop: dict[str, Item], users: dict[str, Any]
) -> None:
    raw = make_key(users)
    rates = {"auth": "20/min", "writes": "240/min", "public": "1/min", "public_key": "3/min"}
    with override_settings(THROTTLE_RATES=rates):
        cache.clear()
        codes = [APIClient().get(ITEMS, HTTP_X_API_KEY=raw).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_throttling_covers_every_public_catalogue_route(shop: dict[str, Item]) -> None:
    rates = {"auth": "20/min", "writes": "240/min", "public": "1/min", "public_key": "1/min"}
    for url in (ITEMS, f"{ITEMS}{shop['one'].pk}/", "/api/v1/public/categories/", "/api/v1/public/branches/"):
        with override_settings(THROTTLE_RATES=rates):
            cache.clear()
            codes = [APIClient().get(url).status_code for _ in range(2)]
        assert codes == [200, 429], url
    cache.clear()


def test_the_public_routes_are_read_only(shop: dict[str, Item]) -> None:
    for url in (ITEMS, f"{ITEMS}{shop['one'].pk}/", "/api/v1/public/categories/", "/api/v1/public/branches/"):
        assert APIClient().post(url, {}, format="json").status_code in (403, 405)


# ---- FIX-1: bad or revoked keys are rate-limited --------------------------------------------------------


def test_bad_keys_are_throttled_per_address_after_the_public_limit(shop: dict[str, Item]) -> None:
    rates = {"auth": "20/min", "writes": "240/min", "public": "3/min", "public_key": "100/min"}
    with override_settings(THROTTLE_RATES=rates):
        cache.clear()
        codes = [APIClient().get(ITEMS, HTTP_X_API_KEY="p4l_" + "a" * 20).status_code for _ in range(5)]
    assert codes == [401, 401, 401, 429, 429]


def test_revoked_keys_are_throttled_and_junk_keys_cost_no_query(
    shop: dict[str, Item], users: dict[str, Any], django_assert_num_queries: Any
) -> None:
    raw = make_key(users)
    ApiKey.objects.update(revoked_at=timezone.now())
    rates = {"auth": "20/min", "writes": "240/min", "public": "2/min", "public_key": "100/min"}
    with override_settings(THROTTLE_RATES=rates):
        cache.clear()
        codes = [APIClient().get(ITEMS, HTTP_X_API_KEY=raw).status_code for _ in range(4)]
        assert codes == [401, 401, 429, 429]
        cache.clear()
        with django_assert_num_queries(0):
            assert APIClient().get(ITEMS, HTTP_X_API_KEY="junk").status_code == 401

"""BST6.1 (CR19): what the new storefront design needs from the backend.

Item shelves (featured, best seller, new arrival, their order), a readable unique slug per online item (made
once, kept, old addresses redirect), hero slide and promo fields, category tiles, menu, footer, social links
and trust strip as CMS content, and the public branch details. Every admin write is audited and role-gated;
the public side never shows a minimum price, cost or a quantity.
"""

import io
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from typing import Any

import pytest
from django.apps import apps as django_apps
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from PIL import Image
from rest_framework.test import APIClient

from audit.models import AuditEvent
from config.errors import ApiError
from inventory.models import Item, ItemPrice, ItemStatus
from shop import services, slugs
from shop.models import BranchStoreSettings, CmsBlock, ItemOnline
from tests import factories
from tests.api import call, client_as

pytestmark = pytest.mark.django_db
ONLINE = "/api/v1/online-items/"
PUBLIC_ITEMS = "/api/v1/public/items/"
BY_SLUG = "/api/v1/public/items/by-slug/"
BLOCKS = "/api/v1/cms/blocks/"
CONTENT = "/api/v1/public/content/"
BRANCHES = "/api/v1/store-settings/branches/"
FORBIDDEN = ("min_price", "cost", "unit_cost", "on_hand", "reserved", "quantity", "reorder_level")


@pytest.fixture(autouse=True)
def _fresh(settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = tmp_path
    cache.clear()


@pytest.fixture
def wsa(make_user: Any) -> Any:
    return make_user("website_admin")


def make_item(sku: str, name: str = "", brand: str | None = None, *, web: bool = False) -> Item:
    item = Item.objects.create(
        sku=sku,
        name=name or f"Laptop {sku}",
        category=factories.category("Laptop"),
        status=ItemStatus.ACTIVE,
        show_on_website=web,
        description="A good laptop",
        dynamic_attributes={"brand": brand} if brand else {},
    )
    ItemPrice.objects.create(item=item, min_price=Decimal("700.00"), max_price=Decimal("1000.00"))
    return item


def publish(client: Any, item: Item, **extra: Any) -> dict[str, Any]:
    r = call(client, "patch", f"{ONLINE}{item.pk}/", {"published": True, **extra})
    assert r.status_code == 200, r.content
    return dict(r.json())


def public_get(url: str) -> Any:
    cache.clear()
    return APIClient().get(url)


def assert_no_leak(body: Any) -> None:
    text = json.dumps(body)
    for word in FORBIDDEN:
        assert f'"{word}"' not in text, word


# ---- slug: pure rules -------------------------------------------------------------------------------------


def test_slug_comes_from_brand_and_name_and_does_not_repeat_the_brand() -> None:
    assert slugs.slug_base("Latitude 5420", "Dell") == "dell-latitude-5420"
    assert slugs.slug_base("Dell Latitude 5420", "Dell") == "dell-latitude-5420"
    assert slugs.slug_base("Ünïcode  Pro!!", None) == "unicode-pro"


def test_a_slug_always_holds_a_letter_so_it_cannot_be_an_id() -> None:
    assert slugs.slug_base("12345", None) == "item-12345"
    assert not slugs.valid_slug("12345") and slugs.valid_slug("item-12345")
    assert not slugs.valid_slug("Upper") and not slugs.valid_slug("a--b") and not slugs.valid_slug("-a")
    assert not slugs.valid_slug("a" * 81) and slugs.valid_slug("a" * 80)


def test_a_numbered_candidate_stays_inside_the_limit() -> None:
    base = "a" * 80
    assert slugs.candidate(base, 1) == base
    assert slugs.candidate(base, 12) == "a" * 77 + "-12" and len(slugs.candidate(base, 12)) == 80


# ---- slug: publishing --------------------------------------------------------------------------------------


def test_publishing_makes_the_slug_once_and_a_rename_does_not_change_it(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    item = make_item("S-1", "Latitude 5420", "Dell")
    assert call(sa, "get", f"{ONLINE}{item.pk}/").json()["slug"] == ""  # nothing before publishing
    assert publish(sa, item)["slug"] == "dell-latitude-5420"
    Item.objects.filter(pk=item.pk).update(name="Latitude 9999")
    call(sa, "patch", f"{ONLINE}{item.pk}/", {"published": False})
    assert publish(sa, item)["slug"] == "dell-latitude-5420"  # kept through unpublish and a new name


def test_two_items_with_one_name_get_numbered_slugs(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    one, two, three = (make_item(f"D-{n}", "Same Name") for n in range(3))
    assert [publish(sa, i)["slug"] for i in (one, two, three)] == ["same-name", "same-name-2", "same-name-3"]


def test_the_publish_audit_row_carries_the_slug_and_no_price(users: dict[str, Any]) -> None:
    item = make_item("A-1", "Audit Me")
    publish(client_as(users["sa"]), item)
    event = AuditEvent.objects.get(action="item_online_fields_changed", target_ref="A-1")
    assert event.after_values is not None
    assert event.after_values["slug"] == "audit-me" and "slug" in event.after_values["fields"]
    assert "price" not in json.dumps(event.after_values)


def test_an_admin_can_set_a_slug_and_the_old_one_redirects(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    item = make_item("R-1", "Old Name")
    publish(sa, item)
    r = call(sa, "patch", f"{ONLINE}{item.pk}/", {"slug": "fresh-name"})
    assert r.status_code == 200 and r.json()["slug"] == "fresh-name"
    moved = public_get(f"{BY_SLUG}old-name/")
    assert moved.status_code == 301 and moved["Location"] == f"{BY_SLUG}fresh-name/"
    assert public_get(f"{BY_SLUG}fresh-name/").status_code == 200
    assert ItemOnline.objects.get(item=item).old_slugs == ["old-name"]
    # going back to an old slug takes it out of the old list
    assert call(sa, "patch", f"{ONLINE}{item.pk}/", {"slug": "old-name"}).status_code == 200
    online = ItemOnline.objects.get(item=item)
    assert online.slug == "old-name" and online.old_slugs == ["fresh-name"]


def test_a_slug_taken_by_another_item_now_or_before_is_409(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    one, two = make_item("T-1", "First One"), make_item("T-2", "Second One")
    publish(sa, one)
    publish(sa, two)
    assert call(sa, "patch", f"{ONLINE}{two.pk}/", {"slug": "first-one"}).status_code == 409
    call(sa, "patch", f"{ONLINE}{one.pk}/", {"slug": "first-renamed"})
    r = call(
        sa, "patch", f"{ONLINE}{two.pk}/", {"slug": "first-one"}
    )  # an old slug still belongs to item one
    assert r.status_code == 409 and r.json()["errors"][0]["field"] == "slug"
    assert ItemOnline.objects.get(item=two).slug == "second-one"


@pytest.mark.parametrize(
    "bad", ["Upper", "has space", "12345", "a--b", "-lead", "trail-", "x" * 81, "über", ""]
)
def test_a_bad_slug_is_a_400(bad: str, users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    item = make_item("B-1", "Fine Name")
    publish(sa, item)
    r = call(sa, "patch", f"{ONLINE}{item.pk}/", {"slug": bad})
    assert r.status_code == 400, bad
    assert ItemOnline.objects.get(item=item).slug == "fine-name"


def test_the_slug_can_be_set_before_publishing_and_is_then_kept(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    item = make_item("P-1", "Pre Set")
    assert call(sa, "patch", f"{ONLINE}{item.pk}/", {"slug": "my-choice"}).json()["slug"] == "my-choice"
    assert publish(sa, item)["slug"] == "my-choice"


# ---- public: slug address and redirects --------------------------------------------------------------------


def test_the_id_address_redirects_to_the_slug_and_the_slug_serves(users: dict[str, Any]) -> None:
    item = make_item("U-1", "Pretty Laptop")
    publish(client_as(users["sa"]), item)
    moved = public_get(f"{PUBLIC_ITEMS}{item.pk}/")
    assert moved.status_code == 301 and moved["Location"] == f"{BY_SLUG}pretty-laptop/"
    assert moved.content in (b"", b"null")  # nothing about the item in a redirect
    ok = public_get(f"{BY_SLUG}pretty-laptop/")
    assert ok.status_code == 200 and ok.json()["slug"] == "pretty-laptop" and ok.json()["id"] == item.pk
    assert_no_leak(ok.json())


def test_an_item_online_before_slugs_still_serves_by_id() -> None:
    item = make_item("L-1", web=True)  # no online row: the id address keeps working (no redirect target yet)
    r = public_get(f"{PUBLIC_ITEMS}{item.pk}/")
    assert r.status_code == 200 and r.json()["slug"] == ""


def test_an_unpublished_item_is_404_on_every_address(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    item = make_item("N-1", "Gone Soon")
    publish(sa, item)
    call(sa, "patch", f"{ONLINE}{item.pk}/", {"slug": "gone-later"})
    call(sa, "patch", f"{ONLINE}{item.pk}/", {"published": False})
    for url in (f"{PUBLIC_ITEMS}{item.pk}/", f"{BY_SLUG}gone-later/", f"{BY_SLUG}gone-soon/"):
        r = public_get(url)
        assert r.status_code == 404, url
    assert public_get(f"{BY_SLUG}never-existed/").status_code == 404


def test_the_public_list_and_detail_carry_slug_and_the_shelf_flags(users: dict[str, Any]) -> None:
    item = make_item("F-1", "Shelf Item")
    publish(client_as(users["sa"]), item, best_seller=True, new_arrival=True)
    row = public_get(PUBLIC_ITEMS).json()["results"][0]
    assert (row["slug"], row["best_seller"], row["new_arrival"], row["featured"]) == (
        "shelf-item",
        True,
        True,
        False,
    )
    assert_no_leak(row)


# ---- shelves and their order -------------------------------------------------------------------------------


def test_each_shelf_lists_its_items_in_the_order_set(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    a, b, c = (make_item(f"O-{n}", f"Item {n}") for n in "abc")
    publish(sa, a, best_seller=True, best_seller_order=3, featured=True, featured_order=1)
    publish(sa, b, best_seller=True, best_seller_order=1, featured=True, featured_order=2)
    publish(sa, c, best_seller=False, new_arrival=True, new_arrival_order=0)
    best = [r["sku"] for r in public_get(f"{PUBLIC_ITEMS}?best_seller=true").json()["results"]]
    assert best == ["O-b", "O-a"]
    featured = [r["sku"] for r in public_get(f"{PUBLIC_ITEMS}?featured=true").json()["results"]]
    assert featured == ["O-a", "O-b"]
    assert [r["sku"] for r in public_get(f"{PUBLIC_ITEMS}?new_arrival=true").json()["results"]] == ["O-c"]


def test_equal_order_falls_back_to_the_name(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    z, a = make_item("E-1", "Zed"), make_item("E-2", "Alpha")
    publish(sa, z, new_arrival=True)
    publish(sa, a, new_arrival=True)
    rows = public_get(f"{PUBLIC_ITEMS}?new_arrival=true").json()["results"]
    assert [r["sku"] for r in rows] == ["E-2", "E-1"]


def test_a_bad_shelf_value_is_a_standard_400() -> None:
    r = public_get(f"{PUBLIC_ITEMS}?best_seller=maybe")
    assert r.status_code == 400 and r.json()["code"] == "validation_error"


def test_an_unpublished_item_never_shows_on_a_shelf(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    item = make_item("H-1", "Hidden")
    publish(sa, item, best_seller=True)
    call(sa, "patch", f"{ONLINE}{item.pk}/", {"published": False})
    assert public_get(f"{PUBLIC_ITEMS}?best_seller=true").json()["results"] == []


@pytest.mark.parametrize("field", ["best_seller_order", "featured_order", "new_arrival_order"])
def test_a_negative_or_huge_order_is_a_400(field: str, users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    item = make_item("V-1")
    for bad in (-1, 100001, "x"):
        assert call(sa, "patch", f"{ONLINE}{item.pk}/", {field: bad}).status_code == 400


def test_flag_changes_are_audited_with_the_field_names(users: dict[str, Any]) -> None:
    item = make_item("G-1")
    call(
        client_as(users["sa"]), "patch", f"{ONLINE}{item.pk}/", {"best_seller": True, "new_arrival_order": 4}
    )
    event = AuditEvent.objects.get(action="item_online_fields_changed", target_ref="G-1")
    assert event.after_values is not None
    assert event.after_values["fields"] == ["best_seller", "new_arrival_order"]


# ---- the admin cannot write price or stock here ------------------------------------------------------------


@pytest.mark.parametrize("field", ["max_price", "min_price", "price", "cost", "quantity", "on_hand", "stock"])
def test_price_stock_and_cost_are_read_only_on_the_online_item(field: str, users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    item = make_item("RO-1")
    r = call(sa, "patch", f"{ONLINE}{item.pk}/", {"featured": True, field: "1.00"})
    assert r.status_code == 400 and r.json()["errors"][0]["field"] == field
    assert ItemPrice.objects.get(item=item).max_price == Decimal("1000.00")
    assert not ItemOnline.objects.filter(item=item, featured=True).exists()  # nothing half-applied


def test_the_admin_row_shows_the_maximum_only(users: dict[str, Any]) -> None:
    item = make_item("RO-2")
    body = call(client_as(users["sa"]), "get", f"{ONLINE}{item.pk}/").json()
    assert body["max_price"] == "1000.00" and "min_price" not in body and "cost" not in body


# ---- roles on the item writes ------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["wa", "ba", "fs", "cw"])
def test_other_roles_cannot_change_shelves_or_the_slug(who: str, users: dict[str, Any]) -> None:
    item = make_item("X-1", "Role Test")
    publish(client_as(users["sa"]), item)
    client = client_as(users[who])
    for body in ({"best_seller": True}, {"slug": "taken-over"}, {"new_arrival_order": 2}):
        assert call(client, "patch", f"{ONLINE}{item.pk}/", body).status_code == 403
    online = ItemOnline.objects.get(item=item)
    assert (online.best_seller, online.slug) == (False, "role-test")


def test_website_admin_may_change_shelves_and_the_slug(wsa: Any) -> None:
    item = make_item("W-1", "Web Admin")
    client = client_as(wsa)
    assert publish(client, item, best_seller=True)["best_seller"] is True
    assert call(client, "patch", f"{ONLINE}{item.pk}/", {"slug": "by-the-web-admin"}).status_code == 200


def test_a_missing_item_is_404_and_an_empty_patch_is_400(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    assert call(sa, "patch", f"{ONLINE}999999/", {"slug": "nothing-here"}).status_code == 404
    item = make_item("EM-1")
    assert call(sa, "patch", f"{ONLINE}{item.pk}/", {}).status_code == 400


def test_a_retry_with_the_same_key_changes_the_slug_once(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    item = make_item("K-1", "Key Item")
    publish(sa, item)
    url, key = f"{ONLINE}{item.pk}/", "7a1c0a4e-1111-4222-8333-944455566677"
    assert call(sa, "patch", url, {"slug": "key-two"}, key=key).status_code == 200
    assert call(sa, "patch", url, {"slug": "key-two"}, key=key).status_code == 200
    assert ItemOnline.objects.get(item=item).old_slugs == ["key-item"]
    assert AuditEvent.objects.filter(action="item_online_fields_changed", target_ref="K-1").count() == 2


# ---- concurrency -------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_two_items_published_at_once_never_share_a_slug(users: dict[str, Any]) -> None:
    items = [make_item(f"C-{n}", "Race Name") for n in range(4)]
    barrier = Barrier(len(items))
    actor = users["sa"]

    def go(item: Item) -> str:
        try:
            barrier.wait()
            services.update_online(None, actor, item.pk, {"published": True})
            return "ok"
        except ApiError as exc:
            return exc.code
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=len(items)) as pool:
        results = list(pool.map(go, items))
    assert results == ["ok"] * len(items)
    found = sorted(ItemOnline.objects.values_list("slug", flat=True))
    assert found == ["race-name", "race-name-2", "race-name-3", "race-name-4"]


@pytest.mark.django_db(transaction=True)
def test_two_admins_taking_the_same_slug_exactly_one_wins(users: dict[str, Any]) -> None:
    one, two = make_item("CC-1", "Alpha Slug"), make_item("CC-2", "Beta Slug")
    for item in (one, two):
        services.update_online(None, users["sa"], item.pk, {"published": True})
    barrier = Barrier(2)

    def go(item: Item) -> str:
        try:
            barrier.wait()
            services.update_online(None, users["sa"], item.pk, {"slug": "the-prize"})
            return "ok"
        except ApiError as exc:
            return exc.code
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(go, (one, two)))
    assert results == ["conflict", "ok"]
    assert ItemOnline.objects.filter(slug="the-prize").count() == 1


# ---- the data migration ------------------------------------------------------------------------------------


def test_the_backfill_gives_every_online_item_a_unique_slug_and_is_repeatable() -> None:
    import importlib

    module = importlib.import_module("shop.migrations.0005_bst6_1_backfill_slugs")
    a = make_item("M-1", "Latitude", "Dell", web=True)
    b = make_item("M-2", "Latitude", "Dell", web=True)
    off = make_item("M-3", "Not Online", web=False)
    module.backfill_slugs(django_apps, None)
    module.backfill_slugs(django_apps, None)  # a second run changes nothing
    assert ItemOnline.objects.get(item=a).slug == "dell-latitude"
    assert ItemOnline.objects.get(item=b).slug == "dell-latitude-2"
    assert not ItemOnline.objects.filter(item=off).exists()


# ---- CMS: slide and promo fields ---------------------------------------------------------------------------


def make_block(client: Any, kind: str, **over: Any) -> dict[str, Any]:
    r = call(client, "post", BLOCKS, {"kind": kind, **over})
    assert r.status_code == 201, r.content
    return dict(r.json())


def go_live(client: Any, block: dict[str, Any]) -> None:
    assert call(client, "post", f"{BLOCKS}{block['id']}/publish/", {}).status_code == 200


def content() -> dict[str, Any]:
    cache.clear()
    r = APIClient().get(CONTENT)
    assert r.status_code == 200
    return dict(r.json())


SLIDE = {
    "title": "Work faster with",
    "title_accent": "refurbished",
    "title_end": "laptops",
    "badge": "New season",
    "accent_text": "Great value",
    "subtitle": "Tested and warrantied",
    "button_label": "Shop now",
    "link_url": "/shop",
}


def test_a_hero_slide_carries_badge_headline_parts_cta_and_accent(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make_block(sa, "slide", **SLIDE)
    go_live(sa, block)
    slide = content()["slides"][0]
    for key, value in SLIDE.items():
        assert slide[key] == value, key


def test_a_promo_block_carries_the_same_fields(wsa: Any) -> None:
    client = client_as(wsa)
    block = make_block(client, "promo", **SLIDE)
    go_live(client, block)
    assert content()["promos"][0]["badge"] == "New season"


def test_slide_fields_are_editable_versioned_and_come_back_on_rollback(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make_block(sa, "slide", **SLIDE)
    url = f"{BLOCKS}{block['id']}/"
    r = call(sa, "patch", url, {"version": 1, "badge": "Sale", "title_accent": "used"})
    assert r.status_code == 200 and r.json()["badge"] == "Sale" and r.json()["version"] == 2
    back = call(sa, "post", f"{url}rollback/", {"version": 1})
    assert back.status_code == 200 and back.json()["badge"] == "New season"
    event = AuditEvent.objects.filter(action="cms_block_updated").latest("id")
    assert event.after_values is not None
    assert event.after_values["fields"] == ["badge", "title_accent"]
    assert "Sale" not in json.dumps(event.after_values)  # field names, not the text


def test_too_long_slide_fields_are_a_400(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    for field, size in (("badge", 61), ("title_accent", 81), ("accent_text", 81), ("title_end", 201)):
        r = call(sa, "post", BLOCKS, {"kind": "slide", "title": "x", field: "a" * size})
        assert r.status_code == 400, field


def test_the_slide_image_is_uploaded_with_alt_text_as_before(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make_block(sa, "slide", **SLIDE)
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "orange").save(buf, "PNG")
    up = SimpleUploadedFile("s.png", buf.getvalue(), content_type="image/png")
    r = sa.post(
        f"{BLOCKS}{block['id']}/image/",
        {"image": up, "alt_text": "A laptop"},
        format="multipart",
        HTTP_IDEMPOTENCY_KEY="3f1c0a4e-1111-4222-8333-944455566600",
    )
    assert r.status_code == 200, r.content
    go_live(sa, block)
    assert content()["slides"][0]["image_url"] and content()["slides"][0]["alt_text"] == "A laptop"


# ---- CMS: category tiles -----------------------------------------------------------------------------------


def test_a_category_tile_shows_only_while_its_category_has_a_published_item(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    laptop = factories.category("Laptop")
    tile = make_block(sa, "category_tile", category_id=laptop.pk, title="Laptops", alt_text="")
    assert tile["category_id"] == laptop.pk
    go_live(sa, tile)
    assert content()["category_tiles"] == []  # the category holds nothing online yet
    item = make_item("TL-1")
    publish(sa, item)
    shown = content()["category_tiles"]
    assert [(t["category_id"], t["category_name"], t["title"]) for t in shown] == [
        (laptop.pk, "Laptop", "Laptops")
    ]
    call(sa, "patch", f"{ONLINE}{item.pk}/", {"published": False})
    assert content()["category_tiles"] == []


def test_a_tile_needs_a_real_category_and_only_a_tile_has_one(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    assert call(sa, "post", BLOCKS, {"kind": "category_tile", "title": "x"}).status_code == 400
    assert call(sa, "post", BLOCKS, {"kind": "category_tile", "category_id": 999999}).status_code == 400
    laptop = factories.category("Laptop")
    assert (
        call(sa, "post", BLOCKS, {"kind": "banner", "title": "x", "category_id": laptop.pk}).status_code
        == 400
    )
    assert CmsBlock.objects.count() == 0


def test_one_tile_per_category(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    laptop = factories.category("Laptop")
    make_block(sa, "category_tile", category_id=laptop.pk)
    r = call(sa, "post", BLOCKS, {"kind": "category_tile", "category_id": laptop.pk})
    assert r.status_code == 409


def test_a_tile_can_move_to_another_category_and_is_audited(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    one, two = factories.category("Laptop"), factories.category("Phone")
    tile = make_block(sa, "category_tile", category_id=one.pk)
    r = call(sa, "patch", f"{BLOCKS}{tile['id']}/", {"version": 1, "category_id": two.pk})
    assert r.status_code == 200 and r.json()["category_id"] == two.pk
    after = AuditEvent.objects.filter(action="cms_block_updated").latest("id").after_values
    assert after is not None and "category_id" in after["fields"]
    back = call(sa, "post", f"{BLOCKS}{tile['id']}/rollback/", {"version": 1})
    assert back.json()["category_id"] == one.pk


def test_a_tile_picture_needs_alt_text_like_every_picture(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    tile = make_block(sa, "category_tile", category_id=factories.category("Laptop").pk)
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "blue").save(buf, "PNG")
    up = SimpleUploadedFile("t.png", buf.getvalue(), content_type="image/png")
    r = sa.post(
        f"{BLOCKS}{tile['id']}/image/",
        {"image": up, "alt_text": " "},
        format="multipart",
        HTTP_IDEMPOTENCY_KEY="3f1c0a4e-1111-4222-8333-944455566611",
    )
    assert r.status_code == 400


# ---- CMS: menu, footer, social, trust ----------------------------------------------------------------------


def test_menu_footer_social_and_trust_are_served_publicly_in_order(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    blocks = [
        make_block(sa, "menu", title="Shop", link_url="/shop", group="header", position=2),
        make_block(sa, "menu", title="Home", link_url="/", group="header", position=1),
        make_block(sa, "menu", title="Returns", link_url="/pages/returns", group="footer-help"),
        make_block(sa, "footer", slug="about", title="About us", body="Placeholder text about the store."),
        make_block(sa, "social", slug="facebook", title="Facebook", link_url="https://example.com/p4l"),
        make_block(sa, "trust", title="Free delivery", subtitle="Across Ghana", icon="truck", position=1),
        make_block(sa, "trust", title="Warranty", subtitle="Six months", icon="shield-check", position=2),
    ]
    for block in blocks:
        go_live(sa, block)
    body = content()
    assert [(m["title"], m["group"]) for m in body["menu"]] == [
        ("Returns", "footer-help"),
        ("Home", "header"),
        ("Shop", "header"),
    ]
    assert body["footer"][0]["slug"] == "about" and body["footer"][0]["body"].startswith("Placeholder")
    assert body["social"][0]["link_url"] == "https://example.com/p4l"
    assert [(t["title"], t["icon"]) for t in body["trust"]] == [
        ("Free delivery", "truck"),
        ("Warranty", "shield-check"),
    ]
    assert_no_leak(body)


def test_an_unpublished_or_scheduled_block_of_the_new_kinds_is_not_public(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    make_block(sa, "trust", title="Draft only")
    body = content()
    assert body["trust"] == [] and body["menu"] == [] and body["social"] == [] and body["footer"] == []


@pytest.mark.parametrize(
    ("kind", "fields", "missing"),
    [
        ("menu", {"title": "Shop", "link_url": "/shop"}, "group"),
        ("menu", {"title": "Shop", "group": "header"}, "link_url"),
        ("footer", {"slug": "about"}, "body"),
        ("trust", {"icon": "truck"}, "title"),
    ],
)
def test_the_new_kinds_cannot_publish_incomplete(
    kind: str, fields: dict[str, Any], missing: str, users: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    block = make_block(sa, kind, **fields)
    r = call(sa, "post", f"{BLOCKS}{block['id']}/publish/", {})
    assert r.status_code == 409 and r.json()["errors"][0]["field"] == missing


def test_footer_and_social_need_a_slug_to_exist(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    assert call(sa, "post", BLOCKS, {"kind": "footer", "body": "x"}).status_code == 400
    assert call(sa, "post", BLOCKS, {"kind": "social", "link_url": "https://example.com"}).status_code == 400


@pytest.mark.parametrize(
    "link", ["http://example.com", "/facebook", "//evil.com", "javascript:alert(1)", "https://a b"]
)
def test_a_social_link_must_be_https(link: str, users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    r = call(sa, "post", BLOCKS, {"kind": "social", "slug": "facebook", "link_url": link})
    assert r.status_code == 400 and r.json()["errors"][0]["field"] == "link_url"


@pytest.mark.parametrize("field", ["icon", "group"])
@pytest.mark.parametrize("bad", ["Has Caps", "<script>", "a--b", "x y"])
def test_icon_and_group_are_plain_names(field: str, bad: str, users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    r = call(sa, "post", BLOCKS, {"kind": "menu", "title": "x", field: bad})
    assert r.status_code == 400 and r.json()["errors"][0]["field"] == field


def test_two_social_links_for_one_network_are_a_409(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    make_block(sa, "social", slug="facebook", link_url="https://example.com/a")
    r = call(sa, "post", BLOCKS, {"kind": "social", "slug": "facebook", "link_url": "https://example.com/b"})
    assert r.status_code == 409


@pytest.mark.parametrize("who", ["wa", "ba", "fs", "cw"])
@pytest.mark.parametrize("kind", ["category_tile", "menu", "footer", "social", "trust"])
def test_only_super_admin_and_website_admin_write_the_new_kinds(
    who: str, kind: str, users: dict[str, Any]
) -> None:
    client = client_as(users[who])
    body = {"kind": kind, "title": "x", "slug": "x", "category_id": factories.category("Laptop").pk}
    assert call(client, "post", BLOCKS, body).status_code == 403
    assert CmsBlock.objects.count() == 0


def test_creating_new_kinds_is_audited_by_kind_and_slug(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    make_block(sa, "social", slug="instagram", link_url="https://example.com/i")
    event = AuditEvent.objects.get(action="cms_block_created")
    assert event.target_ref == "social:instagram" and "example.com" not in json.dumps(event.after_values)


# ---- public branch details ---------------------------------------------------------------------------------

HOURS = [{"day": d, "opens": "08:00", "closes": "18:00"} for d in range(0, 6)]


def branch_url(locations: dict[str, Any], key: str = "a") -> str:
    return f"{BRANCHES}{locations[key].pk}/"


def test_the_public_branch_list_shows_address_phone_hours_and_map(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    body = {
        "address": "12 Example Road, Accra",
        "phone": "+233 24 000 0000",
        "map_url": "https://maps.example.com/p4l-a",
        "opening_hours": HOURS,
        "pickup_enabled": True,
    }
    assert call(sa, "patch", branch_url(locations), body).status_code == 200
    rows = {r["code"]: r for r in public_get("/api/v1/public/branches/").json()}
    a, b = rows["A"], rows["B"]
    assert (a["address"], a["phone"], a["map_url"]) == (body["address"], body["phone"], body["map_url"])
    assert a["opening_hours"] == HOURS and a["pickup_enabled"] is True
    assert (b["address"], b["phone"], b["map_url"], b["opening_hours"], b["pickup_enabled"]) == (
        "",
        "",
        "",
        [],
        False,
    )
    assert_no_leak(rows)
    assert all("warehouse" not in r["name"].lower() for r in rows.values())  # the warehouse is never listed


@pytest.mark.parametrize("map_url", ["http://maps.example.com", "javascript:x", "/map", "https://a b"])
def test_a_map_link_must_be_https(map_url: str, users: dict[str, Any], locations: dict[str, Any]) -> None:
    r = call(client_as(users["sa"]), "patch", branch_url(locations), {"map_url": map_url})
    assert r.status_code == 400 and "map_url" in json.dumps(r.json())


@pytest.mark.parametrize("phone", ["abc", "12", "<b>1</b>", "0" * 40])
def test_a_bad_phone_is_a_400(phone: str, users: dict[str, Any], locations: dict[str, Any]) -> None:
    assert call(client_as(users["sa"]), "patch", branch_url(locations), {"phone": phone}).status_code == 400


def test_branch_detail_writes_are_audited_with_old_and_new_values(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    call(sa, "patch", branch_url(locations), {"address": "One"})
    call(sa, "patch", branch_url(locations), {"address": "Two", "phone": "0244000000"})
    event = AuditEvent.objects.filter(action="branch_store_setting_changed").latest("id")
    assert event.before_values == {"address": "One", "phone": ""} and event.after_values == {
        "address": "Two",
        "phone": "0244000000",
    }
    call(sa, "patch", branch_url(locations), {"address": "Two"})  # unchanged: no new row
    assert AuditEvent.objects.filter(action="branch_store_setting_changed").count() == 2


def test_pickup_still_needs_opening_hours(users: dict[str, Any], locations: dict[str, Any]) -> None:
    r = call(client_as(users["sa"]), "patch", branch_url(locations), {"pickup_enabled": True, "address": "X"})
    assert r.status_code == 400
    assert not BranchStoreSettings.objects.filter(location=locations["a"], address="X").exists()


def test_website_admin_writes_branch_details_and_others_are_refused(
    wsa: Any, users: dict[str, Any], locations: dict[str, Any]
) -> None:
    assert call(client_as(wsa), "patch", branch_url(locations), {"phone": "0244000000"}).status_code == 200
    for who in ("wa", "ba", "fs", "cw"):
        r = call(client_as(users[who]), "patch", branch_url(locations), {"address": "Nope"})
        assert r.status_code == 403, who
    assert BranchStoreSettings.objects.get(location=locations["a"]).address == ""


def test_the_staff_branch_settings_list_shows_the_new_fields(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    call(sa, "patch", branch_url(locations), {"address": "Where"})
    rows = sa.get(BRANCHES).json()
    rows = rows["results"] if isinstance(rows, dict) else rows
    mine = next(r for r in rows if r["location_id"] == locations["a"].pk)
    assert mine["address"] == "Where" and mine["phone"] == "" and mine["map_url"] == ""


def test_an_inactive_branch_is_not_public_even_with_details(
    users: dict[str, Any], locations: dict[str, Any]
) -> None:
    call(client_as(users["sa"]), "patch", branch_url(locations, "b"), {"address": "Closed down"})
    type(locations["b"]).objects.filter(pk=locations["b"].pk).update(is_active=False)
    text = public_get("/api/v1/public/branches/").content.decode()
    assert "Closed down" not in text


# ---- conditional requests still work with the new shapes --------------------------------------------


def test_the_new_public_answers_support_etag_revalidation(users: dict[str, Any]) -> None:
    item = make_item("ET-1", "Etag Item")
    publish(client_as(users["sa"]), item)
    for url in (f"{BY_SLUG}etag-item/", CONTENT, "/api/v1/public/branches/"):
        cache.clear()
        first = APIClient().get(url)
        again = APIClient().get(url, HTTP_IF_NONE_MATCH=first["ETag"])
        assert again.status_code == 304, url

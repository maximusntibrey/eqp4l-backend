"""BST5.1 (CR17): the store CMS backend: banners, slides, promos, announcement bar, collections, pages;
schedule, draft and preview, validated image upload, rollback, audit, alt text, and the no-leak guarantees on
the public side."""

import io
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from typing import Any

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from audit.models import AuditEvent
from config.append_only import AppendOnlyError
from config.errors import ApiError
from inventory.models import Item, ItemPrice
from shop import cms
from shop.models import CmsBlock, CmsRevision
from tests import factories
from tests.api import call, client_as

pytestmark = pytest.mark.django_db
BLOCKS = "/api/v1/cms/blocks/"
CONTENT = "/api/v1/public/content/"


@pytest.fixture(autouse=True)
def _media(settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = tmp_path
    cache.clear()


@pytest.fixture
def wsa(make_user: Any) -> Any:
    return make_user("website_admin")


def png(size: tuple[int, int] = (4, 4), name: str = "x.png") -> SimpleUploadedFile:
    buf = io.BytesIO()
    Image.new("RGB", size, "blue").save(buf, "PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


def make(client: Any, kind: str = "banner", **over: Any) -> dict[str, Any]:
    body = {"kind": kind, "title": "Big sale", "link_url": "/shop", **over}
    if kind == "page":
        body = {"kind": "page", "slug": "returns", "title": "Returns", "body": "Text", **over}
    if kind == "announcement":
        body = {"kind": "announcement", "body": "Free setup this week", **over}
    if kind == "collection":
        body = {"kind": "collection", "slug": "new-arrivals", "title": "New", **over}
    r = call(client, "post", BLOCKS, body)
    assert r.status_code == 201, r.content
    return dict(r.json())


def publish(client: Any, block: dict[str, Any], **body: Any) -> Any:
    return call(client, "post", f"{BLOCKS}{block['id']}/publish/", body)


def live(client: Any | None = None) -> dict[str, Any]:
    cache.clear()
    return dict((client or APIClient()).get(CONTENT).json())


# ---- permissions ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["sa", "wsa"])
def test_super_admin_and_website_admin_manage_content(who: str, users: dict[str, Any], wsa: Any) -> None:
    client = client_as(wsa if who == "wsa" else users[who])
    block = make(client)
    assert block["status"] == "draft" and block["live_state"] == "draft" and block["version"] == 1
    assert client.get(BLOCKS).json()["count"] == 1
    assert client.get(f"{BLOCKS}{block['id']}/").json()["title"] == "Big sale"


@pytest.mark.parametrize("who", ["wa", "ba", "fs", "cw"])
def test_every_other_role_is_refused_everywhere(who: str, users: dict[str, Any]) -> None:
    block = make(client_as(users["sa"]))
    client = client_as(users[who])
    base = f"{BLOCKS}{block['id']}/"
    assert client.get(BLOCKS).status_code == 403 and client.get(base).status_code == 403
    for suffix, body in (
        ("", {"version": 1, "title": "x"}),
        ("publish/", {}),
        ("unpublish/", {}),
        ("rollback/", {}),
        ("preview-link/", {}),
    ):
        method = "patch" if suffix == "" else "post"
        assert call(client, method, base + suffix, body).status_code == 403, suffix
    assert call(client, "post", BLOCKS, {"kind": "banner", "title": "x"}).status_code == 403
    assert call(client, "delete", f"{base}image/").status_code == 403
    assert client.get(f"{base}revisions/").status_code == 403
    assert CmsBlock.objects.count() == 1


def test_anonymous_cannot_edit() -> None:
    assert APIClient().get(BLOCKS).status_code in (401, 403)


# ---- create and validate ----------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["banner", "slide", "promo", "announcement", "collection", "page"])
def test_every_kind_can_be_created_as_a_draft(kind: str, users: dict[str, Any]) -> None:
    block = make(client_as(users["sa"]), kind)
    assert block["kind"] == kind and block["status"] == "draft"
    assert CmsRevision.objects.filter(block_id=block["id"], version=1).count() == 1
    assert AuditEvent.objects.filter(action="cms_block_created", target_type="cms_block").count() == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "nonsense"},
        {"kind": "page", "title": "No slug"},
        {"kind": "collection", "title": "No slug"},
        {"kind": "page", "slug": "Bad Slug", "title": "x"},
        {"kind": "page", "slug": "a--b", "title": "x"},
        {"kind": "banner", "link_url": "javascript:alert(1)"},
        {"kind": "banner", "link_url": "//evil.example/x"},
        {"kind": "banner", "link_url": "http://insecure.example"},
        {"kind": "banner", "link_url": "data:text/html,x"},
        {"kind": "banner", "title": "x" * 201},
        {"kind": "banner", "position": -1},
        {"kind": "banner", "seo_title": "x" * 71},
        {"kind": "banner", "item_ids": [1]},
        {},
    ],
)
def test_bad_content_is_the_standard_400(bad: dict[str, Any], users: dict[str, Any]) -> None:
    r = call(client_as(users["sa"]), "post", BLOCKS, bad)
    assert r.status_code == 400 and r.json()["code"] == "validation_error", bad
    assert CmsBlock.objects.count() == 0


@pytest.mark.parametrize("link", ["", "/shop", "/shop/laptops?x=1", "https://payless4laptops.com/about"])
def test_safe_links_are_accepted(link: str, users: dict[str, Any]) -> None:
    assert make(client_as(users["sa"]), link_url=link)["link_url"] == link


def test_a_slug_is_unique_per_kind_but_may_repeat_across_kinds(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    make(sa, "page", slug="about")
    clash = call(sa, "post", BLOCKS, {"kind": "page", "slug": "about", "title": "Again", "body": "x"})
    assert clash.status_code == 409 and clash.json()["code"] == "conflict"
    make(sa, "collection", slug="about")  # another kind: fine
    assert CmsBlock.objects.count() == 2


def test_a_retried_create_makes_one_block(users: dict[str, Any]) -> None:
    sa, key = client_as(users["sa"]), uuid.uuid4()
    body = {"kind": "banner", "title": "Once"}
    a, b = call(sa, "post", BLOCKS, body, key=key), call(sa, "post", BLOCKS, body, key=key)
    assert a.json() == b.json() and CmsBlock.objects.count() == 1


# ---- edit, version, revisions, rollback --------------------------------------------------------------------


def test_edits_need_the_current_version_and_make_a_revision_and_an_audit_row(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    url = f"{BLOCKS}{block['id']}/"
    assert call(sa, "patch", url, {"title": "x"}).status_code == 400  # version required
    assert call(sa, "patch", url, {"version": 9, "title": "x"}).json()["code"] == "version_conflict"
    r = call(sa, "patch", url, {"version": 1, "title": "Bigger sale", "subtitle": "Today"})
    assert r.status_code == 200 and r.json()["version"] == 2 and r.json()["title"] == "Bigger sale"
    assert [rev["version"] for rev in sa.get(f"{url}revisions/").json()["results"]] == [2, 1]
    event = AuditEvent.objects.get(action="cms_block_updated")
    assert event.after_values is not None and sorted(event.after_values["fields"]) == ["subtitle", "title"]
    assert "Bigger" not in json.dumps([event.before_values, event.after_values])


def test_an_edit_that_changes_nothing_makes_no_revision(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    r = call(sa, "patch", f"{BLOCKS}{block['id']}/", {"version": 1, "title": "Big sale"})
    assert r.status_code == 200 and r.json()["version"] == 1
    assert CmsRevision.objects.count() == 1


def test_rollback_restores_the_previous_version_as_a_new_revision(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    url = f"{BLOCKS}{block['id']}/"
    call(sa, "patch", url, {"version": 1, "title": "Second"})
    call(sa, "patch", url, {"version": 2, "title": "Third"})
    back = call(sa, "post", f"{url}rollback/", {})
    assert back.status_code == 200 and back.json()["title"] == "Second" and back.json()["version"] == 4
    again = call(sa, "post", f"{url}rollback/", {"version": 1})
    assert again.json()["title"] == "Big sale" and again.json()["version"] == 5
    assert CmsRevision.objects.filter(block_id=block["id"]).count() == 5
    assert AuditEvent.objects.filter(action="cms_block_rolled_back").count() == 2


def test_rollback_keeps_the_publish_state_and_refuses_when_there_is_nothing_to_go_back_to(
    users: dict[str, Any],
) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    url = f"{BLOCKS}{block['id']}/"
    assert call(sa, "post", f"{url}rollback/", {}).status_code == 409
    publish(sa, block)
    call(sa, "patch", url, {"version": 1, "title": "Edited"})
    r = call(sa, "post", f"{url}rollback/", {})
    assert r.json()["status"] == "published" and r.json()["title"] == "Big sale"
    for bad in ({"version": 99}, {"version": r.json()["version"]}):
        assert call(sa, "post", f"{url}rollback/", bad).status_code == 409
    assert call(sa, "post", f"{BLOCKS}99999/rollback/", {}).status_code == 404


def test_revisions_cannot_be_changed_or_deleted(users: dict[str, Any]) -> None:
    make(client_as(users["sa"]))
    rev = CmsRevision.objects.get()
    with pytest.raises(AppendOnlyError):
        rev.save()
    with pytest.raises(AppendOnlyError):
        rev.delete()
    with pytest.raises(AppendOnlyError):
        CmsRevision.objects.filter(pk=rev.pk).update(reason="x")


def test_revisions_are_append_only_in_the_database(users: dict[str, Any]) -> None:
    from django.db import DatabaseError, transaction

    make(client_as(users["sa"]))
    for sql in ("UPDATE shop_cmsrevision SET version = 9", "DELETE FROM shop_cmsrevision"):
        with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cur:
            cur.execute(sql)


def test_there_is_no_delete_of_a_block(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    assert call(sa, "delete", f"{BLOCKS}{block['id']}/").status_code == 405


# ---- publish, schedule, preview ----------------------------------------------------------------------------


def test_a_draft_is_not_public_until_published(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    assert live()["banners"] == []
    r = publish(sa, block)
    assert r.status_code == 200 and r.json()["live_state"] == "live"
    assert [b["title"] for b in live()["banners"]] == ["Big sale"]
    un = call(sa, "post", f"{BLOCKS}{block['id']}/unpublish/", {})
    assert un.json()["status"] == "draft" and live()["banners"] == []
    assert call(sa, "post", f"{BLOCKS}{block['id']}/unpublish/", {}).status_code == 409
    assert {"cms_block_published", "cms_block_unpublished"} <= set(
        AuditEvent.objects.values_list("action", flat=True)
    )


def test_a_scheduled_block_goes_live_in_its_window_only(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    now = timezone.now()
    r = publish(
        sa,
        block,
        starts_at=(now + timedelta(days=1)).isoformat(),
        ends_at=(now + timedelta(days=2)).isoformat(),
    )
    assert r.json()["live_state"] == "scheduled" and live()["banners"] == []
    CmsBlock.objects.filter(pk=block["id"]).update(
        starts_at=now - timedelta(hours=1), ends_at=now + timedelta(hours=1)
    )
    assert [b["id"] for b in live()["banners"]] == [block["id"]]
    CmsBlock.objects.filter(pk=block["id"]).update(
        starts_at=now - timedelta(days=2), ends_at=now - timedelta(days=1)
    )
    assert live()["banners"] == []
    assert sa.get(BLOCKS, {"live_state": "expired"}).json()["count"] == 1


@pytest.mark.parametrize("window", ["end_before_start", "end_in_past"])
def test_a_bad_window_is_400(window: str, users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    now = timezone.now()
    body = (
        {"starts_at": (now + timedelta(days=2)).isoformat(), "ends_at": (now + timedelta(days=1)).isoformat()}
        if window == "end_before_start"
        else {"ends_at": (now - timedelta(days=1)).isoformat()}
    )
    assert publish(sa, block, **body).status_code == 400
    assert CmsBlock.objects.get(pk=block["id"]).status == "draft"


@pytest.mark.parametrize(
    ("kind", "body"),
    [("page", {"body": ""}), ("announcement", {"body": ""}), ("banner", {"title": ""})],
)
def test_incomplete_content_cannot_be_published(
    kind: str, body: dict[str, Any], users: dict[str, Any]
) -> None:
    sa = client_as(users["sa"])
    block = make(sa, kind, **body)
    r = publish(sa, block)
    assert r.status_code == 409 and r.json()["code"] == "content_incomplete"


def test_a_published_block_cannot_be_edited_into_an_incomplete_one(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    publish(sa, block)
    r = call(sa, "patch", f"{BLOCKS}{block['id']}/", {"version": 1, "title": ""})
    assert r.status_code == 409 and r.json()["code"] == "content_incomplete"
    assert CmsBlock.objects.get(pk=block["id"]).title == "Big sale"


def test_the_preview_link_shows_a_draft_to_whoever_holds_it(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa, "page", slug="privacy", title="Privacy", body="Draft text")
    made = call(sa, "post", f"{BLOCKS}{block['id']}/preview-link/", {})
    assert made.status_code == 201
    token = made.json()["token"]
    anon = APIClient()
    r = anon.get(f"/api/v1/public/preview/{token}/")
    assert r.status_code == 200 and r.json()["body"] == "Draft text" and r["Cache-Control"] == "no-store"
    assert anon.get("/api/v1/public/pages/privacy/").status_code == 404  # still not live
    assert token not in CmsBlock.objects.get(pk=block["id"]).preview_hash
    assert anon.get("/api/v1/public/preview/not-a-token/").status_code == 404


def test_a_new_preview_link_replaces_the_old_and_it_expires(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    url = f"{BLOCKS}{block['id']}/preview-link/"
    first = call(sa, "post", url, {}).json()["token"]
    second = call(sa, "post", url, {}).json()["token"]
    anon = APIClient()
    assert anon.get(f"/api/v1/public/preview/{first}/").status_code == 404
    assert anon.get(f"/api/v1/public/preview/{second}/").status_code == 200
    CmsBlock.objects.filter(pk=block["id"]).update(preview_expires_at=timezone.now() - timedelta(minutes=1))
    assert anon.get(f"/api/v1/public/preview/{second}/").status_code == 404


def test_a_retried_preview_request_shows_the_same_link(users: dict[str, Any]) -> None:
    sa, key = client_as(users["sa"]), uuid.uuid4()
    block = make(sa)
    url = f"{BLOCKS}{block['id']}/preview-link/"
    a, b = call(sa, "post", url, {}, key=key), call(sa, "post", url, {}, key=key)
    assert a.json()["token"] == b.json()["token"]
    assert AuditEvent.objects.filter(action="cms_preview_link_created").count() == 1


# ---- announcement, pages, collections ----------------------------------------------------------------------


def test_the_announcement_bar_shows_one_message(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    a, b = make(sa, "announcement", body="First"), make(sa, "announcement", body="Second", position=5)
    publish(sa, a), publish(sa, b)
    assert live()["announcement"]["body"] == "First"  # lowest position wins; the storefront shows one
    assert live(client_as(users["sa"]))["announcement"] is not None


def test_static_pages_are_read_by_slug_and_listed_without_their_body(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    page = make(sa, "page", slug="terms", title="Terms", body="All the terms")
    publish(sa, page)
    anon = APIClient()
    one = anon.get("/api/v1/public/pages/terms/").json()
    assert one["body"] == "All the terms" and one["slug"] == "terms"
    listed = live()["pages"]
    assert [p["slug"] for p in listed] == ["terms"] and listed[0]["body"] == ""
    assert anon.get("/api/v1/public/pages/missing/").status_code == 404
    call(sa, "post", f"{BLOCKS}{page['id']}/unpublish/", {})
    cache.clear()
    assert anon.get("/api/v1/public/pages/terms/").status_code == 404


def shop_item(sku: str, *, web: bool = True, price: str | None = "1000.00", status: str = "active") -> Item:
    item = Item.objects.create(
        sku=sku,
        name=f"Laptop {sku}",
        category=factories.category("Laptop"),
        status=status,
        show_on_website=web,
    )
    if price:
        ItemPrice.objects.create(item=item, min_price=Decimal("700.00"), max_price=Decimal(price))
    return item


def test_a_collection_shows_only_published_items_in_order_with_the_maximum_price(
    users: dict[str, Any],
) -> None:
    sa = client_as(users["sa"])
    a, b = shop_item("C-1"), shop_item("C-2", price="2500.00")
    hidden, draft, noprice = (
        shop_item("C-H", web=False),
        shop_item("C-D", status="draft"),
        shop_item("C-N", price=None),
    )
    block = make(sa, "collection", item_ids=[b.pk, hidden.pk, a.pk, draft.pk, noprice.pk])
    assert block["item_ids"] == [b.pk, hidden.pk, a.pk, draft.pk, noprice.pk]
    publish(sa, block)
    rows = live()["collections"][0]["items"]
    assert [r["sku"] for r in rows] == ["C-2", "C-1"] and rows[0]["max_price"] == "2500.00"
    text = json.dumps(live())
    for secret in ("C-H", "C-D", "C-N", "min_price", "700.00", "cost"):
        assert secret not in text


def test_collection_items_are_validated(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    item = shop_item("V-1")
    for ids in ([999999], [item.pk, item.pk], list(range(1, 30))):
        r = call(
            sa, "post", BLOCKS, {"kind": "collection", "slug": f"c{len(ids)}", "title": "x", "item_ids": ids}
        )
        assert r.status_code == 400, ids
    block = make(sa, "collection", item_ids=[item.pk])
    other = shop_item("V-2")
    r = call(sa, "patch", f"{BLOCKS}{block['id']}/", {"version": 1, "item_ids": [other.pk, item.pk]})
    assert r.json()["item_ids"] == [other.pk, item.pk] and r.json()["version"] == 2
    back = call(sa, "post", f"{BLOCKS}{block['id']}/rollback/", {})
    assert back.json()["item_ids"] == [item.pk]


def test_rollback_restores_items_and_the_public_side_still_hides_unpublished_ones(
    users: dict[str, Any],
) -> None:
    sa = client_as(users["sa"])
    first, second = shop_item("G-1"), shop_item("G-2")
    block = make(sa, "collection", item_ids=[first.pk, second.pk])
    call(sa, "patch", f"{BLOCKS}{block['id']}/", {"version": 1, "item_ids": [second.pk]})
    Item.objects.filter(pk=first.pk).update(show_on_website=False)
    back = call(sa, "post", f"{BLOCKS}{block['id']}/rollback/", {})
    assert back.status_code == 200 and back.json()["item_ids"] == [first.pk, second.pk]
    publish(sa, back.json())
    assert [r["sku"] for r in live()["collections"][0]["items"]] == ["G-2"]


# ---- images and alt text -----------------------------------------------------------------------------------


def upload(client: Any, block: dict[str, Any], **data: Any) -> Any:
    return client.post(
        f"{BLOCKS}{block['id']}/image/", data, format="multipart", HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4())
    )


def test_an_image_needs_alt_text_and_is_checked_by_content(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    assert upload(sa, block, image=png()).status_code == 400  # no alt text
    assert upload(sa, block, image=png(), alt_text="   ").status_code == 400
    fake = SimpleUploadedFile("evil.png", b"<script>alert(1)</script>", content_type="image/png")
    assert upload(sa, block, image=fake, alt_text="x").status_code == 400
    assert upload(sa, block, image=png(), alt_text="x" * 201).status_code == 400
    assert CmsBlock.objects.get(pk=block["id"]).image == ""
    r = upload(sa, block, image=png(), alt_text="A blue banner")
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["image_url"].startswith("/media/cms/") and body["image_url"].endswith(".png")
    assert body["alt_text"] == "A blue banner" and body["version"] == 2


def test_an_oversize_image_is_413_and_the_client_file_name_is_never_used(
    users: dict[str, Any], settings: Any
) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    big = SimpleUploadedFile("big.png", b"0" * (5 * 1024 * 1024 + 1), content_type="image/png")
    assert upload(sa, block, image=big, alt_text="x").status_code == 413
    r = upload(sa, block, image=png(name="../../etc/passwd.png"), alt_text="x")
    assert (
        r.status_code == 200 and "passwd" not in r.json()["image_url"] and ".." not in r.json()["image_url"]
    )


def test_alt_text_can_be_edited_but_not_blanked_and_the_image_can_be_removed(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    url = f"{BLOCKS}{block['id']}/image/"
    assert call(sa, "patch", url, {"alt_text": "Needs a picture"}).status_code == 409
    upload(sa, block, image=png(), alt_text="First")
    assert call(sa, "patch", url, {"alt_text": ""}).status_code == 400
    assert call(sa, "patch", url, {"alt_text": "Second"}).json()["alt_text"] == "Second"
    gone = call(sa, "delete", url)
    assert gone.status_code == 200 and gone.json()["image_url"] is None and gone.json()["alt_text"] == ""


def test_the_database_itself_refuses_an_image_without_alt_text(users: dict[str, Any]) -> None:
    from django.db import IntegrityError, transaction

    block = make(client_as(users["sa"]))
    with pytest.raises(IntegrityError), transaction.atomic():
        CmsBlock.objects.filter(pk=block["id"]).update(image="cms/x.png", alt_text="")


def test_an_image_survives_a_rollback_round_trip(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa)
    upload(sa, block, image=png(), alt_text="Picture")
    removed = call(sa, "delete", f"{BLOCKS}{block['id']}/image/").json()
    assert removed["image_url"] is None
    back = call(sa, "post", f"{BLOCKS}{block['id']}/rollback/", {})
    assert back.json()["image_url"] is not None and back.json()["alt_text"] == "Picture"


# ---- the public side never leaks --------------------------------------------------------------------------


def test_public_content_has_no_drafts_no_staff_fields_and_is_cacheable(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    live_block = make(sa, title="Live one")
    make(sa, title="Draft secret")
    publish(sa, live_block)
    cache.clear()
    r = APIClient().get(CONTENT)
    text = r.content.decode()
    assert "Draft secret" not in text
    for staff_field in (
        "created_by",
        "updated_by",
        "preview_hash",
        "version",
        "status",
        "live_state",
        "starts_at",
    ):
        assert staff_field not in text
    assert "max-age=30" in r["Cache-Control"]
    again = APIClient().get(CONTENT, HTTP_IF_NONE_MATCH=r["ETag"])
    assert again.status_code == 304


def test_the_public_content_routes_are_throttled_and_read_only(users: dict[str, Any]) -> None:
    from django.test import override_settings

    rates = {"auth": "20/min", "writes": "240/min", "public": "1/min", "public_key": "1/min"}
    for url in (CONTENT, "/api/v1/public/pages/x/", "/api/v1/public/preview/x/"):
        with override_settings(THROTTLE_RATES=rates):
            cache.clear()
            codes = [APIClient().get(url).status_code for _ in range(2)]
        assert codes[1] == 429, url
        assert APIClient().post(url, {}, format="json").status_code in (403, 405)
    cache.clear()


def test_a_wrong_api_key_is_401_on_the_content_routes() -> None:
    assert APIClient().get(CONTENT, HTTP_X_API_KEY="p4l_nope").status_code == 401


@pytest.mark.django_db(transaction=True)
def test_two_editors_on_the_same_version_exactly_one_wins(users: dict[str, Any]) -> None:
    block = make(client_as(users["sa"]))
    barrier = Barrier(2)
    actor = users["sa"]

    def go(n: int) -> str:
        try:
            barrier.wait()
            cms.update_block(None, actor, block["id"], 1, {"title": f"Editor {n}"})
            return "ok"
        except ApiError as exc:
            return exc.code
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(go, range(2)))
    assert results == ["ok", "version_conflict"]
    assert CmsBlock.objects.get(pk=block["id"]).version == 2


def test_flag_independence_the_store_cms_does_not_depend_on_services(
    settings: Any, users: dict[str, Any]
) -> None:
    settings.SERVICES_ENABLED = False
    assert make(client_as(users["sa"]))["status"] == "draft"


# ---- review fixes: FIX-2 rollback guards, FIX-3 backslash links -----------------------------------------


def test_rollback_to_an_incomplete_revision_of_a_published_block_is_409(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    block = make(sa, "page", body="")  # v1 has no body: a draft may be incomplete
    url = f"{BLOCKS}{block['id']}/"
    assert call(sa, "patch", url, {"version": 1, "body": "Text"}).status_code == 200
    assert publish(sa, block).status_code == 200
    r = call(sa, "post", f"{url}rollback/", {"version": 1})
    assert r.status_code == 409 and r.json()["code"] == "content_incomplete"
    assert CmsBlock.objects.get(pk=block["id"]).body == "Text"
    assert CmsRevision.objects.filter(block_id=block["id"]).count() == 2


def test_rollback_to_a_slug_now_held_by_another_block_is_409_not_500(users: dict[str, Any]) -> None:
    sa = client_as(users["sa"])
    first = make(sa, "page", slug="alpha")
    url = f"{BLOCKS}{first['id']}/"
    assert call(sa, "patch", url, {"version": 1, "slug": "beta"}).status_code == 200
    make(sa, "page", slug="alpha")  # the old slug is free now and taken by another page
    r = call(sa, "post", f"{url}rollback/", {"version": 1})
    assert r.status_code == 409 and r.json()["code"] == "conflict"
    assert CmsBlock.objects.get(pk=first["id"]).slug == "beta"
    assert CmsRevision.objects.filter(block_id=first["id"]).count() == 2


@pytest.mark.parametrize(
    "link",
    [
        "/\\evil.com",
        "/\\\\evil.com",
        "/\\/evil.com",
        "\\\\evil.com",
        "\\/evil.com",
        "/shop\\evil",
        "https://evil.com\\@payless4laptops.com",
        "https://payless4laptops.com\\evil",
        "/\tevil.com",
        "//evil.com",
        "///evil.com",
    ],
)
def test_backslash_and_protocol_relative_links_are_refused(link: str, users: dict[str, Any]) -> None:
    r = call(client_as(users["sa"]), "post", BLOCKS, {"kind": "banner", "title": "x", "link_url": link})
    assert r.status_code == 400 and r.json()["code"] == "validation_error", link
    assert CmsBlock.objects.count() == 0

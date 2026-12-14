# mypy: disable-error-code="index, union-attr, arg-type"
"""B15.8 effective-dated prices (promotions) and B15.9 several pictures per item."""

import io
import uuid
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone
from PIL import Image

from audit.models import AuditEvent
from inventory.models import BranchPrice, Item, ItemImage, ItemPrice, PriceWindow
from inventory.pricing import accra_today, effective_range, effective_ranges
from notifications.models import Notification
from tests import factories
from tests.api import call, client_as
from tests.test_b6_sales import stock
from tests.test_b14_price_audit import at_branch, sell


def day(offset: int) -> str:
    return (accra_today() + timedelta(days=offset)).isoformat()


@pytest.fixture(autouse=True)
def _media(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def item(locations: dict[str, Any]) -> Item:
    row = Item.objects.create(
        sku="SKU-PW", name="Promo item", category=factories.category("Laptop"), status="active"
    )
    ItemPrice.objects.create(item=row, min_price=Decimal("80.00"), max_price=Decimal("100.00"))
    stock(locations["a"], row, 10)
    stock(locations["b"], row, 10)
    return row


def window(client: Any, item: Item, **over: Any) -> Any:
    body = {
        "min_price": "60.00",
        "max_price": "70.00",
        "starts_on": day(0),
        "ends_on": day(3),
        "reason": "Black Friday",
    }
    body.update(over)
    return call(client, "POST", f"/api/v1/items/{item.pk}/price-windows/", body)


# ---- B15.8 --------------------------------------------------------------------------------------------


def test_the_effective_function_honours_the_dates_and_the_precedence(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    a, b = locations["a"].pk, locations["b"].pk
    BranchPrice.objects.create(
        item=item, location=locations["a"], min_price=Decimal("85.00"), max_price=Decimal("95.00"), reason="x"
    )
    mk = lambda **kw: PriceWindow.objects.create(item=item, reason="p", created_by=users["sa"], **kw)  # noqa: E731
    mk(
        location=None,
        min_price=Decimal("50"),
        max_price=Decimal("60"),
        starts_on=accra_today() + timedelta(days=1),
        ends_on=accra_today() + timedelta(days=2),
    )
    # before the window: override and base
    assert effective_range(item.pk, a).source == "branch" and effective_range(item.pk, b).source == "base"
    on = accra_today() + timedelta(days=1)
    first, second = effective_ranges([item.pk], a, on)[item.pk], effective_ranges([item.pk], b, on)[item.pk]
    assert (first.source, first.max_price) == ("promotion", Decimal("60.00")) and second.source == "promotion"
    mk(location=locations["a"], min_price=Decimal("55"), max_price=Decimal("65"), starts_on=on, ends_on=on)
    assert effective_ranges([item.pk], a, on)[item.pk].max_price == Decimal("65.00")  # the branch window wins
    assert effective_ranges([item.pk], b, on)[item.pk].max_price == Decimal("60.00")
    after = accra_today() + timedelta(
        days=3
    )  # the day after the last end date: back to normal, boundary inclusive above
    assert effective_ranges([item.pk], a, accra_today() + timedelta(days=2))[item.pk].max_price == Decimal(
        "60.00"
    )
    assert effective_ranges([item.pk], a, after)[item.pk].source == "branch"
    assert effective_ranges([item.pk], None, on)[item.pk].max_price == Decimal(
        "60.00"
    )  # no branch: the all-branches one
    PriceWindow.objects.update(cancelled_at=timezone.now())
    assert effective_ranges([item.pk], a, on)[item.pk].source == "branch"  # a cancelled window never applies


def test_create_list_and_cancel_with_audit(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    wa = client_as(users["wa"])
    created = window(wa, item, branch_id=locations["a"].pk)
    assert created.status_code == 201, created.content
    data = created.json()
    assert data["status"] == "running" and data["branch_name"] == "Branch A" and data["max_price"] == "70.00"
    assert AuditEvent.objects.get(action="price_window_created").after_values["ends_on"] == day(3)
    assert Notification.objects.filter(type="price_window_created").exists()
    listed = wa.get(f"/api/v1/items/{item.pk}/price-windows/").json()
    assert [w["id"] for w in listed] == [data["id"]]
    gone = call(wa, "DELETE", f"/api/v1/items/{item.pk}/price-windows/{data['id']}/")
    assert gone.status_code == 200 and gone.json()["status"] == "cancelled"
    assert (
        call(wa, "DELETE", f"/api/v1/items/{item.pk}/price-windows/{data['id']}/").status_code == 200
    )  # twice is harmless
    assert AuditEvent.objects.filter(action="price_window_cancelled").count() == 1


def test_a_promotion_changes_what_a_sale_may_charge_and_the_branch_reverts_after_it(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    sa = client_as(users["sa"])
    assert window(sa, item, branch_id=locations["a"].pk).status_code == 201
    ba = at_branch(users, "ba", locations["a"])
    assert sell(ba, item, "65.00").status_code == 201  # below the normal minimum, inside the promotion
    assert sell(ba, item, "75.00").status_code == 400  # above the promotion's maximum
    other = at_branch(users, "fs", locations["b"])
    assert sell(other, item, "65.00").status_code == 400  # another branch keeps the normal range
    PriceWindow.objects.update(
        starts_on=accra_today() - timedelta(days=5), ends_on=accra_today() - timedelta(days=1)
    )
    assert sell(ba, item, "65.00").status_code == 400  # ended: normal range again
    assert sell(ba, item, "85.00").status_code == 201


@pytest.mark.parametrize(
    "over, field",
    [
        ({"starts_on": day(-1)}, "starts_on"),
        ({"ends_on": day(-1)}, "ends_on"),
        ({"ends_on": day(400)}, "ends_on"),
        ({"min_price": "90.00"}, "min_price"),
        ({"min_price": "0.00"}, "min_price"),
        ({"reason": " "}, "reason"),
        ({"branch_id": 999999}, "branch_id"),
    ],
)
def test_bad_window_input_names_the_field(
    over: dict[str, Any], field: str, users: dict[str, Any], item: Item
) -> None:
    response = window(client_as(users["sa"]), item, **over)
    assert response.status_code == 400 and response.json()["errors"][0]["field"] == field
    assert not PriceWindow.objects.exists()


def test_overlapping_promotions_of_the_same_scope_conflict_but_other_scopes_do_not(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    sa = client_as(users["sa"])
    assert window(sa, item, branch_id=locations["a"].pk).status_code == 201
    assert window(sa, item, branch_id=locations["a"].pk, starts_on=day(3), ends_on=day(5)).status_code == 409
    assert window(sa, item, branch_id=locations["a"].pk, starts_on=day(4), ends_on=day(5)).status_code == 201
    assert window(sa, item, branch_id=locations["b"].pk).status_code == 201
    assert window(sa, item).status_code == 201  # all branches


def test_window_permissions(users: dict[str, Any], locations: dict[str, Any], item: Item) -> None:
    for who in ("ba", "cw"):
        assert window(client_as(users[who]), item).status_code == 403
        assert client_as(users[who]).get(f"/api/v1/items/{item.pk}/price-windows/").status_code == 403
    assert window(at_branch(users, "fs", locations["a"]), item).status_code == 403
    assert (
        window(client_as(users["sa"]), item, branch_id=locations["wh"].pk).status_code == 400
    )  # not a branch
    assert (
        call(
            client_as(users["sa"]),
            "POST",
            "/api/v1/items/999999/price-windows/",
            {"min_price": "1.00", "max_price": "2.00", "starts_on": day(0), "ends_on": day(1), "reason": "x"},
        ).status_code
        == 404
    )


def test_an_ended_promotion_cannot_be_cancelled(users: dict[str, Any], item: Item) -> None:
    sa = client_as(users["sa"])
    wid = window(sa, item).json()["id"]
    PriceWindow.objects.filter(pk=wid).update(
        starts_on=accra_today() - timedelta(days=9), ends_on=accra_today() - timedelta(days=2)
    )
    assert call(sa, "DELETE", f"/api/v1/items/{item.pk}/price-windows/{wid}/").status_code == 409
    assert call(sa, "DELETE", f"/api/v1/items/{item.pk}/price-windows/99999/").status_code == 404


def test_the_public_api_shows_the_running_promotion_maximum_only(
    users: dict[str, Any], locations: dict[str, Any], item: Item
) -> None:
    from rest_framework.test import APIClient

    Item.objects.filter(pk=item.pk).update(show_on_website=True)
    window(client_as(users["sa"]), item, branch_id=locations["a"].pk)
    body = APIClient().get("/api/v1/public/items/", {"branch_id": locations["a"].pk}).json()
    assert body["results"][0]["max_price"] == "70.00" and "60.00" not in str(body)
    other = APIClient().get("/api/v1/public/items/", {"branch_id": locations["b"].pk}).json()
    assert other["results"][0]["max_price"] == "100.00"


# ---- B15.9 --------------------------------------------------------------------------------------------


def png(color: str = "red", size: tuple[int, int] = (4, 4)) -> io.BytesIO:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    buf.seek(0)
    buf.name = "p.png"
    return buf


def add(client: Any, item_id: int, file: Any = None, key: Any = None) -> Any:
    return client.post(
        f"/api/v1/items/{item_id}/images/",
        {"image": file or png()},
        format="multipart",
        HTTP_IDEMPOTENCY_KEY=str(key or uuid.uuid4()),
    )


def images(client: Any, item_id: int) -> list[dict[str, Any]]:
    return list(client.get(f"/api/v1/items/{item_id}/images/").json())


def test_upload_list_in_order_and_the_first_is_the_cover(
    users: dict[str, Any], item: Item, settings: Any
) -> None:
    wa = client_as(users["wa"])
    first, second = add(wa, item.pk), add(wa, item.pk, png("blue"))
    assert first.status_code == second.status_code == 201
    rows = images(wa, item.pk)
    assert [r["id"] for r in rows] == [first.json()["id"], second.json()["id"]] and [
        r["position"] for r in rows
    ] == [0, 1]
    assert (Path(settings.MEDIA_ROOT) / rows[0]["url"].removeprefix("/media/")).is_file()
    cover = client_as(users["fs"]).get(f"/api/v1/items/{item.pk}/").json()["image_url"]
    assert cover == rows[0]["url"]
    assert AuditEvent.objects.filter(action="item_image_added").count() == 2


def test_reorder_changes_the_cover_and_needs_every_picture_once(users: dict[str, Any], item: Item) -> None:
    wa = client_as(users["wa"])
    a, b, c = (add(wa, item.pk, png(col)).json()["id"] for col in ("red", "green", "blue"))
    url = f"/api/v1/items/{item.pk}/images/order/"
    done = call(wa, "PUT", url, {"ids": [c, a, b]})
    assert done.status_code == 200 and [r["id"] for r in done.json()] == [c, a, b]
    assert (
        client_as(users["fs"]).get(f"/api/v1/items/{item.pk}/").json()["image_url"] == done.json()[0]["url"]
    )
    for bad in ([a, b], [a, a, b], [a, b, c, 999], []):
        refused = call(wa, "PUT", url, {"ids": bad})
        assert refused.status_code == 400 and refused.json()["errors"][0]["field"] == "ids"
    assert [r["id"] for r in images(wa, item.pk)] == [c, a, b]
    event = AuditEvent.objects.get(action="item_images_reordered")
    assert event.before_values["order"] == [a, b, c] and event.after_values["order"] == [c, a, b]


def test_hide_and_show_move_the_cover_and_hidden_pictures_stay_for_managers_only(
    users: dict[str, Any], item: Item
) -> None:
    wa, fs = client_as(users["wa"]), client_as(users["fs"])
    a, b = (add(wa, item.pk, png(col)).json()["id"] for col in ("red", "green"))
    hid = call(wa, "PATCH", f"/api/v1/items/{item.pk}/images/{a}/", {"is_hidden": True})
    assert hid.status_code == 200 and hid.json()["is_hidden"] is True
    assert [r["id"] for r in images(wa, item.pk)] == [a, b]
    assert [r["id"] for r in images(fs, item.pk)] == [b]  # hidden ones are not shown to others
    assert fs.get(f"/api/v1/items/{item.pk}/").json()["image_url"] == images(fs, item.pk)[0]["url"]
    call(wa, "PATCH", f"/api/v1/items/{item.pk}/images/{a}/", {"is_hidden": False})
    assert [r["id"] for r in images(fs, item.pk)] == [a, b]
    assert AuditEvent.objects.filter(action__in=["item_image_hidden", "item_image_shown"]).count() == 2


def test_an_active_item_keeps_one_visible_picture_and_a_draft_may_hide_all(
    users: dict[str, Any], item: Item
) -> None:
    wa = client_as(users["wa"])
    only = add(wa, item.pk).json()["id"]
    refused = call(wa, "PATCH", f"/api/v1/items/{item.pk}/images/{only}/", {"is_hidden": True})
    assert refused.status_code == 409 and ItemImage.objects.get().is_hidden is False
    Item.objects.filter(pk=item.pk).update(status="draft")
    assert (
        call(wa, "PATCH", f"/api/v1/items/{item.pk}/images/{only}/", {"is_hidden": True}).status_code == 200
    )
    assert (
        Item.objects.get(pk=item.pk).image == ""
    )  # no visible picture: the activation rule blocks activation again


def test_limits_types_and_unknown_items(users: dict[str, Any], item: Item) -> None:
    wa = client_as(users["wa"])
    for _ in range(8):
        assert add(wa, item.pk).status_code == 201
    over = add(wa, item.pk)
    assert over.status_code == 409 and ItemImage.objects.count() == 8
    other = Item.objects.create(sku="SKU-2", name="Other", category=item.category, status="draft")
    fake = io.BytesIO(b"<?php ?>")
    fake.name = "p.png"
    assert add(wa, other.pk, fake).status_code == 400
    big = io.BytesIO(b"\x89PNG" + b"0" * (5 * 1024 * 1024 + 1))
    big.name = "b.png"
    assert add(wa, other.pk, big).status_code == 413
    assert add(wa, 999999).status_code == 404
    assert call(wa, "PATCH", f"/api/v1/items/{other.pk}/images/999/", {"is_hidden": True}).status_code == 404


def test_image_permissions_and_discontinued_items(
    users: dict[str, Any], item: Item, locations: dict[str, Any]
) -> None:
    for who in ("ba", "cw"):
        assert add(client_as(users[who]), item.pk).status_code == 403
        assert (
            call(
                client_as(users[who]), "PUT", f"/api/v1/items/{item.pk}/images/order/", {"ids": []}
            ).status_code
            == 403
        )
    assert add(at_branch(users, "fs", locations["a"]), item.pk).status_code == 403
    sa = client_as(users["sa"])
    assert add(sa, item.pk).status_code == 201
    Item.objects.filter(pk=item.pk).update(status="discontinued")
    assert add(sa, item.pk).status_code == 409


def test_the_legacy_single_upload_makes_the_new_picture_the_cover_and_hides_the_rest(
    users: dict[str, Any], item: Item
) -> None:
    wa = client_as(users["wa"])
    old = add(wa, item.pk).json()["id"]
    done = wa.put(
        f"/api/v1/items/{item.pk}/image/",
        {"image": png("blue")},
        format="multipart",
        HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
    )
    assert done.status_code == 200
    rows = images(wa, item.pk)
    assert len(rows) == 2 and rows[0]["id"] != old and rows[0]["is_hidden"] is False
    assert next(r for r in rows if r["id"] == old)["is_hidden"] is True
    assert done.json()["image_url"] == rows[0]["url"]


def test_the_public_api_lists_the_visible_pictures_in_order(users: dict[str, Any], item: Item) -> None:
    from rest_framework.test import APIClient

    Item.objects.filter(pk=item.pk).update(show_on_website=True)
    wa = client_as(users["wa"])
    a, b = (add(wa, item.pk, png(c)).json() for c in ("red", "green"))
    call(wa, "PATCH", f"/api/v1/items/{item.pk}/images/{a['id']}/", {"is_hidden": True})
    shown = APIClient().get("/api/v1/public/items/").json()["results"][0]
    assert shown["image_urls"] == [b["url"]] and shown["image_url"] == b["url"]


@pytest.mark.django_db
def test_the_migration_backfill_turns_each_single_image_into_a_picture() -> None:
    import importlib

    from django.apps import apps

    module = importlib.import_module("inventory.migrations.0021_b15_9_backfill_item_images")
    row = Item.objects.create(
        sku="SKU-OLD",
        name="Old",
        category=factories.category("Laptop"),
        status="draft",
        image="items/old.png",
    )
    Item.objects.create(sku="SKU-NONE", name="None", category=row.category, status="draft")
    module.forwards(apps, None)
    assert [(i.item_id, i.path, i.position) for i in ItemImage.objects.all()] == [
        (row.pk, "items/old.png", 0)
    ]

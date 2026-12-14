"""Item API rules (B4.1, B4.2; PERMISSION_TABLE rows 13-16, 43).

Items start as Draft; Draft -> Active needs the image and every required field; Active -> Discontinued is
final. Cost is never read here: it lives in ItemCost and only the cost serializers touch it. Audit events:
item_created, item_updated, item_status_changed, item_image_set, price_range_changed.
"""

import re
import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.db.models import QuerySet
from django.http import HttpRequest
from PIL import Image, UnidentifiedImageError
from rest_framework.exceptions import ValidationError

from accounts.models import LoginIdSequence, User
from audit.services import record_event
from config.errors import ApiError
from inventory.category_services import (
    ensure_locked_attributes,
    missing_required,
    require_locked_values,
    validate_attribute_values,
)
from inventory.item_search import apply_attribute_filters, text_search
from inventory.models import Category, Item, ItemImage, ItemPrice, ItemStatus
from inventory.pricing import audit_base_range_change, resolve_base_range, save_base_range
from roles.permissions import require_action
from roles.services import active_role
from sales.models import SaleLine
from stock_ledger.models import StockMovement
from transfers.models import DispatchLine
from warehouse.models import GoodsReceiptLine

REQUIRED_ON_CREATE = ("category_id",)  # B18.1: the name and brand are required attributes, checked in _clean
MAX_IMAGE_BYTES = 5 * 1024 * 1024
IMAGE_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}


def money(value: Decimal | None) -> str | None:
    """GHS with exactly 2 decimals (average cost is stored at 4 dp, shown at 2 dp)."""
    return None if value is None else str(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _role(actor: User) -> str:
    return active_role(actor) or ""


def _audit(request: HttpRequest, actor: User, action: str, item: Item, **values: Any) -> None:
    record_event(
        action,
        request=request,
        actor=actor,
        actor_role=_role(actor),
        target_type="item",
        target_ref=item.sku,
        **values,
    )


def snapshot(item: Item) -> dict[str, Any]:
    price = ItemPrice.objects.filter(item=item).values_list("min_price", "max_price").first()
    return {
        "sku": item.sku,
        "name": item.name,
        "category_id": item.category_id,
        "description": item.description,
        "status": item.status,
        "dynamic_attributes": item.dynamic_attributes,
        "show_on_website": item.show_on_website,
        "search_keywords": item.search_keywords,
        "min_price": money(price[0]) if price else None,
        "max_price": money(price[1]) if price else None,
    }


def _audit_price_change(
    request: HttpRequest, actor: User, item: Item, before: dict[str, Any] | None, after: dict[str, Any]
) -> None:
    """B14.6 (CR6, CR4): one event whenever the base range changes (who, item, old and new range)."""
    old = None if before is None else (before["min_price"], before["max_price"])
    audit_base_range_change(request, actor, item, old, (after["min_price"], after["max_price"]))


# ---- queries --------------------------------------------------------------------------------------------


def item_queryset() -> QuerySet[Item]:
    return Item.objects.select_related("price", "cost").order_by("id")


def search_items(params: dict[str, Any], query: Any = None) -> QuerySet[Item]:
    """Text, status, category and attribute filters (item_search); `query` is the raw query string."""
    qs = item_queryset()
    if params.get("q"):
        qs = text_search(qs, params["q"])
    for field in ("status", "category_id"):
        if params.get(field) not in (None, ""):
            qs = qs.filter(**{field: params[field]})
    if query is not None:
        qs = apply_attribute_filters(qs, query, params.get("category_id"))
    return qs


def item_in_use(item: Item) -> bool:
    """True once the item appears in any transaction: SKU is then immutable (ERD s5)."""
    return any(
        model.objects.filter(item=item).exists()
        for model in (StockMovement, DispatchLine, SaleLine, GoodsReceiptLine)
    )


# ---- validation -----------------------------------------------------------------------------------------


def _clean(data: dict[str, Any], item: Item | None) -> dict[str, Any]:
    """Resolve and check references and key specs; returns the model fields to set."""
    skipped = ("min_price", "max_price", "dynamic_attributes")
    changes = {k: v for k, v in data.items() if k not in skipped}
    category = item.category if item else None
    if "category_id" in changes:
        category = Category.objects.filter(pk=changes.pop("category_id")).first()
        if category is None:
            raise ApiError(400, "validation_error", "Choose a category.", "category_id")
        if not category.is_active and (item is None or item.category_id != category.pk):
            raise ApiError(400, "validation_error", "Choose an active category.", "category_id")
        changes["category"] = category
    if category is None:
        raise ApiError(400, "validation_error", "Choose a category.", "category_id")
    if "dynamic_attributes" in data or item is None or category != item.category:
        # a category change drops the old values: they belong to another schema
        same = item is not None and category == item.category
        ensure_locked_attributes(
            category
        )  # B18.1: a category made before CR18 gets Name and Brand on first use
        changes["dynamic_attributes"] = validate_attribute_values(
            category, data.get("dynamic_attributes", {}), item.dynamic_attributes if same and item else None
        )
        require_locked_values(
            category, changes["dynamic_attributes"]
        )  # Name and Brand are typed, never blank
    if "sku" in changes:
        sku = changes["sku"].strip()
        clash = Item.objects.filter(sku__iexact=sku)
        if item is not None:
            clash = clash.exclude(pk=item.pk)
        if clash.exists():
            raise ApiError(409, "conflict", "That SKU is already in use.", "sku")
        changes["sku"] = sku
    return changes


def duplicate_warnings(item: Item) -> list[dict[str, Any]]:
    """Near-identical name in the same category (letters and digits only, any case). Never blocks."""

    def norm(text: str) -> str:
        return re.sub(r"[^a-z0-9]", "", text.lower())

    twins = Item.objects.filter(category_id=item.category_id).exclude(pk=item.pk)
    return [
        {
            "code": "duplicate_name_model",
            "message": f"{other.sku} has the same name.",
            "item_id": other.pk,
        }
        for other in twins
        if norm(other.name) == norm(item.name)
    ]


def _next_sku() -> str:
    """SKU-000001 style, from the same never-decreasing counter table as login IDs (prefix SKU)."""
    while True:
        with transaction.atomic():
            seq, _ = LoginIdSequence.objects.select_for_update().get_or_create(prefix="SKU")
            seq.last_number += 1
            seq.save(update_fields=["last_number"])
        sku = f"SKU-{seq.last_number:06d}"
        if not Item.objects.filter(sku__iexact=sku).exists():  # an imported SKU may already hold the number
            return sku


def _sets_price(data: dict[str, Any]) -> bool:
    return "min_price" in data or "max_price" in data


# ---- item operations ------------------------------------------------------------------------------------


def create_item(request: HttpRequest, actor: User, data: dict[str, Any]) -> tuple[Item, list[dict[str, Any]]]:
    require_action(actor, "items.manage")
    if _sets_price(data):
        require_action(actor, "prices.manage")  # M2: SA and WA by role
    for field in REQUIRED_ON_CREATE:
        if field not in data:
            raise ApiError(400, "validation_error", "This field is required.", field)
    try:
        with transaction.atomic():
            fields = _clean(data, None)
            fields["sku"] = fields.get("sku") or _next_sku()
            fields["name"] = fields["dynamic_attributes"]["name"]  # B18.1: the typed Name is the item name
            item = Item.objects.create(status=ItemStatus.DRAFT, created_by=actor, updated_by=actor, **fields)
            save_base_range(item, resolve_base_range(data, None), actor)
            _audit(request, actor, "item_created", item, after=snapshot(item))
            if _sets_price(data):
                _audit_price_change(request, actor, item, None, snapshot(item))
    except IntegrityError:  # a concurrent create took the SKU first
        raise ApiError(409, "conflict", "That SKU is already in use.", "sku") from None
    return item, duplicate_warnings(item)


def _locked(item_id: int) -> Item:
    item = Item.objects.select_for_update().filter(pk=item_id).first()
    if item is None:
        raise ApiError(404, "not_found", "No such item.")
    return item


def update_item(
    request: HttpRequest, actor: User, item_id: int, data: dict[str, Any]
) -> tuple[Item, list[dict[str, Any]]]:
    require_action(actor, "items.manage")
    if _sets_price(data):
        require_action(actor, "prices.manage")
    try:
        with transaction.atomic():
            item = _locked(item_id)
            if item.status == ItemStatus.DISCONTINUED:
                raise ApiError(409, "conflict", "A discontinued item cannot be edited.")
            before = snapshot(item)
            fields = _clean(data, item)
            if fields.get("sku", item.sku) != item.sku and item_in_use(item):
                raise ApiError(400, "validation_error", "The SKU cannot change once the item is used.", "sku")
            if "dynamic_attributes" in fields:  # B18.1: the typed Name is the item name
                fields["name"] = fields["dynamic_attributes"]["name"]
            for name, value in fields.items():
                setattr(item, name, value)
            item.updated_by = actor
            item.save()
            save_base_range(item, resolve_base_range(data, item), actor)
            _audit(request, actor, "item_updated", item, before=before, after=snapshot(item))
            _audit_price_change(request, actor, item, before, snapshot(item))
    except IntegrityError:
        raise ApiError(409, "conflict", "That SKU is already in use.", "sku") from None
    return item, duplicate_warnings(item)


def set_status(request: HttpRequest, actor: User, item_id: int, status: str) -> Item:
    require_action(actor, "items.manage")
    with transaction.atomic():
        item = _locked(item_id)
        allowed: dict[str, str] = {"draft": "active", "active": "discontinued"}
        if allowed.get(item.status) != status:
            raise ApiError(409, "conflict", f"A {item.status} item cannot become {status}.")
        if status == ItemStatus.ACTIVE:
            _require_complete(item)
        before = snapshot(item)
        item.status, item.updated_by = status, actor
        item.save(update_fields=["status", "updated_by", "updated_at"])
        _audit(request, actor, "item_status_changed", item, before=before, after=snapshot(item))
    return item


def _require_complete(item: Item) -> None:
    errors: dict[str, Any] = {}
    if not item.image:
        errors["image"] = ["Upload the item image first."]
    absent = missing_required(item.category, item.dynamic_attributes)
    if absent:
        errors["dynamic_attributes"] = absent
    if errors:
        raise ValidationError(errors)


def check_image_upload(upload: Any) -> str:
    """The file extension for a valid upload: JPEG, PNG or WebP by content, at most 5 MB."""
    if upload.size > MAX_IMAGE_BYTES:
        raise ApiError(413, "file_too_large", "The image is larger than 5 MB.", "image")
    try:
        with Image.open(upload) as picture:
            picture.verify()
            extension = IMAGE_FORMATS.get(picture.format or "")
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
        extension = None
    if extension is None:
        raise ApiError(400, "validation_error", "Upload a JPEG, PNG or WebP image.", "image")
    upload.seek(0)
    return extension


def sync_cover(item: Item) -> None:
    """`Item.image` names the first visible picture ("" when none): the one place that rule lives (B15.9)."""
    first = item.images.filter(is_hidden=False).order_by("position", "id").first()
    item.image = first.path if first else ""


def store_image(request: HttpRequest, actor: User, item_id: int, upload: Any) -> Item:
    """The legacy single-image upload, kept for the existing client (B15.9 replaces it with /images/): the new
    picture becomes the cover and the earlier pictures are hidden (never deleted, BE 3.6). The client
    file name
    is never used."""
    require_action(actor, "items.manage")
    extension = check_image_upload(upload)
    with transaction.atomic():
        item = _locked(item_id)
        if item.status == ItemStatus.DISCONTINUED:
            raise ApiError(409, "conflict", "A discontinued item cannot be edited.")
        before = item.image
        # shortcut: the old file stays on disk (images are removed from view, not deleted, BE 3.6)
        name = default_storage.save(
            f"items/{item.pk}-{uuid.uuid4().hex}.{extension}", ContentFile(upload.read())
        )
        try:
            first = item.images.order_by("position", "id").first()
            item.images.filter(is_hidden=False).update(is_hidden=True)
            ItemImage.objects.create(
                item=item, path=name, position=(first.position - 1) if first else 0, created_by=actor
            )
            item.image = name
            item.updated_by = actor
            item.save(update_fields=["image", "updated_by", "updated_at"])
            _audit(request, actor, "item_image_set", item, before={"image": before}, after={"image": name})
        except BaseException:
            default_storage.delete(name)  # the transaction rolls back, so the new file must not outlive it
            raise
    return item


# ---- several pictures per item (B15.9, CR1) -----------------------------------------------------------

MAX_IMAGES = 8


def add_image(request: HttpRequest, actor: User, item_id: int, upload: Any) -> ItemImage:
    """Add a picture at the end of the item's pictures (at most 8, 5 MB each)."""
    require_action(actor, "items.manage")
    extension = check_image_upload(upload)
    with transaction.atomic():
        item = _locked(item_id)
        if item.status == ItemStatus.DISCONTINUED:
            raise ApiError(409, "conflict", "A discontinued item cannot be edited.")
        pictures = list(item.images.order_by("position", "id"))
        if len(pictures) >= MAX_IMAGES:
            raise ApiError(409, "conflict", f"An item has at most {MAX_IMAGES} pictures.", "image")
        name = default_storage.save(
            f"items/{item.pk}-{uuid.uuid4().hex}.{extension}", ContentFile(upload.read())
        )
        try:
            row = ItemImage.objects.create(
                item=item,
                path=name,
                position=(pictures[-1].position + 1) if pictures else 0,
                created_by=actor,
            )
            before = item.image
            sync_cover(item)
            item.updated_by = actor
            item.save(update_fields=["image", "updated_by", "updated_at"])
            _audit(
                request,
                actor,
                "item_image_added",
                item,
                before={"cover": before},
                after={"image_id": row.pk, "cover": item.image, "count": len(pictures) + 1},
            )
        except BaseException:
            default_storage.delete(name)
            raise
    return row


def reorder_images(request: HttpRequest, actor: User, item_id: int, ids: list[int]) -> list[ItemImage]:
    """Put the item's pictures in the given order: the list must name every picture of the item exactly
    once."""
    require_action(actor, "items.manage")
    with transaction.atomic():
        item = _locked(item_id)
        current = list(item.images.order_by("position", "id"))
        if sorted(ids) != sorted(r.pk for r in current) or len(set(ids)) != len(ids):
            raise ApiError(400, "validation_error", "List every picture of this item exactly once.", "ids")
        by_id = {r.pk: r for r in current}
        before = [r.pk for r in current]
        for position, image_id in enumerate(ids):
            row = by_id[image_id]
            if row.position != position:
                row.position = position
                row.save(update_fields=["position"])
        cover_before = item.image
        sync_cover(item)
        if before != ids:
            item.updated_by = actor
            item.save(update_fields=["image", "updated_by", "updated_at"])
            _audit(
                request,
                actor,
                "item_images_reordered",
                item,
                before={"order": before, "cover": cover_before},
                after={"order": ids, "cover": item.image},
            )
    return list(item.images.order_by("position", "id"))


def set_image_hidden(
    request: HttpRequest, actor: User, item_id: int, image_id: int, hidden: bool
) -> ItemImage:
    """Hide a picture (kept, not shown) or show it again. An Active item keeps at least one visible
    picture."""
    require_action(actor, "items.manage")
    with transaction.atomic():
        item = _locked(item_id)
        row = item.images.select_for_update().filter(pk=image_id).first()
        if row is None:
            raise ApiError(404, "not_found", "No such picture.")
        if row.is_hidden == hidden:
            return row
        last_visible = not item.images.filter(is_hidden=False).exclude(pk=row.pk).exists()
        if hidden and item.status == ItemStatus.ACTIVE and last_visible:
            raise ApiError(409, "conflict", "An active item needs at least one visible picture.", "is_hidden")
        row.is_hidden = hidden
        row.save(update_fields=["is_hidden"])
        before = item.image
        sync_cover(item)
        item.updated_by = actor
        item.save(update_fields=["image", "updated_by", "updated_at"])
        _audit(
            request,
            actor,
            "item_image_hidden" if hidden else "item_image_shown",
            item,
            before={"image_id": row.pk, "is_hidden": not hidden, "cover": before},
            after={"image_id": row.pk, "is_hidden": hidden, "cover": item.image},
        )
    return row

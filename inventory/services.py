"""Item API rules (B4.1, B4.2; PERMISSION_TABLE rows 13-16, 43).

Items start as Draft; Draft -> Active needs the image and every required field; Active -> Discontinued is
final. Cost is never read here: it lives in ItemCost and only the cost serializers touch it. Audit events:
item_created, item_updated, item_status_changed, item_image_set, brand_created, brand_updated.
"""

import re
import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet
from django.http import HttpRequest
from PIL import Image, UnidentifiedImageError
from rest_framework.exceptions import ValidationError

from accounts.models import LoginIdSequence, User
from audit.services import record_event
from config.errors import ApiError
from inventory.category_services import derive_item_name, missing_required, validate_attribute_values
from inventory.models import Brand, Category, Item, ItemPrice, ItemStatus
from inventory.pricing import resolve_base_range, save_base_range
from roles.permissions import require_action
from roles.services import active_role
from sales.models import SaleLine
from stock_ledger.models import StockMovement
from transfers.models import DispatchLine
from warehouse.models import GoodsReceiptLine

REQUIRED_ON_CREATE = ("category_id",)  # B13.21: no name; B13.20: the brand is optional until B14.3
DEFAULT_BRAND = "Unbranded"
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
        "brand_id": item.brand_id,
        "description": item.description,
        "status": item.status,
        "dynamic_attributes": item.dynamic_attributes,
        "show_on_website": item.show_on_website,
        "search_keywords": item.search_keywords,
        "min_price": money(price[0]) if price else None,
        "max_price": money(price[1]) if price else None,
    }


# ---- queries --------------------------------------------------------------------------------------------


def item_queryset() -> QuerySet[Item]:
    return Item.objects.select_related("brand", "price", "cost").order_by("id")


def search_items(params: dict[str, Any]) -> QuerySet[Item]:
    qs = item_queryset()
    if params.get("q"):
        q = params["q"].strip()
        qs = qs.filter(Q(name__icontains=q) | Q(sku__icontains=q) | Q(brand__name__icontains=q))
    for field in ("status", "category_id", "brand_id"):
        if params.get(field) not in (None, ""):
            qs = qs.filter(**{field: params[field]})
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
    if "brand_id" in changes:
        brand = Brand.objects.filter(pk=changes.pop("brand_id")).first()
        if brand is None or (not brand.is_active and (item is None or item.brand_id != brand.pk)):
            raise ApiError(400, "validation_error", "Choose an active brand.", "brand_id")
        changes["brand"] = brand
    elif item is None:  # the item form no longer asks for a brand: use the placeholder until B14.3 removes it
        changes["brand"] = Brand.objects.get_or_create(name=DEFAULT_BRAND)[0]
    if "dynamic_attributes" in data or item is None or category != item.category:
        # a category change drops the old values: they belong to another schema
        same = item is not None and category == item.category
        changes["dynamic_attributes"] = validate_attribute_values(
            category, data.get("dynamic_attributes", {}), item.dynamic_attributes if same and item else None
        )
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
    """Near-identical name (letters and digits only, any case). Never blocks."""

    def norm(text: str) -> str:
        return re.sub(r"[^a-z0-9]", "", text.lower())

    twins = Item.objects.filter(brand=item.brand).exclude(pk=item.pk)
    return [
        {
            "code": "duplicate_name_model",
            "message": f"{other.sku} has the same name and brand.",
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
            fields["name"] = derive_item_name(fields["category"], fields["dynamic_attributes"], fields["sku"])
            item = Item.objects.create(status=ItemStatus.DRAFT, created_by=actor, updated_by=actor, **fields)
            save_base_range(item, resolve_base_range(data, None), actor)
            _audit(request, actor, "item_created", item, after=snapshot(item))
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
            fields["name"] = derive_item_name(
                fields.get("category", item.category),
                fields.get("dynamic_attributes", item.dynamic_attributes),
                fields.get("sku", item.sku),
            )
            for name, value in fields.items():
                setattr(item, name, value)
            item.updated_by = actor
            item.save()
            save_base_range(item, resolve_base_range(data, item), actor)
            _audit(request, actor, "item_updated", item, before=before, after=snapshot(item))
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


def store_image(request: HttpRequest, actor: User, item_id: int, upload: Any) -> Item:
    """One image per item: JPEG, PNG or WebP by content, at most 5 MB. The client file name is never used."""
    require_action(actor, "items.manage")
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
            item.image = name
            item.updated_by = actor
            item.save(update_fields=["image", "updated_by", "updated_at"])
            _audit(request, actor, "item_image_set", item, before={"image": before}, after={"image": name})
        except BaseException:
            default_storage.delete(name)  # the transaction rolls back, so the new file must not outlive it
            raise
    return item


# ---- brands ---------------------------------------------------------------------------------------------


def _brand_values(brand: Brand) -> dict[str, Any]:
    return {"name": brand.name, "is_active": brand.is_active}


def save_brand(request: HttpRequest, actor: User, data: dict[str, Any], brand: Brand | None = None) -> Brand:
    """Create (name required) or update a brand (rename, deactivate, reactivate). Never deleted (OQ-20)."""
    require_action(actor, "items.manage")
    if brand is None and "name" not in data:
        raise ApiError(400, "validation_error", "Enter a name.", "name")
    if not data:
        raise ApiError(400, "validation_error", "Send a name or is_active to change.")
    if "name" in data:
        clash = Brand.objects.filter(name__iexact=data["name"])
        if brand is not None:
            clash = clash.exclude(pk=brand.pk)
        if clash.exists():
            raise ApiError(400, "validation_error", "That brand already exists.", "name")
    try:
        with transaction.atomic():
            before = _brand_values(brand) if brand else None
            if brand is None:
                brand = Brand(**data)
            else:
                brand = Brand.objects.select_for_update().get(pk=brand.pk)
                for name, value in data.items():
                    setattr(brand, name, value)
            brand.save()
            record_event(
                "brand_updated" if before else "brand_created",
                request=request,
                actor=actor,
                actor_role=_role(actor),
                target_type="brand",
                target_ref=brand.name,
                before=before,
                after=_brand_values(brand),
            )
    except IntegrityError:
        raise ApiError(400, "validation_error", "That brand already exists.", "name") from None
    return brand

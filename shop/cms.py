"""Store CMS rules (BST5.1): create, edit, schedule, publish, preview, image upload and rollback.

Everything needs `shop.content.manage` (Super Admin and Website Admin). Every content change makes a revision
and an audit event; the optimistic `version` stops two editors overwriting each other. Audit rows carry the
block's kind, slug and the changed field names, not the text.
"""

import hashlib
import re
import secrets
import uuid
from datetime import timedelta
from typing import Any

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import User
from audit.services import record_event
from config.errors import ApiError
from inventory.models import Category, Item, ItemStatus
from inventory.services import check_image_upload
from roles.permissions import require_action
from shop.models import CmsBlock, CmsBlockItem, CmsKind, CmsRevision, CmsStatus

CONTENT_FIELDS = (
    "slug",
    "title",
    "subtitle",
    "body",
    "link_url",
    "button_label",
    "seo_title",
    "seo_description",
    "position",
    "badge",
    "title_accent",
    "title_end",
    "accent_text",
    "icon",
    "group",
)
SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
PREVIEW_HOURS = 24
MAX_COLLECTION_ITEMS = 24
# What a block of each kind must carry before it can be published (and be created at all, for the slug).
NEEDS = {
    CmsKind.PAGE: ("slug", "title", "body"),
    CmsKind.COLLECTION: ("slug", "title"),
    CmsKind.ANNOUNCEMENT: ("body",),
    CmsKind.BANNER: ("title",),
    CmsKind.SLIDE: ("title",),
    CmsKind.PROMO: ("title",),
    CmsKind.CATEGORY_TILE: ("category",),
    CmsKind.MENU: ("title", "link_url", "group"),
    CmsKind.FOOTER: ("slug", "body"),
    CmsKind.SOCIAL: ("slug", "link_url"),
    CmsKind.TRUST: ("title",),
}
NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def check_link(value: str) -> str:
    """Empty, a path on the store (`/shop`), or an https address. Not `data:`, `//host`, `\\`."""
    link = value.strip()
    # No backslash (browsers read `/\evil.com` as `//evil.com`), whitespace or control characters.
    if link and not (
        re.fullmatch(r"/(?![/\\])[^\s\\\x00-\x1f\x7f]*", link)
        or re.fullmatch(r"https://[^\s/\\\x00-\x1f\x7f]+[^\s\\\x00-\x1f\x7f]*", link)
    ):
        raise ApiError(
            400, "validation_error", "Use a path such as /shop or an https:// address.", "link_url"
        )
    return link


def check_https(value: str) -> str:
    """A social link leaves the store, so only an https address will do."""
    link = value.strip()
    if link and not re.fullmatch(r"https://[^\s/\\\x00-\x1f\x7f]+[^\s\\\x00-\x1f\x7f]*", link):
        raise ApiError(400, "validation_error", "Use an https:// address.", "link_url")
    return link


def clean_fields(data: dict[str, Any], kind: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in CONTENT_FIELDS:
        if key in data:
            value = data[key]
            out[key] = value if key == "position" else str(value or "").strip()
    if "link_url" in out:
        out["link_url"] = check_link(out["link_url"])
    for key in ("icon", "group"):
        if out.get(key) and not NAME.match(out[key]):
            raise ApiError(400, "validation_error", "Use lower-case letters, digits and single dashes.", key)
    if kind == CmsKind.SOCIAL and "link_url" in out:
        out["link_url"] = check_https(out["link_url"])
    if out.get("slug") and not SLUG.match(out["slug"]):
        raise ApiError(400, "validation_error", "Use lower-case letters, digits and single dashes.", "slug")
    return out


def snapshot(block: CmsBlock) -> dict[str, Any]:
    """The restorable content: the text fields, the image and its alt text, and a collection's item ids."""
    data = {f: getattr(block, f) for f in (*CONTENT_FIELDS, "image", "alt_text")}
    data["item_ids"] = list(block.items.values_list("item_id", flat=True))
    data["category_id"] = block.category_id
    return data


def _revise(block: CmsBlock, actor: User, reason: str = "") -> None:
    CmsRevision.objects.create(
        block=block, version=block.version, snapshot=snapshot(block), reason=reason[:200], actor=actor
    )


def _audit(request: HttpRequest | None, actor: User, action: str, block: CmsBlock, **after: Any) -> None:
    record_event(
        action,
        request=request,
        actor=actor,
        target_type="cms_block",
        target_ref=f"{block.kind}:{block.slug or block.pk}",
        after={"kind": block.kind, "version": block.version, **after},
    )


def _locked(block_id: int) -> CmsBlock:
    block = CmsBlock.objects.select_for_update().filter(pk=block_id).first()
    if block is None:
        raise ApiError(404, "not_found", "No such content block.")
    return block


def _set_items(block: CmsBlock, item_ids: list[int]) -> None:
    if block.kind != CmsKind.COLLECTION:
        raise ApiError(400, "validation_error", "Only a collection has items.", "item_ids")
    if len(item_ids) > MAX_COLLECTION_ITEMS or len(set(item_ids)) != len(item_ids):
        raise ApiError(
            400, "validation_error", f"Choose up to {MAX_COLLECTION_ITEMS} different items.", "item_ids"
        )
    found = set(Item.objects.filter(pk__in=item_ids).values_list("pk", flat=True))
    if found != set(item_ids):
        raise ApiError(400, "validation_error", "One of the items does not exist.", "item_ids")
    block.items.all().delete()
    CmsBlockItem.objects.bulk_create(
        [CmsBlockItem(block=block, item_id=pk, position=i) for i, pk in enumerate(item_ids)]
    )


def _check_category(kind: str, data: dict[str, Any]) -> int | None:
    """The category of a tile: required for a tile, refused on any other kind."""
    given = data.get("category_id")
    if kind != CmsKind.CATEGORY_TILE:
        if given is not None:
            raise ApiError(400, "validation_error", "Only a category tile has a category.", "category_id")
        return None
    if given is None:
        raise ApiError(400, "validation_error", "A category tile needs a category.", "category_id")
    if not Category.objects.filter(pk=given).exists():
        raise ApiError(400, "validation_error", "No such category.", "category_id")
    return int(given)


def create_block(request: HttpRequest | None, actor: User, kind: str, data: dict[str, Any]) -> CmsBlock:
    require_action(actor, "shop.content.manage")
    fields = clean_fields(data, kind)
    if kind in (CmsKind.PAGE, CmsKind.COLLECTION, CmsKind.FOOTER, CmsKind.SOCIAL) and not fields.get("slug"):
        raise ApiError(400, "validation_error", f"A {kind} needs a slug.", "slug")
    category_id = _check_category(kind, data)
    try:
        with transaction.atomic():
            block = CmsBlock.objects.create(
                kind=kind, created_by=actor, updated_by=actor, category_id=category_id, **fields
            )
            if "item_ids" in data:
                _set_items(block, list(data["item_ids"]))
            _revise(block, actor, "created")
            _audit(request, actor, "cms_block_created", block)
    except IntegrityError:
        raise ApiError(
            409, "conflict", "That slug (or category) is already used by another block of this kind.", "slug"
        ) from None
    return block


def update_block(
    request: HttpRequest | None, actor: User, block_id: int, version: int, data: dict[str, Any]
) -> CmsBlock:
    require_action(actor, "shop.content.manage")
    with transaction.atomic():
        block = _locked(block_id)
        fields = clean_fields(data, block.kind)
        if block.version != version:
            raise ApiError(
                409, "version_conflict", "Someone else changed this content. Reload it.", "version"
            )
        changed = [k for k, v in fields.items() if getattr(block, k) != v]
        for key in changed:
            setattr(block, key, fields[key])
        if "category_id" in data:
            category_id = _check_category(block.kind, data)
            if category_id != block.category_id:
                block.category_id = category_id
                changed.append("category_id")
        if "item_ids" in data:
            if list(data["item_ids"]) != list(block.items.values_list("item_id", flat=True)):
                changed.append("item_ids")
            _set_items(block, list(data["item_ids"]))
        if not changed:
            return block
        if block.status == CmsStatus.PUBLISHED:
            _require_complete(block)
        block.version += 1
        block.updated_by = actor
        try:
            with transaction.atomic():
                block.save()
        except IntegrityError:
            raise ApiError(
                409, "conflict", "That slug is already used by another block of this kind.", "slug"
            ) from None
        _revise(block, actor)
        _audit(request, actor, "cms_block_updated", block, fields=sorted(changed))
    return block


def _require_complete(block: CmsBlock) -> None:
    missing = [f for f in NEEDS[CmsKind(block.kind)] if not getattr(block, f)]
    if missing:
        raise ApiError(409, "content_incomplete", f"Fill in {missing[0]} before publishing.", missing[0])


def publish_block(
    request: HttpRequest | None,
    actor: User,
    block_id: int,
    *,
    starts_at: Any = None,
    ends_at: Any = None,
) -> CmsBlock:
    """Publish now, or schedule: `starts_at` in the future makes it go live then; `ends_at` takes it down."""
    require_action(actor, "shop.content.manage")
    if starts_at is not None and ends_at is not None and ends_at <= starts_at:
        raise ApiError(400, "validation_error", "The end must be after the start.", "ends_at")
    if ends_at is not None and ends_at <= timezone.now():
        raise ApiError(400, "validation_error", "The end is already past.", "ends_at")
    with transaction.atomic():
        block = _locked(block_id)
        _require_complete(block)
        block.status = CmsStatus.PUBLISHED
        block.starts_at, block.ends_at, block.updated_by = starts_at, ends_at, actor
        block.save()
        _audit(
            request,
            actor,
            "cms_block_published",
            block,
            scheduled=bool(starts_at and starts_at > timezone.now()),
            ends=bool(ends_at),
        )
    return block


def unpublish_block(request: HttpRequest | None, actor: User, block_id: int) -> CmsBlock:
    require_action(actor, "shop.content.manage")
    with transaction.atomic():
        block = _locked(block_id)
        if block.status != CmsStatus.PUBLISHED:
            raise ApiError(409, "conflict", "That content is not published.")
        block.status, block.updated_by = CmsStatus.DRAFT, actor
        block.save()
        _audit(request, actor, "cms_block_unpublished", block)
    return block


def set_image(
    request: HttpRequest | None, actor: User, block_id: int, upload: Any, alt_text: str
) -> CmsBlock:
    """Replace the block's picture. Alt text is required. The file is checked by content (JPEG, PNG, WebP, at
    most 5 MB), stored under a random name, and the old file stays on disk."""
    require_action(actor, "shop.content.manage")
    alt = alt_text.strip()
    if not alt:
        raise ApiError(400, "validation_error", "Describe the picture (alt text is required).", "alt_text")
    if len(alt) > 200:
        raise ApiError(400, "validation_error", "Use at most 200 characters.", "alt_text")
    extension = check_image_upload(upload)
    name = default_storage.save(f"cms/{uuid.uuid4().hex}.{extension}", ContentFile(upload.read()))
    try:
        with transaction.atomic():
            block = _locked(block_id)
            block.image, block.alt_text, block.version, block.updated_by = name, alt, block.version + 1, actor
            block.save()
            _revise(block, actor, "image")
            _audit(request, actor, "cms_block_updated", block, fields=["image", "alt_text"])
    except BaseException:
        default_storage.delete(name)
        raise
    return block


def set_alt_text(request: HttpRequest | None, actor: User, block_id: int, alt_text: str) -> CmsBlock:
    require_action(actor, "shop.content.manage")
    alt = alt_text.strip()
    if not alt:
        raise ApiError(400, "validation_error", "Alt text is required.", "alt_text")
    with transaction.atomic():
        block = _locked(block_id)
        if not block.image:
            raise ApiError(409, "conflict", "Upload a picture first.", "image")
        if alt != block.alt_text:
            block.alt_text, block.version, block.updated_by = alt, block.version + 1, actor
            block.save()
            _revise(block, actor, "alt text")
            _audit(request, actor, "cms_block_updated", block, fields=["alt_text"])
    return block


def remove_image(request: HttpRequest | None, actor: User, block_id: int) -> CmsBlock:
    require_action(actor, "shop.content.manage")
    with transaction.atomic():
        block = _locked(block_id)
        if block.image:
            block.image, block.alt_text, block.version, block.updated_by = "", "", block.version + 1, actor
            block.save()
            _revise(block, actor, "image removed")
            _audit(request, actor, "cms_block_updated", block, fields=["image", "alt_text"])
    return block


def rollback_block(
    request: HttpRequest | None, actor: User, block_id: int, to_version: int | None = None
) -> CmsBlock:
    """Restore an earlier revision (the one before the current by default) as a NEW revision. The publish
    state and schedule are not touched."""
    require_action(actor, "shop.content.manage")
    with transaction.atomic():
        block = _locked(block_id)
        target = to_version if to_version is not None else block.version - 1
        old = (
            block.revisions.filter(version=target).first()
            if target >= 1 and target != block.version
            else None
        )
        if old is None:
            raise ApiError(409, "conflict", "There is no earlier version to go back to.", "version")
        data = old.snapshot
        for key in (*CONTENT_FIELDS, "image", "alt_text"):
            if key in data:  # a field the old revision does not carry keeps its current value
                setattr(block, key, data[key])
        if (
            block.kind == CmsKind.CATEGORY_TILE
            and data.get("category_id")
            and Category.objects.filter(pk=data["category_id"]).exists()
        ):
            block.category_id = data["category_id"]
        if block.status == CmsStatus.PUBLISHED:  # a live block may not go back to an unpublishable state
            _require_complete(block)
        if block.kind == CmsKind.COLLECTION:
            live = set(Item.objects.filter(pk__in=data.get("item_ids", [])).values_list("pk", flat=True))
            _set_items(block, [pk for pk in data.get("item_ids", []) if pk in live])
        block.version += 1
        block.updated_by = actor
        try:
            with transaction.atomic():
                block.save()
        except IntegrityError:  # the slug now belongs to another block of this kind
            raise ApiError(
                409, "conflict", "That slug is already used by another block of this kind.", "slug"
            ) from None
        _revise(block, actor, f"rolled back to version {old.version}")
        _audit(request, actor, "cms_block_rolled_back", block, restored_version=old.version)
    return block


def make_preview_token(
    request: HttpRequest | None, actor: User, block_id: int, token: str | None = None
) -> tuple[CmsBlock, str]:
    """A secret link for a draft: only the hash is stored, valid for 24 hours, a new one replaces the old."""
    require_action(actor, "shop.content.manage")
    raw = token or secrets.token_urlsafe(24)
    with transaction.atomic():
        block = _locked(block_id)
        block.preview_hash = hashlib.sha256(raw.encode()).hexdigest()
        block.preview_expires_at = timezone.now() + timedelta(hours=PREVIEW_HOURS)
        block.save(update_fields=["preview_hash", "preview_expires_at", "updated_at"])
        _audit(request, actor, "cms_preview_link_created", block)
    return block, raw


def find_by_preview(raw: str) -> CmsBlock | None:
    if not raw or len(raw) > 100:
        return None
    return CmsBlock.objects.filter(
        preview_hash=hashlib.sha256(raw.encode()).hexdigest(), preview_expires_at__gt=timezone.now()
    ).first()


def live_blocks(kind: str | None = None) -> Any:
    """Blocks showing right now: published and inside their window."""
    now = timezone.now()
    qs = (
        CmsBlock.objects.filter(status=CmsStatus.PUBLISHED)
        .exclude(starts_at__gt=now)
        .exclude(ends_at__lte=now)
    )
    return qs.filter(kind=kind) if kind else qs


def published_collection_items(block: CmsBlock) -> Any:
    from shop.catalogue import published_items

    ids = list(block.items.values_list("item_id", flat=True))
    order = {pk: i for i, pk in enumerate(ids)}
    items = sorted(
        published_items().filter(pk__in=ids).select_related("price", "category"), key=lambda i: order[i.pk]
    )
    return [i for i in items if i.status == ItemStatus.ACTIVE]

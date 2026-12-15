"""Store rules (BST1.2): publish an item online, edit its online fields, issue and revoke API keys.

Every change is audited. Publishing needs `shop.catalogue.publish`; keys need `shop.settings.manage`.
Audit rows name the item by SKU and never carry anything but the changed fields.
"""

from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import User
from audit.services import record_event
from config.errors import ApiError
from inventory.models import Item
from roles.permissions import require_action
from shop import apikeys, slugs
from shop.catalogue import is_publishable
from shop.models import ApiKey, ItemOnline

ONLINE_FIELDS = (
    "seo_title",
    "seo_description",
    "featured",
    "best_seller",
    "new_arrival",
    "featured_order",
    "best_seller_order",
    "new_arrival_order",
)
MAX_OLD_SLUGS = 20


def update_online(request: HttpRequest | None, actor: User, item_id: int, changes: dict[str, Any]) -> Item:
    """Publish or unpublish an item and edit its online fields, in one locked transaction."""
    require_action(actor, "shop.catalogue.publish")
    with transaction.atomic():
        item = Item.objects.select_for_update(of=("self",)).filter(pk=item_id).first()
        if item is None:
            raise ApiError(404, "not_found", "No such item.")
        online, _ = ItemOnline.objects.get_or_create(item=item)
        if "published" in changes:
            want = bool(changes["published"])
            if want and not item.show_on_website:
                reason = is_publishable(item)
                if reason:
                    raise ApiError(409, "item_not_publishable", reason, "published")
                item.show_on_website = True
                online.published_at, online.published_by = timezone.now(), actor
                item.save(update_fields=["show_on_website", "updated_at"])
                _audit(request, actor, item, "item_published_online", {"published": True})
            elif not want and item.show_on_website:
                item.show_on_website = False
                item.save(update_fields=["show_on_website", "updated_at"])
                _audit(request, actor, item, "item_unpublished_online", {"published": False})
        changed = {f: changes[f] for f in ONLINE_FIELDS if f in changes and getattr(online, f) != changes[f]}
        for field, value in changed.items():
            setattr(online, field, value)
        slug_before = online.slug
        generated = False
        if "slug" in changes:
            _set_slug(online, str(changes["slug"]))
        elif not online.slug and item.show_on_website:
            online.slug, generated = _free_slug(item, online), True
        _save_online(item, online, generated)
        slug_changed = online.slug != slug_before
        if slug_changed:
            changed["slug"] = online.slug
        if changed:
            after: dict[str, Any] = {"fields": sorted(changed)}
            if slug_changed:
                after["slug"] = online.slug
                after["old_slug"] = slug_before
            _audit(request, actor, item, "item_online_fields_changed", after)
    return item


def _taken(slug: str, online: ItemOnline) -> bool:
    """Another item holds the slug now or held it before (an old slug keeps redirecting to its item)."""
    return (
        ItemOnline.objects.exclude(pk=online.pk).filter(Q(slug=slug) | Q(old_slugs__contains=[slug])).exists()
    )


def _free_slug(item: Item, online: ItemOnline, start: int = 1) -> str:
    brand = (item.dynamic_attributes or {}).get("brand")
    base = slugs.slug_base(item.name, brand if isinstance(brand, str) else None)
    n = start
    while True:
        found = slugs.candidate(base, n)
        if not _taken(found, online):
            return found
        n += 1


def _set_slug(online: ItemOnline, new: str) -> None:
    new = new.strip()
    if new == online.slug:
        return
    if not slugs.valid_slug(new):
        raise ApiError(
            400,
            "validation_error",
            "Use lower-case letters, digits and single dashes (at most 80), with at least one letter.",
            "slug",
        )
    if _taken(new, online):
        raise ApiError(409, "conflict", "That slug is already used by another item.", "slug")
    old = [s for s in online.old_slugs if s != new]
    if online.slug:
        old.append(online.slug)
    online.old_slugs = old[-MAX_OLD_SLUGS:]
    online.slug = new


def _save_online(item: Item, online: ItemOnline, generated: bool) -> None:
    """Save. If two items raced for the same GENERATED slug, the unique index lets one win and this one takes
    the next free number. A slug an admin typed is never silently changed: that is a 409."""
    for attempt in range(1, 12):
        try:
            with transaction.atomic():
                online.save()
            return
        except IntegrityError:
            if not generated:
                break
            online.slug = _free_slug(item, online, attempt + 1)
    raise ApiError(409, "conflict", "That slug is already used by another item.", "slug")


def _audit(request: HttpRequest | None, actor: User, item: Item, action: str, after: dict[str, Any]) -> None:
    record_event(action, request=request, actor=actor, target_type="item", target_ref=item.sku, after=after)


def create_key(
    request: HttpRequest | None, actor: User, name: str, rate_limit: str, token: str
) -> tuple[ApiKey, str]:
    """Make a key from a caller-supplied secret token (derived from the Idempotency-Key so a retry shows the
    same key without it ever being stored). Returns the row and the raw key, which is not kept."""
    require_action(actor, "shop.settings.manage")
    raw = apikeys.make_key_from_token(token)
    with transaction.atomic():
        key = ApiKey.objects.create(
            name=name,
            prefix=raw[: apikeys.SHOWN_PREFIX],
            key_hash=apikeys.hash_key(raw),
            rate_limit=rate_limit,
            created_by=actor,
        )
        record_event(
            "api_key_created",
            request=request,
            actor=actor,
            target_type="api_key",
            target_ref=key.prefix,
            after={"name": name, "rate_limit": rate_limit or "default"},
        )
    return key, raw


def revoke_key(request: HttpRequest | None, actor: User, key_id: int) -> ApiKey:
    require_action(actor, "shop.settings.manage")
    with transaction.atomic():
        key = ApiKey.objects.select_for_update().filter(pk=key_id).first()
        if key is None:
            raise ApiError(404, "not_found", "No such key.")
        if key.revoked_at is not None:
            raise ApiError(409, "conflict", "That key is already revoked.")
        key.revoked_at, key.revoked_by = timezone.now(), actor
        key.save(update_fields=["revoked_at", "revoked_by"])
        record_event(
            "api_key_revoked", request=request, actor=actor, target_type="api_key", target_ref=key.prefix
        )
    return key

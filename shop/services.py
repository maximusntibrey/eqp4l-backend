"""Store rules (BST1.2): publish an item online, edit its online fields, issue and revoke API keys.

Every change is audited. Publishing needs `shop.catalogue.publish`; keys need `shop.settings.manage`.
Audit rows name the item by SKU and never carry anything but the changed fields.
"""

from typing import Any

from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import User
from audit.services import record_event
from config.errors import ApiError
from inventory.models import Item
from roles.permissions import require_action
from shop import apikeys
from shop.catalogue import is_publishable
from shop.models import ApiKey, ItemOnline

ONLINE_FIELDS = ("seo_title", "seo_description", "featured")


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
        online.save()
        if changed:
            _audit(request, actor, item, "item_online_fields_changed", {"fields": sorted(changed)})
    return item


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

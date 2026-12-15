"""Store settings (BST1.3): the global row and the per-branch pickup settings. `shop.settings.manage` only
(Super Admin and Website Admin). Every change is audited with the old and new values; a read never writes."""

from typing import Any

from django.db import transaction
from django.http import HttpRequest

from accounts.models import User
from audit.services import record_event
from branches.models import Location, LocationKind
from config.errors import ApiError
from roles.permissions import require_action
from shop.models import BranchStoreSettings, StoreSettings

GLOBAL_FIELDS = (
    "unpaid_hold_minutes",
    "cash_requires_verified_account",
    "cash_max_open_orders",
    "cash_no_show_strike_limit",
    "contact_phone",
    "contact_email",
    "contact_address",
)


def get_global() -> StoreSettings:
    """The settings row, or an unsaved one holding the defaults (a read never writes)."""
    return StoreSettings.objects.filter(pk=1).first() or StoreSettings(pk=1)


def update_global(request: HttpRequest | None, actor: User, changes: dict[str, Any]) -> StoreSettings:
    require_action(actor, "shop.settings.manage")
    with transaction.atomic():
        StoreSettings.objects.get_or_create(pk=1)
        row = StoreSettings.objects.select_for_update().get(pk=1)
        before: dict[str, Any] = {}
        after: dict[str, Any] = {}
        for field in GLOBAL_FIELDS:
            if field in changes and getattr(row, field) != changes[field]:
                before[field], after[field] = getattr(row, field), changes[field]
                setattr(row, field, changes[field])
        if after:
            row.updated_by = actor
            row.save()
            record_event(
                "store_setting_changed",
                request=request,
                actor=actor,
                target_type="store_settings",
                target_ref="1",
                before=before,
                after=after,
            )
    return row


def branch_queryset() -> Any:
    return Location.objects.filter(kind=LocationKind.BRANCH, is_active=True).order_by("name", "id")


def find_branch(location_id: int) -> Location:
    location = branch_queryset().filter(pk=location_id).first()
    if location is None:
        raise ApiError(404, "not_found", "No such branch.")
    return location


def branch_row(location: Location, row: BranchStoreSettings | None) -> dict[str, Any]:
    return {
        "location_id": location.pk,
        "location_name": location.name,
        "pickup_enabled": bool(row and row.pickup_enabled),
        "opening_hours": list(row.opening_hours) if row else [],
        "address": row.address if row else "",
        "phone": row.phone if row else "",
        "map_url": row.map_url if row else "",
        "updated_at": row.updated_at if row else None,
    }


def update_branch(
    request: HttpRequest | None, actor: User, location_id: int, changes: dict[str, Any]
) -> BranchStoreSettings:
    require_action(actor, "shop.settings.manage")
    location = find_branch(location_id)
    with transaction.atomic():
        # Two first writes at once: the unique branch key lets one create and the other find the row.
        BranchStoreSettings.objects.get_or_create(location=location)
        row = BranchStoreSettings.objects.select_for_update().get(location=location)
        hours = list(changes["opening_hours"]) if "opening_hours" in changes else list(row.opening_hours)
        enabled = bool(changes["pickup_enabled"]) if "pickup_enabled" in changes else row.pickup_enabled
        if enabled and not hours:
            raise ApiError(
                400,
                "validation_error",
                "Enter the opening hours before pickup is switched on.",
                "opening_hours" if "pickup_enabled" not in changes else "pickup_enabled",
            )
        before: dict[str, Any] = {}
        after: dict[str, Any] = {}
        if enabled != row.pickup_enabled:
            before["pickup_enabled"], after["pickup_enabled"] = row.pickup_enabled, enabled
            row.pickup_enabled = enabled
        if hours != row.opening_hours:
            before["opening_hours"], after["opening_hours"] = row.opening_hours, hours
            row.opening_hours = hours
        for field in ("address", "phone", "map_url"):
            if field in changes and getattr(row, field) != changes[field]:
                before[field], after[field] = getattr(row, field), changes[field]
                setattr(row, field, changes[field])
        if after:
            row.updated_by = actor
            row.save()
            record_event(
                "branch_store_setting_changed",
                request=request,
                actor=actor,
                location=location,
                target_type="branch_store_settings",
                target_ref=location.code,
                before=before,
                after=after,
            )
    return row

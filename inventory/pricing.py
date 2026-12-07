"""Price ranges: the base range, branch overrides and THE effective-price function (B12.8, B12.9; CR6, CR8).

Rules (tasks.md D6 to D8, 3-Backend-Requirements section 4):
- Every price is a range: 0 < min <= max, GHS, 2 decimals. The maximum is the list price. An existing price
  migrated from the single-price era has a maximum and NO minimum (B13.17): it cannot be sold until a
  minimum is
  entered, and every new write needs both ends.
- A base range per item applies to every branch. A branch override (one per item per branch, a reason
  required) replaces it for that branch only. Effective range = the override if there is one, else the base.
- Removing an override reverts the branch to the base; a base change reaches every branch with no override.
- Only SA and WA (`prices.manage`) write ranges; BA and FS never do.

`effective_ranges` is the ONE function every reader uses (sales, items, stock views, receipts, reports and
the public API, as each is built). Do not read `ItemPrice` or `BranchPrice` for a branch's price elsewhere.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Q
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import User
from audit.services import record_event
from branches.models import Location, LocationKind
from config.errors import ApiError
from inventory.models import BranchPrice, Item, ItemPrice, PriceWindow
from notifications.services import notify_safe
from roles import constants as c
from roles.permissions import require_action

TWO_DP = Decimal("0.01")
MAX_PRICE = Decimal("10000000000")  # the column holds 10 integer digits
REASON_MAX = 200


@dataclass(frozen=True)
class PriceRange:
    min_price: Decimal | None  # None until SA or WA enter it (B13.17): the item cannot be sold meanwhile
    max_price: Decimal  # the list price
    source: Literal["promotion", "branch", "base"]


def money(value: Decimal) -> str:
    return str(value.quantize(TWO_DP))


def validate_range(low: Decimal | None, high: Decimal | None) -> tuple[Decimal, Decimal]:
    """0 < min <= max with 2 decimals; the error names the field at fault."""
    if low is None:
        raise ApiError(400, "validation_error", "Send the minimum price too.", "min_price")
    if high is None:
        raise ApiError(400, "validation_error", "Send the maximum price too.", "max_price")
    for value, field in ((low, "min_price"), (high, "max_price")):
        if value != value.quantize(TWO_DP):
            raise ApiError(400, "validation_error", "Use at most 2 decimals.", field)
        if value >= MAX_PRICE:
            raise ApiError(400, "validation_error", "This amount is too large.", field)
    if low <= 0:
        raise ApiError(400, "validation_error", "The minimum price must be above 0.", "min_price")
    if low > high:
        raise ApiError(400, "validation_error", "The minimum cannot be above the maximum.", "min_price")
    return low, high


# ---- the effective-price function ------------------------------------------------------------------------


ACCRA = ZoneInfo("Africa/Accra")
MAX_WINDOW_DAYS = 366


def accra_today() -> date:
    return timezone.now().astimezone(ACCRA).date()


def effective_ranges(
    item_ids: Iterable[int],
    location_id: int | None,
    on: date | None = None,
    *,
    include_promotions: bool = True,
) -> dict[int, PriceRange]:
    """Effective range per item at a location on a day (default today, Africa/Accra).

    Order of precedence (B15.8): a running promotion for that branch, a running promotion for every branch,
    the branch's override, the base range. Items with none of them are left out. `location_id` None (or a
    warehouse, which has no overrides) gives the base range, or an all-branches promotion. Three queries
    however many items.
    """
    ids = set(item_ids)
    if not ids:
        return {}
    found = {
        item_id: PriceRange(low, high, "base")
        for item_id, low, high in ItemPrice.objects.filter(item_id__in=ids).values_list(
            "item_id", "min_price", "max_price"
        )
    }
    if location_id is not None:
        overrides = BranchPrice.objects.filter(item_id__in=ids, location_id=location_id)
        for item_id, low, high in overrides.values_list("item_id", "min_price", "max_price"):
            found[item_id] = PriceRange(low, high, "branch")
    if not include_promotions:  # the standing range: override, else base (price requests work on this)
        return found
    day = on or accra_today()
    running = PriceWindow.objects.filter(
        item_id__in=ids, starts_on__lte=day, ends_on__gte=day, cancelled_at__isnull=True
    ).filter(
        Q(location__isnull=True) | Q(location_id=location_id)
        if location_id is not None
        else Q(location__isnull=True)
    )
    chosen: dict[int, PriceWindow] = {}
    for window in running.order_by("id"):
        held = chosen.get(window.item_id)
        if held is None or (held.location_id is None and window.location_id is not None):
            chosen[window.item_id] = window  # a branch promotion beats an all-branches one
    for item_id, window in chosen.items():
        found[item_id] = PriceRange(window.min_price, window.max_price, "promotion")
    return found


def effective_range(item_id: int, location_id: int | None) -> PriceRange | None:
    return effective_ranges([item_id], location_id).get(item_id)


def standing_range(item_id: int, location_id: int | None) -> PriceRange | None:
    """The branch override, else the base range: what the branch is priced at when no promotion runs."""
    return effective_ranges([item_id], location_id, include_promotions=False).get(item_id)


# ---- the base range ---------------------------------------------------------------------------------------


def resolve_base_range(data: dict[str, Any], item: Item | None) -> tuple[Decimal, Decimal] | None:
    """The range an item write asks for, checked against what is stored; None when it sends no price field.

    Either end may be sent alone for an item that already has a range; an item without one needs both.
    The stored row is read under a row lock, so call this inside the transaction that locked the item.
    """
    if "min_price" not in data and "max_price" not in data:
        return None
    stored = ItemPrice.objects.select_for_update().filter(item=item).first() if item is not None else None
    low = data.get("min_price", stored.min_price if stored else None)
    high = data.get("max_price", stored.max_price if stored else None)
    return validate_range(low, high)


def save_base_range(item: Item, low_high: tuple[Decimal, Decimal] | None, actor: User) -> None:
    if low_high is not None:
        ItemPrice.objects.update_or_create(
            item=item, defaults={"min_price": low_high[0], "max_price": low_high[1], "updated_by": actor}
        )


def audit_base_range_change(
    request: HttpRequest | None,
    actor: User,
    item: Item,
    old: tuple[str | None, str | None] | None,
    new: tuple[str | None, str | None],
) -> None:
    """B14.6 (CR6, CR4): one `price_range_changed` event whenever the BASE range changes: who, item, old and
    new minimum and maximum (money strings). Branch overrides log their own events, with the reason, which
    is required there. Nothing is written when the range did not change."""

    def shape(pair: tuple[str | None, str | None]) -> dict[str, Any]:
        return {"scope": "base", "min_price": pair[0], "max_price": pair[1]}

    if old == new or (old is None and new[1] is None):
        return
    record_event(
        "price_range_changed",
        request=request,
        actor=actor,
        target_type="item",
        target_ref=item.sku,
        before=None if old is None else shape(old),
        after=shape(new),
    )


# ---- branch overrides -------------------------------------------------------------------------------------


def _locked_item(item_id: int) -> Item:
    item = Item.objects.select_for_update().filter(pk=item_id).first()
    if item is None:
        raise ApiError(404, "not_found", "No such item.")
    return item


def _range_dict(row: BranchPrice) -> dict[str, str]:
    return {"min_price": money(row.min_price), "max_price": money(row.max_price)}


def _notify_branch(branch: Location, item: Item, kind: str, row: BranchPrice | None) -> None:
    """Tell the branch's admins their price changed. The payload carries the maximum only (D8)."""
    payload: dict[str, Any] = {"item_id": item.pk, "sku": item.sku, "branch_id": branch.pk}
    if row is not None:
        payload["max_price"] = money(row.max_price)
    notify_safe(kind, role=c.BRANCH_ADMIN, location=branch, payload=payload)


def set_branch_overrides(
    request: HttpRequest | None,
    actor: User,
    item_id: int,
    branch_ids: list[int],
    min_price: Decimal | None,
    max_price: Decimal | None,
    reason: str,
) -> list[BranchPrice]:
    """Give each chosen branch its own range for the item, all or nothing (bulk branch select).

    No range sent: each branch is prefilled from the base range (D7). A reason is required. Setting a branch
    that already has an override updates its one row. One audit event per branch.
    """
    require_action(actor, "prices.manage")
    reason = reason.strip()
    if not reason:
        raise ApiError(400, "validation_error", "Say why this branch has its own price.", "reason")
    if len(reason) > REASON_MAX:
        raise ApiError(400, "validation_error", f"Use at most {REASON_MAX} characters.", "reason")
    if not branch_ids:
        raise ApiError(400, "validation_error", "Choose at least one branch.", "branch_ids")
    for i, branch_id in enumerate(branch_ids):
        if branch_id in branch_ids[:i]:
            raise ApiError(400, "validation_error", "Each branch can appear once.", f"branch_ids[{i}]")
    if (min_price is None) != (max_price is None):
        missing = "min_price" if min_price is None else "max_price"
        raise ApiError(400, "validation_error", "Send both the minimum and the maximum, or neither.", missing)
    with transaction.atomic():
        item = _locked_item(item_id)
        branches = {b.pk: b for b in Location.objects.filter(pk__in=branch_ids)}
        for i, branch_id in enumerate(branch_ids):
            branch = branches.get(branch_id)
            if branch is None or branch.kind != LocationKind.BRANCH or not branch.is_active:
                raise ApiError(400, "validation_error", "Choose an active branch.", f"branch_ids[{i}]")
        if min_price is None:
            base = ItemPrice.objects.filter(item=item).first()
            if base is None:
                message = "The item has no base range: send the minimum and maximum."
                raise ApiError(400, "validation_error", message, "min_price")
            if base.min_price is None:
                message = "The item has no minimum yet: send the minimum and maximum."
                raise ApiError(400, "validation_error", message, "min_price")
            low, high = validate_range(base.min_price, base.max_price)
        else:
            low, high = validate_range(min_price, max_price)
        saved: list[BranchPrice] = []
        for branch_id in branch_ids:
            branch = branches[branch_id]
            row = BranchPrice.objects.select_for_update().filter(item=item, location=branch).first()
            before = _range_dict(row) if row else None
            if row is None:
                row = BranchPrice(item=item, location=branch, created_by=actor)
            row.min_price, row.max_price, row.reason, row.updated_by = low, high, reason, actor
            row.save()
            record_event(
                "price_override_set",
                request=request,
                actor=actor,
                location=branch,
                target_type="item",
                target_ref=item.sku,
                before=before,
                after={**_range_dict(row), "reason": reason},
            )
            saved.append(row)
            _notify_branch(branch, item, "price_override_set", row)
    return saved


def remove_branch_override(
    request: HttpRequest | None, actor: User, item_id: int, branch_id: int, reason: str = ""
) -> None:
    """Delete one branch's override: the branch is priced from the base range again."""
    require_action(actor, "prices.manage")
    reason = reason.strip()
    if len(reason) > REASON_MAX:
        raise ApiError(400, "validation_error", f"Use at most {REASON_MAX} characters.", "reason")
    with transaction.atomic():
        item = _locked_item(item_id)
        row = (
            BranchPrice.objects.select_for_update(of=("self",))
            .select_related("location")
            .filter(item=item, location_id=branch_id)
            .first()
        )
        if row is None:
            raise ApiError(404, "not_found", "That branch has no price of its own for this item.")
        before = _range_dict(row)
        location = row.location
        row.delete()
        record_event(
            "price_override_removed",
            request=request,
            actor=actor,
            location=location,
            target_type="item",
            target_ref=item.sku,
            before=before,
            after={"reason": reason} if reason else None,
        )
        _notify_branch(location, item, "price_override_removed", None)


# ---- bulk minimum (B14.20, CR8) ----------------------------------------------------------------------

MAX_BULK_LINES = 500


def items_needing_minimum() -> Any:
    """Items that cannot be sold yet for want of a minimum: no base range at all, or a range with no minimum.

    Discontinued items are left out (they cannot be sold anyway). Ordered by id."""
    return (
        Item.objects.exclude(status="discontinued")
        .filter(Q(price__isnull=True) | Q(price__min_price__isnull=True))
        .select_related("price")
        .order_by("id")
    )


def set_base_minimums(
    request: HttpRequest | None, actor: User, lines: list[dict[str, Any]], reason: str = ""
) -> list[tuple[Item, Decimal | None, Decimal]]:
    """Set the base minimum of many items in one atomic action (SA and WA).

    Each item must already have a maximum (the list price); the minimum must be above 0, at most the maximum,
    with 2 decimals; an item may appear once. All or nothing: the first bad line is a 400 naming it, and
    nothing is saved. One `price_range_changed` event per changed item (who, item, old and new range) and one
    `price_minimums_bulk_set` summary event. Returns (item, old minimum, new minimum) per changed line.
    """
    require_action(actor, "prices.manage")
    reason = reason.strip()
    if len(reason) > REASON_MAX:
        raise ApiError(400, "validation_error", f"Use at most {REASON_MAX} characters.", "reason")
    if not lines:
        raise ApiError(400, "validation_error", "Send at least one line.", "lines")
    if len(lines) > MAX_BULK_LINES:
        raise ApiError(400, "validation_error", f"At most {MAX_BULK_LINES} lines.", "lines")
    ids = [line["item_id"] for line in lines]
    for i, item_id in enumerate(ids):
        if item_id in ids[:i]:
            raise ApiError(400, "validation_error", "Each item can appear once.", f"lines[{i}].item_id")
    changed: list[tuple[Item, Decimal | None, Decimal]] = []
    with transaction.atomic():
        items = {i.pk: i for i in Item.objects.select_for_update().filter(pk__in=ids).order_by("pk")}
        prices = {p.item_id: p for p in ItemPrice.objects.select_for_update().filter(item_id__in=ids)}
        for i, line in enumerate(lines):
            item, row = items.get(line["item_id"]), prices.get(line["item_id"])
            field = f"lines[{i}].min_price"
            if item is None:
                raise ApiError(400, "validation_error", "No such item.", f"lines[{i}].item_id")
            if row is None:
                raise ApiError(400, "validation_error", "Set the item's maximum price first.", field)
            if item.status == "discontinued":
                raise ApiError(400, "validation_error", "A discontinued item cannot be priced.", field)
            try:
                low, high = validate_range(line["min_price"], row.max_price)
            except ApiError as exc:  # same message, the field named by its line
                raise ApiError(exc.status, exc.code, exc.message, field) from None
            old = row.min_price
            if old == low:
                continue
            before = (None if old is None else money(old), money(high))
            row.min_price, row.updated_by = low, actor
            row.save(update_fields=["min_price", "updated_by", "updated_at"])
            audit_base_range_change(request, actor, item, before, (money(low), money(high)))
            changed.append((item, old, low))
        record_event(
            "price_minimums_bulk_set",
            request=request,
            actor=actor,
            target_type="item",
            target_ref=f"{len(changed)} of {len(lines)}",
            after={"lines": len(lines), "changed": len(changed), **({"reason": reason} if reason else {})},
        )
    return changed


def list_overrides(item_id: int) -> list[BranchPrice]:
    return list(
        BranchPrice.objects.filter(item_id=item_id).select_related("location").order_by("location__name")
    )


# ---- effective-dated promotions (B15.8) --------------------------------------------------------------------


def _window_dict(row: PriceWindow) -> dict[str, Any]:
    return {
        "min_price": money(row.min_price),
        "max_price": money(row.max_price),
        "starts_on": row.starts_on.isoformat(),
        "ends_on": row.ends_on.isoformat(),
        "branch_id": row.location_id,
    }


def create_window(
    request: HttpRequest | None,
    actor: User,
    item_id: int,
    *,
    branch_id: int | None,
    min_price: Decimal,
    max_price: Decimal,
    starts_on: date,
    ends_on: date,
    reason: str,
) -> PriceWindow:
    """Add a dated promotion for one branch or every branch (SA, WA: `prices.manage`).

    It must start today or later (Africa/Accra), last at most a year, and not overlap another running or
    future promotion of the same item and branch scope. The reason is required. Audited; the branch's admins
    are told (the maximum only)."""
    require_action(actor, "prices.manage")
    reason = reason.strip()
    if not reason:
        raise ApiError(400, "validation_error", "Say why this price runs for a limited time.", "reason")
    if len(reason) > REASON_MAX:
        raise ApiError(400, "validation_error", f"Use at most {REASON_MAX} characters.", "reason")
    low, high = validate_range(min_price, max_price)
    if starts_on < accra_today():
        raise ApiError(400, "validation_error", "The start date cannot be in the past.", "starts_on")
    if ends_on < starts_on:
        raise ApiError(400, "validation_error", "The end date cannot be before the start date.", "ends_on")
    if (ends_on - starts_on) > timedelta(days=MAX_WINDOW_DAYS - 1):
        raise ApiError(
            400, "validation_error", f"A promotion lasts at most {MAX_WINDOW_DAYS} days.", "ends_on"
        )
    with transaction.atomic():
        item = _locked_item(item_id)
        branch: Location | None = None
        if branch_id is not None:
            branch = Location.objects.filter(pk=branch_id).first()
            if branch is None or branch.kind != LocationKind.BRANCH or not branch.is_active:
                raise ApiError(400, "validation_error", "Choose an active branch.", "branch_id")
        clash = PriceWindow.objects.filter(
            item=item,
            location=branch,
            cancelled_at__isnull=True,
            starts_on__lte=ends_on,
            ends_on__gte=starts_on,
        ).exists()
        if clash:
            raise ApiError(
                409, "conflict", "Another promotion of this item already covers those dates.", "starts_on"
            )
        row = PriceWindow.objects.create(
            item=item,
            location=branch,
            min_price=low,
            max_price=high,
            starts_on=starts_on,
            ends_on=ends_on,
            reason=reason,
            created_by=actor,
        )
        record_event(
            "price_window_created",
            request=request,
            actor=actor,
            location=branch,
            target_type="item",
            target_ref=item.sku,
            after={**_window_dict(row), "reason": reason},
        )
        if branch is not None:
            payload = {"item_id": item.pk, "sku": item.sku, "branch_id": branch.pk, "max_price": money(high)}
            notify_safe("price_window_created", role=c.BRANCH_ADMIN, location=branch, payload=payload)
    return row


def cancel_window(request: HttpRequest | None, actor: User, item_id: int, window_id: int) -> PriceWindow:
    """Stop a promotion that has not ended: it no longer applies from now on. Cancelling twice is a no-op."""
    require_action(actor, "prices.manage")
    with transaction.atomic():
        item = _locked_item(item_id)
        row = (
            PriceWindow.objects.select_for_update(of=("self",))
            .select_related("location")
            .filter(pk=window_id, item=item)
            .first()
        )
        if row is None:
            raise ApiError(404, "not_found", "No such promotion for this item.")
        if row.cancelled_at is not None:
            return row
        if row.ends_on < accra_today():
            raise ApiError(409, "conflict", "That promotion has already ended.")
        row.cancelled_at, row.cancelled_by = timezone.now(), actor
        row.save(update_fields=["cancelled_at", "cancelled_by"])
        record_event(
            "price_window_cancelled",
            request=request,
            actor=actor,
            location=row.location,
            target_type="item",
            target_ref=item.sku,
            before=_window_dict(row),
        )
    return row


def list_windows(item_id: int) -> list[PriceWindow]:
    return list(
        PriceWindow.objects.filter(item_id=item_id).select_related("location").order_by("-starts_on", "-id")
    )

"""Server-side cart (BST2.2, CR17; STOREFRONT_PLAN 5.4: "server-side for signed-in users, guest cart merged at
login, always re-validated").

The cart stores only item and quantity. Every read re-checks the live catalogue, with the same rules the
public
API uses: only a published item (`shop.catalogue.published_items`), the price is the MAXIMUM of the effective
range at the pickup branch (`inventory.pricing.effective_ranges`; never the minimum or the cost), and the
stock
state at that branch. No exact quantity is ever returned. Nothing is reserved here: reservation happens
when an
order is placed (BST3.1), which re-validates again.

Build defaults (OQ-BST2-3): at most 20 lines, 1 to 10 of an item; a guest cart lives 30 days from its last
change.
"""

import secrets
from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.utils import timezone

from branches.models import Location, LocationKind
from config.errors import ApiError
from inventory.models import Item, StockBalance
from inventory.pricing import effective_ranges
from inventory.services import money
from shop import availability
from shop.catalogue import published_items
from shop_accounts.auth import hash_token
from shop_accounts.models import ShopCart, ShopCartLine, ShopCustomer

MAX_LINES = 20
MAX_QUANTITY = 10
GUEST_CART_DAYS = 30
GUEST_HEADER = "X-Guest-Cart"

# Line issues (what the storefront shows next to a line) and cart issues.
UNAVAILABLE = "unavailable"  # unpublished, inactive or no price any more
OUT_OF_STOCK = "out_of_stock"  # none at the chosen pickup branch
QUANTITY_UNAVAILABLE = "quantity_unavailable"  # fewer than asked for at the chosen pickup branch
PICKUP_REQUIRED = "pickup_branch_required"
EMPTY = "cart_empty"


def new_guest_token() -> str:
    return secrets.token_urlsafe(24)


def bad(message: str, field: str) -> ApiError:
    return ApiError(400, "validation_error", message, field)


def customer_cart(customer: ShopCustomer, *, create: bool = False) -> ShopCart | None:
    cart = ShopCart.objects.select_for_update().filter(customer=customer).first()
    if cart is None and create:
        ShopCustomer.objects.select_for_update().get(pk=customer.pk)  # serialise the first write
        cart = ShopCart.objects.select_for_update().filter(customer=customer).first()
        if cart is None:
            cart = ShopCart.objects.create(customer=customer)
    return cart


def guest_cart(token: str) -> ShopCart | None:
    if not token:
        return None
    return ShopCart.objects.select_for_update().filter(guest_token_hash=hash_token(token)).first()


def create_guest_cart() -> tuple[ShopCart, str]:
    token = new_guest_token()
    return ShopCart.objects.create(guest_token_hash=hash_token(token)), token


def touch(cart: ShopCart) -> None:
    cart.updated_at = timezone.now()
    cart.save(update_fields=["updated_at"])


def pickup_branch(branch_id: int) -> Location:
    branch = Location.objects.filter(pk=branch_id, kind=LocationKind.BRANCH, is_active=True).first()
    if branch is None:
        raise bad("Choose one of our branches for pickup.", "pickup_branch_id")
    return branch


def set_pickup(cart: ShopCart, branch_id: int | None) -> None:
    cart.pickup_location = None if branch_id is None else pickup_branch(branch_id)
    cart.updated_at = timezone.now()
    cart.save(update_fields=["pickup_location", "updated_at"])


def set_quantity(cart: ShopCart, item_id: int, quantity: int) -> None:
    if not 1 <= quantity <= MAX_QUANTITY:
        raise bad(f"Choose a quantity from 1 to {MAX_QUANTITY}.", "quantity")
    if not published_items().filter(pk=item_id).exists():
        raise ApiError(404, "not_found", "That item is not for sale online.")
    line = cart.lines.filter(item_id=item_id).first()
    if line is None:
        if cart.lines.count() >= MAX_LINES:
            raise ApiError(409, "cart_full", f"A cart holds up to {MAX_LINES} different items.")
        try:
            with transaction.atomic():
                ShopCartLine.objects.create(cart=cart, item_id=item_id, quantity=quantity)
        except IntegrityError:  # cannot happen under the cart lock; refuse rather than double up
            raise ApiError(409, "conflict", "The cart changed. Reload it and try again.") from None
    else:
        line.quantity = quantity
        line.save(update_fields=["quantity"])
    touch(cart)


def remove_line(cart: ShopCart, item_id: int) -> None:
    cart.lines.filter(item_id=item_id).delete()
    touch(cart)


def clear(cart: ShopCart) -> None:
    cart.lines.all().delete()
    cart.pickup_location = None
    cart.updated_at = timezone.now()
    cart.save(update_fields=["pickup_location", "updated_at"])


def _available_at(branch_id: int, item_ids: list[int]) -> dict[int, int]:
    rows = StockBalance.objects.filter(location_id=branch_id, item_id__in=item_ids).values_list(
        "item_id", "on_hand", "reserved"
    )
    return {item_id: on_hand - reserved for item_id, on_hand, reserved in rows}


def view(cart: ShopCart | None) -> dict[str, Any]:
    """The cart as the customer sees it, re-validated now. `can_checkout` is true only when every line is
    purchasable at the chosen pickup branch."""
    lines = (
        list(cart.lines.select_related("item", "item__category").order_by("id")) if cart is not None else []
    )
    branch = cart.pickup_location if cart is not None else None
    if branch is not None and (not branch.is_active or branch.kind != LocationKind.BRANCH):
        branch = None  # a branch closed since: the customer must choose again
    item_ids = [line.item_id for line in lines]
    live = set(published_items().filter(pk__in=item_ids).values_list("pk", flat=True))
    prices = effective_ranges(item_ids, branch.pk if branch is not None else None)
    states = availability.per_branch(item_ids, [branch.pk] if branch is not None else None)
    stock = _available_at(branch.pk, item_ids) if branch is not None else {}
    rows: list[dict[str, Any]] = []
    subtotal = Decimal("0.00")
    all_ok = bool(lines)
    for line in lines:
        item: Item = line.item
        issues: list[str] = []
        price = prices.get(line.item_id)
        state: str | None = None
        unit: Decimal | None = None
        if line.item_id not in live or price is None:
            issues.append(UNAVAILABLE)
        else:
            unit = price.max_price
            by_branch = states.get(line.item_id, {})
            state = (
                by_branch.get(branch.pk, availability.OUT_OF_STOCK)
                if branch is not None
                else availability.overall(by_branch.values())
            )
            if branch is not None:
                have = stock.get(line.item_id, 0)
                if have <= 0:
                    issues.append(OUT_OF_STOCK)
                elif line.quantity > have:
                    issues.append(QUANTITY_UNAVAILABLE)
        total = None if unit is None else (unit * line.quantity).quantize(Decimal("0.01"))
        if not issues and total is not None:
            subtotal += total
        else:
            all_ok = False
        rows.append(
            {
                "item_id": line.item_id,
                "sku": item.sku,
                "name": item.name,
                "image_url": default_storage.url(item.image) if item.image else None,
                "quantity": line.quantity,
                "unit_price": None if unit is None else money(unit),
                "line_total": None if total is None else money(total),
                "availability": state,
                "issues": issues,
            }
        )
    cart_issues: list[str] = []
    if not lines:
        cart_issues.append(EMPTY)
    if branch is None:
        cart_issues.append(PICKUP_REQUIRED)
    return {
        "pickup_branch": None if branch is None else {"id": branch.pk, "name": branch.name},
        "currency": "GHS",
        "lines": rows,
        "line_count": len(rows),
        "subtotal": money(subtotal),
        "issues": cart_issues,
        "can_checkout": all_ok and not cart_issues,
    }


def export_cart(customer: ShopCustomer) -> dict[str, Any] | None:
    cart = ShopCart.objects.filter(customer=customer).first()
    if cart is None:
        return None
    return {
        "pickup_branch": cart.pickup_location.name if cart.pickup_location else None,
        "lines": [
            {"sku": line.item.sku, "quantity": line.quantity} for line in cart.lines.select_related("item")
        ],
    }


def merge_guest_cart(customer: ShopCustomer, token: str) -> dict[str, Any]:
    """Fold a guest cart into the customer's own (at sign-in). Quantities add up to the per-line limit, the
    customer's pickup branch wins, and the guest cart is deleted. An unknown, used or empty token changes
    nothing and gives no hint whether it ever existed, so merging twice never doubles anything."""
    with transaction.atomic():
        ShopCustomer.objects.select_for_update().get(pk=customer.pk)
        guest = guest_cart(token.strip()) if token and token.strip() else None
        mine = customer_cart(customer, create=guest is not None)
        if guest is not None and mine is not None:
            for line in list(guest.lines.order_by("id")):
                own = mine.lines.filter(item_id=line.item_id).first()
                if own is not None:
                    own.quantity = min(own.quantity + line.quantity, MAX_QUANTITY)
                    own.save(update_fields=["quantity"])
                elif mine.lines.count() < MAX_LINES:
                    ShopCartLine.objects.create(
                        cart=mine, item_id=line.item_id, quantity=min(line.quantity, MAX_QUANTITY)
                    )
            if mine.pickup_location_id is None and guest.pickup_location_id is not None:
                mine.pickup_location_id = guest.pickup_location_id
            mine.updated_at = timezone.now()
            mine.save(update_fields=["pickup_location", "updated_at"])
            guest.delete()
        return view(mine)


def purge_stale_guest_carts(days: int = GUEST_CART_DAYS, *, dry_run: bool = False) -> int:
    stale = ShopCart.objects.filter(
        customer__isnull=True, updated_at__lt=timezone.now() - timedelta(days=days)
    )
    count = stale.count()
    if count and not dry_run:
        stale.delete()
    return count

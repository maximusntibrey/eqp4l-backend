"""Warehouse receipts (B5.1): one atomic operation per GRN.

Receipt, lines, average cost, balances, ledger rows and audit rows commit together or not at all. Stock
itself is only ever changed through `stock_ledger.services.post_stock_changes`.
"""

import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.db import connection, transaction
from django.db.models import Sum
from django.http import HttpRequest

from accounts.models import User
from audit.services import record_event
from branches.models import Location, LocationKind
from config.errors import ApiError
from inventory.models import Item, ItemCost, ItemStatus, StockBalance
from roles.permissions import require_action, require_location
from roles.services import active_role
from stock_ledger.models import Bucket, MovementType, SourceType, StockMovement
from stock_ledger.services import StockChange, post_stock_changes
from warehouse.models import (
    AdjustmentReason,
    GoodsReceipt,
    GoodsReceiptLine,
    StockAdjustment,
    StockAdjustmentLine,
)

FOUR_DP = Decimal("0.0001")


def active_warehouse(warehouse_id: int | None = None) -> Location:
    """The warehouse an operation runs in. Omitted id: the only active warehouse, else 400 `warehouse_id`."""
    warehouses = Location.objects.filter(kind=LocationKind.WAREHOUSE, is_active=True)
    if warehouse_id is not None:
        warehouse = warehouses.filter(pk=warehouse_id).first()
        if warehouse is None:
            raise ApiError(400, "validation_error", "Choose an active warehouse.", "warehouse_id")
        return warehouse
    found = list(warehouses.order_by("pk")[:2])
    if not found:
        raise ApiError(409, "conflict", "There is no active warehouse.")
    if len(found) > 1:
        raise ApiError(400, "validation_error", "Choose a warehouse.", "warehouse_id")
    return found[0]


def active_items(lines: list[dict[str, Any]], verb: str) -> dict[int, Item]:
    """Each item once, each Active. Errors name the line at fault (`lines[i].item_id`)."""
    seen: set[int] = set()
    for i, line in enumerate(lines):
        if line["item_id"] in seen:
            raise ApiError(400, "validation_error", "Each item can appear once.", f"lines[{i}].item_id")
        seen.add(line["item_id"])
    items = {i.pk: i for i in Item.objects.filter(pk__in=seen)}
    for i, line in enumerate(lines):
        item = items.get(line["item_id"])
        if item is None:
            raise ApiError(400, "validation_error", "This item does not exist.", f"lines[{i}].item_id")
        if item.status != ItemStatus.ACTIVE:
            raise ApiError(
                400, "validation_error", f"Only Active items can be {verb}.", f"lines[{i}].item_id"
            )
    return items


def fold_average_cost(item: Item, quantity: int, unit_cost: Decimal) -> None:
    """Weighted average over everything on hand at every location (OQ-16), stored at 4 dp.

    The ItemCost row is locked first, so two receipts of one item cannot both read the same old average.
    Receipts and the CSV opening-stock import both call this BEFORE posting the stock.
    """
    row, created = ItemCost.objects.get_or_create(item=item, defaults={"average_cost": unit_cost})
    # shortcut: no stock exists without an ItemCost row today (receipts, the import and seed_dev all fold
    # first); stock held with no cost row would be ignored here.
    if created:
        return
    row = ItemCost.objects.select_for_update().get(pk=item.pk)
    on_hand = StockBalance.objects.filter(item=item).aggregate(total=Sum("on_hand"))["total"] or 0
    if on_hand <= 0:
        average = unit_cost
    else:
        average = (row.average_cost * on_hand + unit_cost * quantity) / (on_hand + quantity)
    row.average_cost = average.quantize(FOUR_DP, rounding=ROUND_HALF_UP)
    row.save(update_fields=["average_cost", "updated_at"])


def create_receipt(
    request: HttpRequest, actor: User, data: dict[str, Any], operation_id: uuid.UUID
) -> GoodsReceipt:
    require_action(actor, "goods_receipts.manage")
    warehouse = active_warehouse(data.get("warehouse_id"))
    require_location(actor, warehouse, request.session)
    lines: list[dict[str, Any]] = data["lines"]
    items = active_items(lines, "received")
    role = active_role(actor) or ""
    with transaction.atomic():
        receipt = GoodsReceipt.objects.create(
            reference=uuid.uuid4().hex[:20],  # replaced below, once the id exists
            location=warehouse,
            supplier_name=data["supplier_name"],
            notes=data.get("notes", ""),
            received_by=actor,
            operation_id=operation_id,
        )
        receipt.reference = f"GRN-{receipt.pk:06d}"
        receipt.save(update_fields=["reference"])
        rows = GoodsReceiptLine.objects.bulk_create(
            [
                GoodsReceiptLine(
                    receipt=receipt,
                    item=items[ln["item_id"]],
                    quantity=ln["quantity"],
                    unit_cost=ln["unit_cost"],
                )
                for ln in lines
            ]
        )
        for row in sorted(rows, key=lambda r: r.item_id):  # fixed lock order between concurrent receipts
            fold_average_cost(row.item, row.quantity, row.unit_cost)
        post_stock_changes(
            [
                StockChange(
                    location=warehouse,
                    item=row.item,
                    bucket=Bucket.ON_HAND,
                    delta=row.quantity,
                    movement_type=MovementType.SUPPLIER_RECEIPT,
                    source_type=SourceType.GOODS_RECEIPT,
                    source_id=receipt.pk,
                    source_line_id=row.pk,
                    source_ref=receipt.reference,
                )
                for row in rows
            ],
            actor=actor,
            actor_role=role,
            actor_location=warehouse,
            operation_id=operation_id,
            note=data.get("notes", ""),
            audit_action="stock_posted",
        )
        record_event(
            "goods_receipt_confirmed",
            request=request,
            actor=actor,
            actor_role=role,
            location=warehouse,
            target_type="goods_receipt",
            target_ref=receipt.reference,
            after={"supplier_name": receipt.supplier_name, "lines": len(rows)},  # no cost in the audit trail
            operation_id=operation_id,
        )
    return receipt


# ---- stock adjustments (B13.11, CR7) ----------------------------------------------------------------------

_ADJUSTMENT_TYPE: dict[str, str] = {
    AdjustmentReason.DAMAGE: MovementType.ADJUSTMENT_DAMAGE,
    AdjustmentReason.LOSS: MovementType.ADJUSTMENT_LOSS,
    AdjustmentReason.FOUND: MovementType.ADJUSTMENT_FOUND,
    AdjustmentReason.COUNT_CORRECTION: MovementType.ADJUSTMENT_COUNT,
    AdjustmentReason.REVERSAL: MovementType.ADJUSTMENT_REVERSAL,
}
REASON_MAX = 1000


def _adjustment_deltas(
    reason_type: str, lines: list[dict[str, Any]], balances: dict[int, StockBalance]
) -> list[tuple[dict[str, Any], int, int | None]]:
    """(line, signed change of on hand, counted quantity) per line; errors name `lines[i].quantity`."""
    out: list[tuple[dict[str, Any], int, int | None]] = []
    for i, line in enumerate(lines):
        balance = balances.get(line["item_id"])
        on_hand = balance.on_hand if balance else 0
        reserved = balance.reserved if balance else 0
        field = f"lines[{i}].quantity"
        counted: int | None = None
        if reason_type == AdjustmentReason.REVERSAL:  # B16.1: the exact opposite of the original line
            delta = int(line["delta"])
        elif reason_type == AdjustmentReason.COUNT_CORRECTION:
            if line.get("counted_quantity") is None:
                raise ApiError(
                    400, "validation_error", "Enter the counted quantity.", f"lines[{i}].counted_quantity"
                )
            counted = int(line["counted_quantity"])
            delta = counted - on_hand
            if delta == 0:
                raise ApiError(400, "validation_error", "The count equals the system quantity.", field)
        else:
            quantity = line.get("quantity")
            if quantity is None or quantity < 1:
                raise ApiError(400, "validation_error", "Enter a quantity above 0.", field)
            delta = quantity if reason_type == AdjustmentReason.FOUND else -quantity
        if on_hand + delta < reserved:  # never below what is reserved for dispatches, never negative
            raise ApiError(
                409,
                "insufficient_stock",
                f"Only {on_hand - reserved} of this item can be removed: the rest is reserved.",
                field,
            )
        out.append((line, delta, counted))
    return out


def adjust_stock(
    request: HttpRequest, actor: User, data: dict[str, Any], operation_id: uuid.UUID
) -> StockAdjustment:
    """Damage, loss, found or a count correction at one warehouse (SA, WA own, central), reason required.

    The ledger rows (new movement types) and the audit rows commit with the adjustment or not at all. Stock
    never goes negative and never below what is reserved. Found stock keeps the item's average cost.
    """
    require_action(actor, "warehouse.adjust")
    warehouse = active_warehouse(data.get("warehouse_id"))
    require_location(actor, warehouse, request.session)
    reason = data["reason"].strip()
    if not reason:
        raise ApiError(400, "validation_error", "Say why the stock is adjusted.", "reason")
    reason_type: str = data["reason_type"]
    lines: list[dict[str, Any]] = data["lines"]
    seen: set[int] = set()
    for i, line in enumerate(lines):
        if line["item_id"] in seen:
            raise ApiError(400, "validation_error", "Each item can appear once.", f"lines[{i}].item_id")
        seen.add(line["item_id"])
    items = {i.pk: i for i in Item.objects.filter(pk__in=seen)}
    for i, line in enumerate(lines):
        item = items.get(line["item_id"])
        if item is None or item.status == ItemStatus.DRAFT:
            raise ApiError(
                400, "validation_error", "Choose an item that has been used.", f"lines[{i}].item_id"
            )
    return post_adjustment(
        request,
        actor,
        warehouse,
        reason_type,
        reason,
        lines,
        items,
        operation_id,
        audit_action="stock_adjusted",
    )


def post_adjustment(
    request: HttpRequest,
    actor: User,
    location: Location,
    reason_type: str,
    reason: str,
    lines: list[dict[str, Any]],
    items: dict[int, Item],
    operation_id: uuid.UUID,
    *,
    audit_action: str,
    reverses: StockAdjustment | None = None,
    extra_audit: dict[str, Any] | None = None,
) -> StockAdjustment:
    """The one place an adjustment is posted (warehouse direct, or a branch request once approved).

    Must run inside the caller's transaction or opens its own: balances locked in item order, the adjustment
    and its lines written, the ledger rows posted through the stock service and one audit event, together.
    `reverses` links the compensating adjustment and each of its ledger rows to the original.
    """
    role = active_role(actor) or ""
    seen = {line["item_id"] for line in lines}
    originals: dict[int, int] = {}
    with transaction.atomic():
        StockBalance.objects.bulk_create(
            [StockBalance(location=location, item_id=pk) for pk in sorted(seen)], ignore_conflicts=True
        )
        locked = {
            b.item_id: b
            for b in StockBalance.objects.select_for_update()
            .filter(location=location, item_id__in=seen)
            .order_by("item_id")
        }
        planned = _adjustment_deltas(reason_type, lines, locked)
        with connection.cursor() as cursor:  # append-only row: take the id first, so the reference is final
            cursor.execute("SELECT nextval(pg_get_serial_sequence('warehouse_stockadjustment', 'id'))")
            new_id = int(cursor.fetchone()[0])
        adjustment = StockAdjustment.objects.create(
            id=new_id,
            reference=f"ADJ-{new_id:06d}",
            location=location,
            reason_type=reason_type,
            reason=reason,
            created_by=actor,
            created_role=role,
            operation_id=operation_id,
            reverses=reverses,
        )
        rows = StockAdjustmentLine.objects.bulk_create(
            [
                StockAdjustmentLine(
                    adjustment=adjustment,
                    item=items[line["item_id"]],
                    quantity_delta=delta,
                    counted_quantity=counted,
                    on_hand_after=locked[line["item_id"]].on_hand + delta,
                )
                for line, delta, counted in planned
            ]
        )
        if reverses is not None:  # each compensating ledger row points at the row it compensates
            originals = dict(
                StockMovement.objects.filter(
                    source_type=SourceType.STOCK_ADJUSTMENT,
                    source_id=reverses.pk,
                    bucket=Bucket.ON_HAND,
                ).values_list("item_id", "pk")
            )
        post_stock_changes(
            [
                StockChange(
                    location=location,
                    item=row.item,
                    bucket=Bucket.ON_HAND,
                    delta=row.quantity_delta,
                    movement_type=_ADJUSTMENT_TYPE[reason_type],
                    source_type=SourceType.STOCK_ADJUSTMENT,
                    source_id=adjustment.pk,
                    source_line_id=row.pk,
                    source_ref=adjustment.reference,
                    reverses_movement_id=originals.get(row.item_id),
                )
                for row in rows
            ],
            actor=actor,
            actor_role=role,
            actor_location=location,
            operation_id=operation_id,
            note=reason,
        )
        record_event(
            audit_action,
            request=request,
            actor=actor,
            actor_role=role,
            location=location,
            target_type="stock_adjustment",
            target_ref=adjustment.reference,
            after={
                "reason_type": reason_type,
                "reason": reason,
                "lines": len(rows),
                "net_change": sum(r.quantity_delta for r in rows),
                **({"reverses": reverses.reference} if reverses else {}),
                **(extra_audit or {}),
            },
            operation_id=operation_id,
        )
    return adjustment

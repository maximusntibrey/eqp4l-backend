"""The warehouse summary per item (B13.14, CR7; matrix M6): total, unassigned, in transit, assigned.

For one item, over the warehouses the caller may see and the branches that hold its stock:

- `unassigned`: stock in the warehouses that nobody has assigned to a branch yet (on hand minus reserved);
- `in_transit`: quantity on open dispatch lines (status in transit) sent from those warehouses, which the
  sender keeps reserved until the receiver decides (the CLAUDE.md stock rule);
- `on_hold`: reserved quantity that is NOT on an open dispatch line, i.e. a shortfall waiting for a person to
  resolve it (never negative; a warehouse never reserves for anything else);
- `assigned`: stock now held at branches (on hand there, whatever way it arrived);
- `total` = unassigned + in_transit + on_hold + assigned = warehouse on hand + branch on hand.

Every figure is read from the balance rows, which the stock service keeps equal to the sum of the ledger
(`tests/test_b13_warehouse_summary.py` reconciles them against the movements). A Branch Admin sees only
the own branch's assignment (`assigned`, `in_transit` to the own branch, the own `assignments` entry); the
warehouse figures `unassigned`, `on_hold` and `total` are null for that role. Front Staff are refused by
the permission.
`low_stock`: some reorder level (at the warehouses, for a Branch Admin at the own branch) is reached;
`zero_stock`: nothing is left to assign (for a Branch Admin: nothing available at the own branch).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from django.db.models import Exists, F, IntegerField, OuterRef, Q, QuerySet, Subquery, Sum
from django.db.models.functions import Coalesce
from rest_framework.request import Request

from accounts.models import User
from branches.models import Location, LocationKind
from config.errors import ApiError
from inventory.item_search import apply_attribute_filters, text_search
from inventory.models import Item, StockBalance
from roles import constants as c
from roles.permissions import working_location_id
from roles.services import active_role
from transfers.models import DispatchLine, DispatchStatus


@dataclass(frozen=True)
class Scope:
    warehouse_ids: list[int]
    branch_ids: list[int]
    branch_admin: bool


def scope_for(request: Request, warehouse_id: int | None) -> Scope:
    user: User = request.user  # type: ignore[assignment]
    role = active_role(user)
    if role == c.BRANCH_ADMIN:  # M6: the own branch's assignments only
        own = working_location_id(user, request.session)
        if own is None:
            raise ApiError(403, "wrong_branch", "Choose a working branch first.")
        return Scope([], [own], True)
    branches = list(Location.objects.filter(kind=LocationKind.BRANCH).values_list("pk", flat=True))
    if role == c.WAREHOUSE_ADMIN:  # the own warehouse only
        own = user.permanent_location_id
        if warehouse_id is not None and warehouse_id != own:
            raise ApiError(403, "wrong_branch", "You can only see your own warehouse.")
        return Scope([own] if own is not None else [], branches, False)
    warehouses = Location.objects.filter(kind=LocationKind.WAREHOUSE)
    if warehouse_id is not None:
        warehouses = warehouses.filter(pk=warehouse_id)
        if not warehouses.exists():
            raise ApiError(400, "validation_error", "Choose a warehouse.", "warehouse_id")
    return Scope(list(warehouses.values_list("pk", flat=True)), branches, False)  # SA, central warehouse


def _total(qs: QuerySet[Any], field: str) -> Any:
    summed = qs.order_by().values("item").annotate(s=Sum(field)).values("s")
    return Coalesce(Subquery(summed, output_field=IntegerField()), 0)


def _open_lines(scope: Scope) -> QuerySet[DispatchLine]:
    """Open dispatch lines the figures count: sent from the warehouses in scope; for a Branch Admin, sent
    from any warehouse to the own branch."""
    lines = DispatchLine.objects.filter(dispatch__status=DispatchStatus.IN_TRANSIT, item=OuterRef("pk"))
    if scope.branch_admin:
        return lines.filter(
            dispatch__destination_location_id__in=scope.branch_ids,
            dispatch__origin_location__kind=LocationKind.WAREHOUSE,
        )
    return lines.filter(dispatch__origin_location_id__in=scope.warehouse_ids)


def summary_queryset(request: Request, params: Mapping[str, Any], query: Any) -> tuple[QuerySet[Item], Scope]:
    scope = scope_for(request, params.get("warehouse_id"))
    mine = StockBalance.objects.filter(item=OuterRef("pk"))
    at_warehouses = mine.filter(location_id__in=scope.warehouse_ids)
    at_branches = mine.filter(location_id__in=scope.branch_ids)
    qs: Any = Item.objects.exclude(status="discontinued").annotate(
        wh_on_hand=_total(at_warehouses, "on_hand"),
        wh_reserved=_total(at_warehouses, "reserved"),
        branch_on_hand=_total(at_branches, "on_hand"),
        in_transit_qty=_total(_open_lines(scope), "qty_sent"),
    )
    # listed: an item with a balance row where the caller looks (the warehouses, or for a Branch Admin the
    # own branch) or with stock on the way
    holds = Exists(
        mine.filter(location_id__in=scope.branch_ids if scope.branch_admin else scope.warehouse_ids)
    )
    qs = qs.filter(holds | Q(in_transit_qty__gt=0))
    if scope.branch_admin:
        qs = qs.annotate(
            unassigned_qty=F("branch_on_hand")
            - Coalesce(Subquery(_reserved(scope), output_field=IntegerField()), 0)
        )
        reached = Exists(_reorder(at_branches))
    else:
        qs = qs.annotate(unassigned_qty=F("wh_on_hand") - F("wh_reserved"))
        reached = Exists(_reorder(at_warehouses))
    qs = qs.annotate(is_low=reached)
    if params.get("q"):
        qs = text_search(qs, params["q"])
    for field in ("status", "category_id"):
        if params.get(field) not in (None, ""):
            qs = qs.filter(**{field: params[field]})
    qs = apply_attribute_filters(qs, query, params.get("category_id"))
    if params.get("flag") == "low":
        qs = qs.filter(is_low=True)
    elif params.get("flag") == "zero":
        qs = qs.filter(unassigned_qty=0)
    return qs.order_by("sku", "id"), scope


def _reserved(scope: Scope) -> QuerySet[Any]:
    return (
        StockBalance.objects.filter(item=OuterRef("pk"), location_id__in=scope.branch_ids)
        .order_by()
        .values("item")
        .annotate(s=Sum("reserved"))
        .values("s")
    )


def _reorder(balances: QuerySet[StockBalance]) -> QuerySet[StockBalance]:
    return balances.filter(reorder_level__isnull=False, reorder_level__gte=F("on_hand") - F("reserved"))


def rows_for(page: list[Item], scope: Scope) -> list[dict[str, Any]]:
    """The summary rows of one page: two further queries however many items (branch balances, open lines)."""
    ids = [item.pk for item in page]
    names = dict(Location.objects.filter(pk__in=scope.branch_ids).values_list("pk", "name"))
    held: dict[int, dict[int, tuple[int, int]]] = {}
    for item_id, location_id, on_hand, reserved in StockBalance.objects.filter(
        item_id__in=ids, location_id__in=scope.branch_ids
    ).values_list("item_id", "location_id", "on_hand", "reserved"):
        held.setdefault(item_id, {})[location_id] = (on_hand, reserved)
    incoming: dict[int, dict[int, int]] = {}
    lines = DispatchLine.objects.filter(item_id__in=ids, dispatch__status=DispatchStatus.IN_TRANSIT)
    lines = lines.filter(dispatch__origin_location__kind=LocationKind.WAREHOUSE)
    lines = lines.filter(dispatch__destination_location_id__in=scope.branch_ids)
    if not scope.branch_admin:
        lines = lines.filter(dispatch__origin_location_id__in=scope.warehouse_ids)
    for item_id, branch_id, qty in lines.values_list(
        "item_id", "dispatch__destination_location_id", "qty_sent"
    ):
        incoming.setdefault(item_id, {}).setdefault(branch_id, 0)
        incoming[item_id][branch_id] += qty
    rows: list[dict[str, Any]] = []
    for item in page:
        by_branch = held.get(item.pk, {})
        coming = incoming.get(item.pk, {})
        assignments = [
            {
                "branch_id": branch_id,
                "branch_name": names.get(branch_id, ""),
                "quantity": by_branch.get(branch_id, (0, 0))[0],
                "available": by_branch.get(branch_id, (0, 0))[0] - by_branch.get(branch_id, (0, 0))[1],
                "in_transit": coming.get(branch_id, 0),
            }
            for branch_id in sorted(set(by_branch) | set(coming))
        ]
        assigned = sum(on_hand for on_hand, _ in by_branch.values())
        if scope.branch_admin:
            unassigned = on_hold = total = None
            zero = item.unassigned_qty == 0  # type: ignore[attr-defined]
        else:
            wh_on_hand, wh_reserved = item.wh_on_hand, item.wh_reserved  # type: ignore[attr-defined]
            unassigned = wh_on_hand - wh_reserved
            on_hold = max(wh_reserved - item.in_transit_qty, 0)  # type: ignore[attr-defined]
            total = wh_on_hand + assigned
            zero = unassigned == 0
        rows.append(
            {
                "item_id": item.pk,
                "sku": item.sku,
                "name": item.name,
                "category_id": item.category_id,
                "status": item.status,
                "total": total,
                "unassigned": unassigned,
                "in_transit": item.in_transit_qty,  # type: ignore[attr-defined]
                "on_hold": on_hold,
                "assigned": assigned,
                "assignments": assignments,
                "low_stock": bool(item.is_low),  # type: ignore[attr-defined]
                "zero_stock": zero,
                "item": item,  # for the list columns
            }
        )
    return rows

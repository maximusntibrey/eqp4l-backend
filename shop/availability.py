"""Three-state public availability per branch (STOREFRONT_PLAN decision 7). Never a quantity.

`in_stock`, `few` ("Only a few left") and `out_of_stock`. Available = on hand minus reserved (quarantined
stock is not on hand). "Few" is at or below the item's reorder level at that branch (C13), or 3 when none is
set.
"""

from collections.abc import Iterable

from branches.models import LocationKind
from inventory.models import StockBalance

IN_STOCK, FEW, OUT_OF_STOCK = "in_stock", "few", "out_of_stock"
DEFAULT_FEW_THRESHOLD = 3
STATES = (IN_STOCK, FEW, OUT_OF_STOCK)


def state_for(available: int, reorder_level: int | None) -> str:
    if available <= 0:
        return OUT_OF_STOCK
    threshold = DEFAULT_FEW_THRESHOLD if reorder_level is None else reorder_level
    return FEW if available <= threshold else IN_STOCK


def per_branch(item_ids: Iterable[int], branch_ids: Iterable[int] | None = None) -> dict[int, dict[int, str]]:
    """item id -> branch id -> state, for active branches (a branch with no stock row is out of stock)."""
    qs = StockBalance.objects.filter(
        item_id__in=set(item_ids), location__kind=LocationKind.BRANCH, location__is_active=True
    )
    if branch_ids is not None:
        qs = qs.filter(location_id__in=set(branch_ids))
    out: dict[int, dict[int, str]] = {}
    for item_id, location_id, on_hand, reserved, level in qs.values_list(
        "item_id", "location_id", "on_hand", "reserved", "reorder_level"
    ):
        out.setdefault(item_id, {})[location_id] = state_for(on_hand - reserved, level)
    return out


def overall(states: Iterable[str]) -> str:
    """The best state across the branches asked about."""
    seen = set(states)
    for state in STATES:
        if state in seen:
            return state
    return OUT_OF_STOCK

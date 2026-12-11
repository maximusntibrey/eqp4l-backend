"""Allowed menu per role (Frontend s3, at most 5 nav items; built by the server, enforced separately).

OQ-23 (contract v0.1.2): Super Admin opens Sell, Activity, Find and Receive from Home, so they are
`home_links` (separate from `menu`), so they never take one of the 5 nav slots. The actions behind them are
`sales.record` (also Sales, row 49), `activity.view`, `find.use` and `dispatches.receive` (roles.permissions).
B12.7: Categories (category and attribute management, action `items.manage`) is a Home tile for SA
and WA only; their 5-item menus are full.
"""

from roles import constants as c

_HOME = ("home", "Home", "/")
_FIND = ("find", "Find", "/find")
_SELL = ("sell", "Sell", "/sell")
_STOCK = ("stock", "Stock", "/stock")
_RECEIVE = ("receive", "Receive", "/receive")
_ACTIVITY = ("activity", "Activity", "/activity")
_SALES = ("sales", "Sales", "/sales")  # row 49 (v0.4.2)
_SHORTFALLS = ("shortfalls", "Shortfalls", "/shortfalls")  # rows 33-35 (v0.5.2, FQ-16)
_CATEGORIES = ("categories", "Categories", "/categories")  # B12.7: needs items.manage (SA, WA)

MENUS: dict[str, list[tuple[str, str, str]]] = {
    c.FRONT_STAFF: [_SELL, _FIND, _STOCK, _RECEIVE, _SALES],
    c.BRANCH_ADMIN: [_HOME, _SELL, _FIND, _STOCK, _RECEIVE],
    c.WAREHOUSE_ADMIN: [
        _HOME,
        ("items", "Items", "/items"),
        ("receive_stock", "Receive stock", "/receive-stock"),
        ("dispatch", "Dispatch", "/dispatch"),
        _FIND,
    ],
    c.CENTRAL_WAREHOUSE: [
        _STOCK,
        ("receive_stock", "Receipts", "/receive-stock"),
        ("dispatch", "Dispatch", "/dispatch"),
        _FIND,
    ],
    c.SUPER_ADMIN: [
        _HOME,
        ("items", "Items", "/items"),
        ("warehouse", "Warehouse", "/warehouse"),
        ("branches", "Branches and warehouses", "/branches"),  # B17.6 (CR15)
        ("users", "Users", "/users"),
    ],
}
HOME_LINKS: dict[str, list[tuple[str, str, str]]] = {
    c.SUPER_ADMIN: [_ACTIVITY, _SHORTFALLS, _SELL, _FIND, _RECEIVE, _SALES, _CATEGORIES],  # menu full
    c.WAREHOUSE_ADMIN: [_ACTIVITY, _SHORTFALLS, _CATEGORIES],  # OQ-25: own location's activity only (OQ-5)
    c.BRANCH_ADMIN: [_ACTIVITY, _SHORTFALLS, _SALES],  # menu is full (5): Sales is a Home tile
}


def menu_for(role: str | None) -> list[dict[str, str]]:
    return [{"key": k, "label": label, "path": p} for k, label, p in MENUS.get(role or "", [])]


def home_links_for(role: str | None) -> list[dict[str, str]]:
    """Home tiles, separate from the max-5 `menu` (OQ-23)."""
    return [{"key": k, "label": label, "path": p} for k, label, p in HOME_LINKS.get(role or "", [])]

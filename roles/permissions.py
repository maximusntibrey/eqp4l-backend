"""Permission engine from docs/design/PERMISSION_TABLE.md (approved). Deny by default.

`ROLE_ACTIONS` is the table's MVP matrix reduced to the contract's ActionPermission codes.
Branch rules (section 2) are checked by `can_act_in` / `require_location`.

B12.1: the CR2 matrix (PERMISSION_TABLE.md section A, rows M1 to M26) is encoded here; `central_warehouse` is
the warehouse side of Warehouse Admin over every warehouse (D10, OQ-52).
"""

from typing import Any

from rest_framework.permissions import BasePermission
from rest_framework.request import Request

from accounts.models import User
from accounts.permissions import IsActiveAccount, PasswordChangeNotRequired
from branches.models import Location, LocationKind
from config.errors import ApiError
from roles import constants as c
from roles.models import UserPermission
from roles.services import active_role

ACTIONS = [
    "users.manage",
    "users.view",
    "branches.manage",
    "branches.view",
    "working_branch.select",
    "items.view",
    "items.manage",
    "items.view_cost",
    "prices.manage",
    "stock.view",
    "stock.lookup_other_branches",
    "goods_receipts.manage",
    "dispatches.create",
    "dispatches.view",
    "dispatches.waiting",
    "dispatches.receive",
    "sales.record",  # OQ-23 (v0.1.2): menu actions for Sell, Activity, Find; Receive is dispatches.receive
    "activity.view",
    "find.use",
    "dashboard.view",  # row 40: Home dashboard (SA, WA, BA)
    "sales.cancel",  # row 39 (v0.4.2): SA, BA own branch
    "items.import",  # rows 19, 20 (v0.4.2): SA, WA
    "shortfalls.resolve",  # rows 33-35 (v0.5.0): view and resolve dispatch shortfalls, SA, WA, BA
    "design_system.view",  # row 50 (v0.7.0): frontend /design-system showcase, SA only
    "goods_receipts.view",  # row 27 (v0.8.0): list and read receipts; SA, WA (own warehouse), central (all)
    # CR2 matrix revision (B12.1). One action per matrix row that had none; M-numbers: PERMISSION_TABLE s.A.
    "prices.view_all_ranges",  # M4: every base range and branch override (SA, WA); others see own branch only
    "warehouse.view",  # M6: warehouse page and stock levels (SA, WA, central; BA own branch's assignments)
    "warehouse.adjust",  # M8: damage, loss, found, count correction (SA, WA, central)
    "transfers.branch_to_branch",  # M10: assign stock to another branch (SA; BA own branch's stock)
    "receipts.download",  # M14: download or share an e-receipt (SA all branches; BA, FS own branch)
    "reports.sales",  # M16: sales reports (SA all branches, BA own branch)
    "reports.stock",  # M17: stock reports (SA, WA, central, BA own branch)
    "price_requests.submit",  # M18: Branch Admin, own branch only
    "price_requests.decide",  # M19: approve or reject price change requests (SA, WA)
    "price_requests.view",  # M20: SA, WA all; BA the own branch's
    "notifications.view",  # B12.10: read and mark read one's own notifications (every role)
    "customers.view",  # M25 (B13.18): SA, WA all customers; BA, FS only customers of the own branch's sales
    "customers.edit",  # M26 (B13.18): SA, WA
    "adjustments.request",  # M27 (B16.1): file a branch stock adjustment or reversal (SA, BA own branch, FS)
    "adjustments.approve",  # M28 (B16.1): decide one (SA; BA own branch, never their own request)
    # CR17 (BST1.1, PERMISSION_TABLE section C): the online store. Super Admin and Website Admin hold all but
    # `shop.orders.fulfil`, which is the branch pickup action of Branch Admin and Front Staff (own branch).
    "shop.content.manage",  # banners, pages, collections (store CMS)
    "shop.catalogue.publish",  # publish-online flag and online item fields
    "shop.orders.view",  # online orders, all branches
    "shop.orders.manage",  # cancel and refund online orders
    "shop.orders.fulfil",  # enter or scan an order code, mark ready, collected, refuse: own branch only
    "shop.reports.view",  # online sales, abandoned orders, refunds
    "shop.settings.manage",  # pickup per branch, hours, reservation windows, contacts
    # CR16 (BSV1.1, PERMISSION_TABLE section D): the Services module. Branch rules: Branch Admin and Front
    # Staff act in their own branch only; Super Admin and Warehouse Admin in every branch.
    "services.view",  # read customers, service types, jobs
    "services.manage",  # create customers and jobs, edit a job, move it through its states
    "services.assign",  # assign or change the provider (technician or vendor) of a job
    "services.catalog.manage",  # create and edit service types (SA, WA)
    "services.settings.manage",  # tolerance, tax, deposit, verbal threshold, abandoned days (SA)
]

_EVERYONE = {
    "find.use",  # rows 13, 22
    "branches.view",
    "items.view",
    "stock.view",
    "stock.lookup_other_branches",
    "dispatches.view",
    "notifications.view",
}
# Actions the Super Admin does not hold: submitting a price change request is Branch Admin only (M18).
_NOT_SUPER_ADMIN = {"price_requests.submit"}
ROLE_ACTIONS: dict[str, frozenset[str]] = {
    c.SUPER_ADMIN: frozenset(
        a for a in ACTIONS if a not in _NOT_SUPER_ADMIN
    ),  # recorded under the SA's own ID
    c.WAREHOUSE_ADMIN: frozenset(
        _EVERYONE
        | {
            "users.view",  # warehouse only (OQ-5)
            "items.manage",
            "items.view_cost",
            "prices.manage",  # M2: by role (was a per-person grant)
            "prices.view_all_ranges",  # M4
            "goods_receipts.manage",
            "goods_receipts.view",
            "dispatches.create",
            "activity.view",  # row 41: warehouse users' events (M21)
            "items.import",
            "dashboard.view",
            "shortfalls.resolve",
            "warehouse.view",
            "warehouse.adjust",
            "reports.stock",
            "price_requests.decide",
            "price_requests.view",
            "customers.view",
            "customers.edit",
            "services.view",
            "services.manage",
            "services.assign",
            "services.catalog.manage",
        }
    ),
    # The warehouse side of WA across every warehouse (owner 2026-11-30 D10, signed 2026-12-01 OQ-52; see
    # `can_act_in`). No selling, no user management, no cost, no catalogue, price or customer rights, no
    # audit,
    # no dashboard, no shortfall resolution. It still READS items for Find and stock lines (`items.view`).
    c.CENTRAL_WAREHOUSE: frozenset(
        _EVERYONE
        | {
            "goods_receipts.manage",
            "goods_receipts.view",
            "dispatches.create",
            "warehouse.view",
            "warehouse.adjust",
            "reports.stock",
        }
    ),
    c.BRANCH_ADMIN: frozenset(
        _EVERYONE
        | {
            "users.view",
            "dispatches.waiting",
            "dispatches.receive",  # M11: the receiving Branch Admin
            "sales.record",
            "sales.cancel",
            "activity.view",  # M21: events by users of the own branch
            "dashboard.view",
            "shortfalls.resolve",
            "warehouse.view",  # M6: own branch's assignments only
            "transfers.branch_to_branch",  # M10: own branch's stock only
            "receipts.download",
            "reports.sales",
            "reports.stock",
            "price_requests.submit",
            "price_requests.view",
            "customers.view",  # M25: customers of the own branch's sales only
            "adjustments.request",  # M27: own branch
            "adjustments.approve",  # M28: own branch, not their own request
            "shop.orders.fulfil",  # CR17: the own branch's pickup orders only (can_act_in)
            "services.view",  # CR16: own branch's jobs only
            "services.manage",
            "services.assign",
        }  # own branch (OQ-5)
    ),
    # CR17: shop.* only, plus its own notifications. No stock, cost, user, transfer, POS action or location.
    c.WEBSITE_ADMIN: frozenset(
        {
            "notifications.view",
            "shop.content.manage",
            "shop.catalogue.publish",
            "shop.orders.view",
            "shop.orders.manage",
            "shop.reports.view",
            "shop.settings.manage",
        }
    ),
    # M6: Front Staff have no warehouse or dispatch reads. M11: they cannot approve receipts.
    c.FRONT_STAFF: frozenset(
        (_EVERYONE - {"dispatches.view"})
        | {
            "working_branch.select",
            "dispatches.waiting",
            "sales.record",
            "receipts.download",
            "customers.view",
            "adjustments.request",  # M27: the working branch (OQ-78)
            "shop.orders.fulfil",  # CR17: the working branch's pickup orders only (can_act_in)
            "services.view",  # CR16: the working branch's jobs only
            "services.manage",
        }
    ),
}
# Per-person grants are retired by CR2 (D12): `receive_stock` and `manage_prices` no longer add any action
# (price ranges belong to SA and WA by role, receipt approval to SA and the receiving BA). The codes stay for
# rows already stored; `discount` never had an action.
GRANT_ACTIONS: dict[str, str] = {}


def active_grants(user: User) -> list[str]:
    """Active per-person permission codes (revoked rows are kept but ignored)."""
    held = set(
        UserPermission.objects.filter(user=user, revoked_at__isnull=True).values_list("permission", flat=True)
    )
    return [p for p in c.PERSON_PERMISSIONS if p in held]


def effective_actions(user: User, role: str | None = None) -> list[str]:
    """Actions the user may perform in the active role, in contract order."""
    role = role or active_role(user)
    allowed = set(ROLE_ACTIONS.get(role or "", frozenset()))
    allowed |= {GRANT_ACTIONS[g] for g in active_grants(user) if g in GRANT_ACTIONS}
    return [a for a in ACTIONS if a in allowed]


def has_action(user: Any, action: str) -> bool:
    if not (user and user.is_authenticated and user.is_active) or user.must_change_password:
        return False
    return action in effective_actions(user)


def require_action(user: Any, action: str) -> None:
    """Service-layer check for critical operations (SKILLS Authentication: permission classes plus this)."""
    if not has_action(user, action):
        raise ApiError(403, "permission_denied", "Your role is not allowed to do this.")


def action_permissions(action: str) -> list[type[BasePermission]]:
    """DRF `permission_classes` for one table action, e.g. action_permissions("items.manage").

    Keeps the project defaults (active account, no pending password change) and adds the role check,
    so a view that names an action can never be more open than the default.
    """

    class HasAction(BasePermission):
        def has_permission(self, request: Request, view: Any) -> bool:
            return has_action(request.user, action)

    HasAction.__name__ = f"HasAction[{action}]"
    return [IsActiveAccount, PasswordChangeNotRequired, HasAction]


def working_location_id(user: User, session: Any) -> int | None:
    """The active location id: BA/WA permanent location; FS and SA the one chosen in the session (B3.1)."""
    role = active_role(user)
    if role in (c.BRANCH_ADMIN, c.WAREHOUSE_ADMIN):
        return user.permanent_location_id
    chosen = session.get("working_branch_id") if session is not None else None
    return int(chosen) if chosen else None


def can_act_in(user: User, location: Location, session: Any = None) -> bool:
    """Branch rules (table s2): SA anywhere; WA/BA their own location; FS the chosen active branch."""
    if not (user.is_active and location.is_active):
        return False
    role = active_role(user)
    if role == c.SUPER_ADMIN:
        return True
    if role == c.CENTRAL_WAREHOUSE:  # D10: every warehouse, never a branch
        return location.kind == LocationKind.WAREHOUSE
    return role is not None and working_location_id(user, session) == location.id


def require_location(user: User, location: Location, session: Any = None) -> None:
    if not can_act_in(user, location, session):
        raise ApiError(403, "wrong_branch", "You cannot act in that branch.")

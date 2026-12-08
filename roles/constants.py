"""Role and per-person permission codes (ERD roles, user_permissions; contract RoleCode)."""

SUPER_ADMIN = "super_admin"
WAREHOUSE_ADMIN = "warehouse_admin"
BRANCH_ADMIN = "branch_admin"
FRONT_STAFF = "front_staff"
CENTRAL_WAREHOUSE = "central_warehouse"  # the warehouse side of WA over every warehouse (D10, OQ-52)
WEBSITE_ADMIN = "website_admin"  # CR17 (BST1.1): the online store's admin; `shop.*` actions only

# Order matters: the first role a user holds is their active role until role switching (Sprint 5).
ROLE_PRIORITY = [SUPER_ADMIN, WAREHOUSE_ADMIN, CENTRAL_WAREHOUSE, BRANCH_ADMIN, FRONT_STAFF, WEBSITE_ADMIN]
ROLE_NAMES = {
    SUPER_ADMIN: "Super Admin",
    WAREHOUSE_ADMIN: "Warehouse Admin",
    BRANCH_ADMIN: "Branch Admin",
    FRONT_STAFF: "Front Staff",
    CENTRAL_WAREHOUSE: "Central Warehouse",
    WEBSITE_ADMIN: "Website Admin",
}

RECEIVE_STOCK = "receive_stock"
MANAGE_PRICES = "manage_prices"
DISCOUNT = "discount"
PERSON_PERMISSIONS = [RECEIVE_STOCK, MANAGE_PRICES, DISCOUNT]

# CR14 (B17.5): role-scoped assignment. A per-person permission may only be held by a user whose role allows
# it; the location kind a role may be pinned to. The server enforces both; the user screens read them from
# GET /users/assignment-rules/. (`receive_stock` Front Staff only is the rule from table section 3; price
# rights belong to SA and WA by role, CR2; `discount` is open, see tasks.md OQ-B17-1.)
ROLE_PERMISSIONS: dict[str, tuple[str, ...]] = {
    SUPER_ADMIN: (MANAGE_PRICES, DISCOUNT),
    WAREHOUSE_ADMIN: (MANAGE_PRICES, DISCOUNT),
    BRANCH_ADMIN: (DISCOUNT,),
    FRONT_STAFF: (RECEIVE_STOCK, DISCOUNT),
    CENTRAL_WAREHOUSE: (),
    WEBSITE_ADMIN: (),
}
# "branch", "warehouse" or "none": the kind of permanent location the role takes (Front Staff choose a working
# branch each day and have no permanent one; Super Admin and Central Warehouse have none).
ROLE_LOCATION_KIND: dict[str, str] = {
    SUPER_ADMIN: "none",
    WAREHOUSE_ADMIN: "warehouse",
    BRANCH_ADMIN: "branch",
    FRONT_STAFF: "none",
    CENTRAL_WAREHOUSE: "none",
    WEBSITE_ADMIN: "none",
}


def allowed_permissions(role_codes: list[str]) -> list[str]:
    """Per-person permissions a user holding these roles may be granted, in contract order."""
    held = {p for r in role_codes for p in ROLE_PERMISSIONS.get(r, ())}
    return [p for p in PERSON_PERMISSIONS if p in held]

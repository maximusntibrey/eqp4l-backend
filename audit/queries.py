"""Activity log reads (B7.2, B14.1; PERMISSION_TABLE M21): the log is scoped by the ACTING user, in the query.

- Super Admin: every event.
- Warehouse Admin: events by users of the own warehouse (the warehouse's admins, and central_warehouse users
  acting there), including their item, category and price events, which carry no location.
- Branch Admin: events by users of the own branch (its admins, and the Front Staff who worked there).
- Front Staff, central_warehouse and roleless users: nothing (the endpoints refuse them with 403 first).

"Belongs to a place" is the actor's `actor_location`, stored with the event. Rows written before B14.1 have
none and the table is append-only, so for them the actor's current place answers: the permanent location,
or for Front Staff and central_warehouse the event's own location. Only metadata is returned; the stored
before/after values are never read here.
"""

from django.db.models import Q, QuerySet

from accounts.models import User
from audit.models import AuditEvent
from config.errors import ApiError
from roles import constants as c
from roles.models import UserRole
from roles.permissions import working_location_id
from roles.services import active_role

LOCATION_BOUND = (c.WAREHOUSE_ADMIN, c.BRANCH_ADMIN)
PLACELESS_WORKERS = (c.FRONT_STAFF, c.CENTRAL_WAREHOUSE)


def acting_in(location_id: int) -> Q:
    """Events by users who belong to this location (see the module docstring)."""
    unscoped = Q(actor_location__isnull=True)
    placeless = UserRole.objects.filter(role__code__in=PLACELESS_WORKERS).values("user_id")
    return (
        Q(actor_location_id=location_id)
        | (unscoped & Q(actor__permanent_location_id=location_id))
        | (
            unscoped
            & Q(actor__permanent_location__isnull=True, actor_id__in=placeless, location_id=location_id)
        )
    )


def with_role(role: str) -> Q:
    """Events by a user acting as this role; older rows with no stored role use the actor's current roles."""
    held = UserRole.objects.filter(role__code=role).values("user_id")
    return Q(actor_role=role) | Q(actor_role="", actor_id__in=held)


def scoped_events(user: User, session: object, branch_id: int | None = None) -> QuerySet[AuditEvent]:
    qs = AuditEvent.objects.select_related("location").order_by("-occurred_at", "-id")
    role = active_role(user)
    if role == c.SUPER_ADMIN:
        return qs.filter(location_id=branch_id) if branch_id else qs
    if role not in LOCATION_BOUND:
        return qs.none()
    own = working_location_id(user, session)
    if own is None:
        return qs.none()
    if branch_id is not None and branch_id != own:
        raise ApiError(403, "wrong_branch", "You can only see your own location's activity.")
    qs = qs.filter(acting_in(own))
    return qs.filter(location_id=branch_id) if branch_id else qs

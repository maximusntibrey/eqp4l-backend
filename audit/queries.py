"""Activity log reads (B7.2, B14.1; PERMISSION_TABLE M21): the log is scoped by the ACTING user, in the query.

- Super Admin: every event.
- Warehouse Admin: events by users of the own warehouse (the warehouse's admins, and central_warehouse users
  acting there), including their item, category and price events, which carry no location.
- Branch Admin: events by users of the own branch (its admins, and the Front Staff who worked there), plus the
  Super Admin's actions that TOUCH the own branch (its stock, sales, prices, and its users), B14.21 (owner
  OQ-53). Super Admin internal events stay hidden: working-branch choices, logins, and the administration of
  Super Admins or of other places.
- Front Staff, central_warehouse and roleless users: nothing (the endpoints refuse them with 403 first).

"Belongs to a place" is the actor's `actor_location`, stored with the event. Rows written before B14.1 have
none and the table is append-only, so for them the actor's current place answers: the permanent location,
or for Front Staff and central_warehouse the event's own location. Only metadata is returned; the stored
before/after values are never read here.
"""

from django.db.models import Q, QuerySet

from accounts.models import RetiredLoginId, User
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


# Super Admin events that are about the SA's own session, never about a branch (B14.21).
SA_INTERNAL_ACTIONS = (
    "working_branch_switched",
    "login_success",
    "login_failed",
    "logout",
    "password_changed",
)


def sa_touching(location_id: int) -> Q:
    """Super Admin actions that touch this branch: events recorded at it, and changes to its users.

    A user event has no location, so the target user's place decides. Super Admins have none, so the
    administration of another Super Admin never matches; nor does anything in `SA_INTERNAL_ACTIONS`.
    """
    at_place = Q(location_id=location_id)
    here = User.objects.filter(permanent_location_id=location_id)
    on_its_user = Q(target_type="user") & (
        Q(target_ref__in=here.values("login_id"))
        # events written before a CR13 rename carry the retired ID
        | Q(target_ref__in=RetiredLoginId.objects.filter(user__in=here).values("login_id"))
    )
    return with_role(c.SUPER_ADMIN) & (at_place | on_its_user) & ~Q(action__in=SA_INTERNAL_ACTIONS)


def retired_ids_matching(term: str) -> QuerySet[RetiredLoginId, str]:
    """Retired IDs of people whose current ID contains `term` (a search by the new ID finds old rows)."""
    return RetiredLoginId.objects.filter(user__login_id__icontains=term).values_list("login_id", flat=True)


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
    qs = qs.filter(acting_in(own) | sa_touching(own)) if role == c.BRANCH_ADMIN else qs.filter(acting_in(own))
    return qs.filter(location_id=branch_id) if branch_id else qs

"""notify(): the only way a notification is created (B12.10). Idempotent, scope-safe, never fatal.

Recipient rules:
- `recipient=user`: that user, when active.
- `role` (+ `location`): every active holder of the role. Branch Admin and Warehouse Admin are bound to a
  location, so they need `location` and only the holders whose permanent location is that one are chosen.
  Super Admin and central_warehouse are global (the location, if any, is only stored as context). Front
  Staff have no permanent location, so a role address to them is refused; address a person instead.
A failed notification must never roll back the business action: callers use `notify_safe`.
"""

import logging
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import QuerySet

from accounts.models import User, UserStatus
from branches.models import Location
from notifications.models import Notification
from roles import constants as c
from roles.models import UserRole

log = logging.getLogger(__name__)
LOCATION_BOUND = {c.BRANCH_ADMIN, c.WAREHOUSE_ADMIN}
GLOBAL_ROLES = {c.SUPER_ADMIN, c.CENTRAL_WAREHOUSE}
# Payload keys that would carry what a notification must never carry (cost, customer data, the minimum price).
FORBIDDEN_WORDS = ("cost", "customer", "phone", "email", "min_price", "minimum", "password", "token")


class NotifyError(ValueError):
    """A programming error in the caller (bad address or payload), not a user error."""


def _check_payload(payload: dict[str, Any]) -> None:
    for key in payload:
        if any(word in key.lower() for word in FORBIDDEN_WORDS):
            raise NotifyError(f"payload key {key!r} may not appear in a notification")


def role_recipients(role: str, location: Location | None) -> QuerySet[User]:
    if role == c.FRONT_STAFF or role not in c.ROLE_PRIORITY:
        raise NotifyError(f"cannot address role {role!r}")
    holders = User.objects.filter(
        status=UserStatus.ACTIVE, pk__in=UserRole.objects.filter(role__code=role).values("user_id")
    )
    if role in LOCATION_BOUND:
        if location is None:
            raise NotifyError(f"role {role!r} needs a location")
        holders = holders.filter(permanent_location=location)
    return holders.order_by("pk")


def notify(
    type: str,  # the column is called type
    *,
    recipient: User | None = None,
    role: str | None = None,
    location: Location | None = None,
    payload: dict[str, Any] | None = None,
    dedupe_key: str = "",
) -> list[Notification]:
    """Create the notification for each recipient; returns the rows created (none for repeats)."""
    if (recipient is None) == (role is None):
        raise NotifyError("address exactly one of recipient or role")
    data = payload or {}
    _check_payload(data)
    if recipient is not None:
        users = [recipient] if recipient.status == UserStatus.ACTIVE else []
    else:
        users = list(role_recipients(str(role), location))
    created: list[Notification] = []
    for user in users:
        fields = {
            "audience_role": role or "",
            "scope_location": location,
            "type": type,
            "payload": data,
        }
        if not dedupe_key:
            created.append(Notification.objects.create(recipient=user, **fields))
            continue
        try:
            with transaction.atomic():
                row, made = Notification.objects.get_or_create(
                    recipient=user, dedupe_key=dedupe_key, defaults=fields
                )
        except IntegrityError:  # a concurrent send of the same key won the race
            continue
        if made:
            created.append(row)
    return created


def notify_safe(type: str, **kwargs: Any) -> list[Notification]:
    """`notify`, but a failure is logged and swallowed in its own savepoint (never rolls back the caller)."""
    try:
        with transaction.atomic():
            return notify(type, **kwargs)
    except Exception:
        log.exception("notification %s could not be created", type)
        return []


def inbox(user: User) -> QuerySet[Notification]:
    """The caller's own notifications, newest first. The only read path."""
    return Notification.objects.filter(recipient=user)

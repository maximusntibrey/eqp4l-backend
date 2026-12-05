"""The audit service: the only writer of audit events. Rows are append-only."""

import uuid
from typing import Any

from django.http import HttpRequest

from accounts.models import User
from audit.models import AuditEvent
from branches.models import Location
from config.clientip import client_ip
from roles import constants as c
from roles.services import active_role

SESSION_BRANCH = "working_branch_id"  # branch_access.services.SESSION_KEY


def client_meta(request: HttpRequest | None) -> dict[str, Any]:
    """IP and device of the request. The IP is the client's, correct behind the host's proxy (B13.3)."""
    if request is None:
        return {"ip": None, "user_agent": ""}
    return {
        "ip": client_ip(request),
        "user_agent": request.META.get("HTTP_USER_AGENT", "")[:500],
    }


def _actor_location_id(
    actor: User | None, role: str, location: Location | None, request: HttpRequest | None
) -> int | None:
    """Where the acting user belongs, for the scoped audit log (B14.1).

    Their permanent location (Branch Admin, Warehouse Admin). Front Staff and central_warehouse have none, so
    it is the place they worked in: the event's location, else the working branch in the session. The Super
    Admin and the system belong to no place.
    """
    if actor is None:
        return None
    if actor.permanent_location_id:
        return actor.permanent_location_id
    if role not in (c.FRONT_STAFF, c.CENTRAL_WAREHOUSE):
        return None
    if location is not None:
        return location.pk
    session = getattr(request, "session", None)
    chosen = session.get(SESSION_BRANCH) if session is not None else None
    if chosen and Location.objects.filter(pk=chosen).exists():
        return int(chosen)
    return None


def record_event(
    action: str,
    *,
    request: HttpRequest | None = None,
    actor: User | None = None,
    actor_login_id: str = "",
    actor_role: str = "",
    location: Location | None = None,
    target_type: str = "",
    target_ref: str = "",
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    is_self_approval: bool = False,
    operation_id: uuid.UUID | None = None,
) -> AuditEvent:
    """Write one audit event. Never pass passwords or tokens in before/after.

    The acting role is looked up when the caller did not pass it, and the actor's place is stored, so the log
    can be scoped by the acting user (B14.1).
    """
    role = actor_role or ((active_role(actor) or "") if actor else "")
    return AuditEvent.objects.create(
        actor=actor,
        actor_login_id=actor_login_id or (actor.login_id if actor else ""),
        actor_role=role,
        actor_location_id=_actor_location_id(actor, role, location, request),
        location=location,
        action=action,
        target_type=target_type,
        target_ref=target_ref,
        before_values=before,
        after_values=after,
        is_self_approval=is_self_approval,
        operation_id=operation_id,
        **client_meta(request),
    )

"""Overdue assignment and transfer reminders (B17.1, scheduler job).

An assignment is a dispatch, so one job covers both. A dispatch still in transit after
`DISPATCH_OVERDUE_HOURS` (default 48, detailed requirements) reminds the receiving side and the sending side
through the single notification system, once per person and dispatch (the dedupe key). Rerunning is safe.
"""

from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone

from branches.models import Location, LocationKind
from notifications.services import notify_safe
from roles import constants as c
from transfers.models import Dispatch, DispatchStatus

TYPE = "dispatch_overdue"


def _admin_role(location: Location, *, receiving: bool) -> str:
    if location.kind == LocationKind.BRANCH:
        return c.BRANCH_ADMIN
    # Warehouse receipts are Super Admin only (OQ-59); a sending warehouse is run by its Warehouse Admin.
    return c.SUPER_ADMIN if receiving else c.WAREHOUSE_ADMIN


def send_overdue_reminders(now: datetime | None = None) -> int:
    """Remind about every overdue in-transit dispatch; returns how many dispatches produced a new reminder."""
    now = now or timezone.now()
    cutoff = now - timedelta(hours=int(settings.DISPATCH_OVERDUE_HOURS))
    overdue = (
        Dispatch.objects.filter(status=DispatchStatus.IN_TRANSIT, dispatched_at__lte=cutoff)
        .select_related("origin_location", "destination_location")
        .order_by("pk")
    )
    reminded = 0
    for d in overdue:
        payload = {
            "dispatch_id": d.pk,
            "reference": d.reference,
            "origin": d.origin_location.name,
            "destination": d.destination_location.name,
            "hours": int((now - d.dispatched_at).total_seconds() // 3600),
        }
        made = 0
        for location, receiving in ((d.destination_location, True), (d.origin_location, False)):
            made += len(
                notify_safe(
                    TYPE,
                    role=_admin_role(location, receiving=receiving),
                    location=location,
                    payload=payload,
                    dedupe_key=f"{TYPE}:{d.pk}",
                )
            )
        reminded += 1 if made else 0
    return reminded

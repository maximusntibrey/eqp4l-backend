"""The job state machine (BSV1.3, plan section 4): one transition endpoint, every rule on the server.

`transition_job` runs in one transaction under a row lock: scope (404), optimistic version (409), allowed
move (409 `invalid_status_transition`), role (403), payload (400), guards (409 `transition_blocked`), then
the change, the timeline entry and the audit event. A forbidden move changes nothing.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import User
from audit.services import record_event
from config.errors import ApiError
from inventory.pricing import accra_today
from roles import constants as c
from roles.permissions import require_action
from roles.services import active_role
from services import money
from services.flag import get_settings
from services.models import (
    TERMINAL_STATUSES,
    JobStatus,
    QuoteState,
    ServiceJob,
    ServiceTimelineEntry,
    TimelineKind,
    VendorHandoff,
)
from services.scope import can_see_location

ALL_ROLES = frozenset({c.SUPER_ADMIN, c.WAREHOUSE_ADMIN, c.BRANCH_ADMIN, c.FRONT_STAFF})
ADMINS = frozenset({c.SUPER_ADMIN, c.WAREHOUSE_ADMIN, c.BRANCH_ADMIN})  # "admin" roles (OQ-BSV1-2)
S = JobStatus


@dataclass
class Ctx:
    job: ServiceJob
    actor: User
    role: str
    reason: str
    payload: dict[str, Any]
    now: Any = field(default_factory=timezone.now)


def blocked(message: str, field_name: str | None = None) -> ApiError:
    return ApiError(409, "transition_blocked", message, field_name)


def bad(message: str, field_name: str) -> ApiError:
    return ApiError(400, "validation_error", message, field_name)


def need_reason(ctx: Ctx) -> None:
    if not ctx.reason.strip():
        raise bad("Give a reason.", "reason")


def text_payload(ctx: Ctx, key: str, label: str) -> str:
    value = str(ctx.payload.get(key, "") or "").strip()
    if not value:
        raise bad(f"Enter {label}.", key)
    if len(value) > 300:
        raise bad("Use at most 300 characters.", key)
    return value


def open_handoff(job: ServiceJob) -> VendorHandoff | None:
    return job.handoffs.filter(received_back_at__isnull=True).order_by("-sent_at", "-id").first()


def last_handoff(job: ServiceJob) -> VendorHandoff | None:
    return job.handoffs.order_by("-sent_at", "-id").first()


# ---- guards -----------------------------------------------------------------------------------------------


def g_provider_assigned(ctx: Ctx) -> None:
    if not ctx.job.provider_type:
        raise blocked("Assign a technician or a vendor first.", "provider_type")


def g_quote_issued(ctx: Ctx) -> None:
    quote = money.current_quote(ctx.job)
    if quote is None or quote.state != QuoteState.ISSUED or not quote.lines.exists():
        raise blocked("Issue a quote with at least one line first.")


def g_quote_approved(ctx: Ctx) -> None:
    quote = money.current_quote(ctx.job)
    if quote is None or quote.state != QuoteState.APPROVED:
        raise blocked("Record the customer's approval of the current quote first.")
    approved_at = quote.approved_at
    if (
        quote.valid_until is not None
        and approved_at is not None
        and approved_at.astimezone(timezone.get_current_timezone()).date() > quote.valid_until
    ):
        raise blocked("The quote had expired when it was approved. Issue a new revision.")
    went_back = (
        ctx.job.timeline.filter(kind=TimelineKind.STATUS, to_status=S.QUOTED)
        .order_by("-created_at", "-id")
        .first()
    )
    if approved_at is not None and went_back is not None and approved_at < went_back.created_at:
        raise blocked(
            "The job went back to quoted after this approval. Issue a new revision and record its approval."
        )


def p_decline(ctx: Ctx) -> None:
    need_reason(ctx)
    fee = str(ctx.payload.get("diagnostic_fee", ""))
    if fee not in ("none_due", "charged", "waived"):
        raise bad("Say whether the diagnostic fee is none_due, charged or waived.", "diagnostic_fee")
    if fee == "waived":
        text_payload(ctx, "waiver_reason", "the reason the fee is waived")


def g_decline(ctx: Ctx) -> None:
    if ctx.payload.get("diagnostic_fee") == "charged" and money.net_paid(ctx.job) <= 0:
        raise blocked(
            "Record the diagnostic fee payment first, or mark it waived with a reason.", "diagnostic_fee"
        )


def override_allowed(ctx: Ctx, key: str) -> bool:
    """An admin may override a guard with `<key>: true` and a reason; anyone else may not."""
    if not ctx.payload.get(key):
        return False
    if ctx.role not in ADMINS:
        raise ApiError(403, "permission_denied", "Only an admin can override this.")
    need_reason(ctx)
    return True


def g_start_in_house(ctx: Ctx) -> None:
    if ctx.job.provider_type != "in_house":
        raise blocked("This job is assigned to a vendor. Send it to the vendor instead.", "provider_type")
    short = money.deposit_required(ctx.job) - money.net_paid(ctx.job)
    if short > 0 and not override_allowed(ctx, "override_deposit"):
        raise blocked(f"The deposit of {money.deposit_required(ctx.job)} has not been paid yet.")


def p_send_to_vendor(ctx: Ctx) -> None:
    raw = ctx.payload.get("expected_back_on")
    try:
        when = date.fromisoformat(str(raw))
    except ValueError:
        raise bad("Enter the date the device is expected back (YYYY-MM-DD).", "expected_back_on") from None
    if when < accra_today():
        raise bad("The expected return date cannot be in the past.", "expected_back_on")


def g_send_to_vendor(ctx: Ctx) -> None:
    job = ctx.job
    if job.provider_type != "vendor" or job.vendor is None:
        raise blocked("This job is assigned to an in-house technician. Start it instead.", "provider_type")
    if not job.vendor.is_active:
        raise blocked("That vendor is deactivated and cannot receive new work.", "vendor_id")
    short = money.deposit_required(job) - money.net_paid(job)
    if short > 0 and not override_allowed(ctx, "override_deposit"):
        raise blocked(f"The deposit of {money.deposit_required(job)} has not been paid yet.")


def e_send_to_vendor(ctx: Ctx) -> None:
    if ctx.job.vendor is None:  # the guard has checked it; this keeps the type honest
        raise blocked("Assign a vendor first.", "vendor_id")
    VendorHandoff.objects.create(
        job=ctx.job,
        vendor=ctx.job.vendor,
        sent_at=ctx.now,
        sent_by=ctx.actor,
        expected_back_on=date.fromisoformat(str(ctx.payload["expected_back_on"])),
    )


def g_device_back(ctx: Ctx) -> None:
    """A vendor job can only finish once the device is back and the outcome recorded (plan 4)."""
    if ctx.job.status != S.AT_VENDOR:
        return
    handoff = last_handoff(ctx.job)
    if handoff is None or handoff.received_back_at is None:
        raise blocked("Record the device's return from the vendor first.")
    if not handoff.outcome:
        raise blocked("Record the vendor's outcome first.")


def p_ready(ctx: Ctx) -> None:
    days = ctx.payload.get("warranty_days")
    if days is not None and (not isinstance(days, int) or isinstance(days, bool) or not 0 <= days <= 3650):
        raise bad("Warranty days must be a whole number from 0 to 3650.", "warranty_days")


def e_ready(ctx: Ctx) -> None:
    ctx.job.ready_at = ctx.now
    days = ctx.payload.get("warranty_days")
    ctx.job.warranty_days = ctx.job.service_type.default_warranty_days if days is None else days


def p_reason(ctx: Ctx) -> None:
    need_reason(ctx)


def p_collect(ctx: Ctx) -> None:
    text_payload(ctx, "collector_name", "the name of the person collecting")


def g_collect(ctx: Ctx) -> None:
    owing = money.balance(ctx.job)
    if owing > 0 and not override_allowed(ctx, "override_balance"):
        raise blocked(f"The customer still owes {owing}.")


def e_collect(ctx: Ctx) -> None:
    job = ctx.job
    job.collected_at = ctx.now
    job.collector_name = str(ctx.payload["collector_name"]).strip()
    if job.warranty_days:
        job.warranty_expires_on = accra_today() + timedelta(days=job.warranty_days)


def p_cancel(ctx: Ctx) -> None:
    need_reason(ctx)
    decision = ctx.payload.get("deposit_decision")
    if decision not in (None, "refunded", "retained"):
        raise bad("Deposit decision must be refunded or retained.", "deposit_decision")


def g_cancel(ctx: Ctx) -> None:
    if open_handoff(ctx.job) is not None:
        raise blocked("The device is at a vendor. Record its return first.")
    if money.unreturned_parts(ctx.job):
        raise blocked("Return the parts issued to this job to stock (or write them off) first.")
    paid = money.net_paid(ctx.job)
    if paid > 0:
        decision = ctx.payload.get("deposit_decision")
        if decision is None:
            raise blocked("Say what happens to the money paid: refunded or retained.", "deposit_decision")
        if decision == "refunded":
            raise blocked("Refund the money paid first.", "deposit_decision")


def p_abandon(ctx: Ctx) -> None:
    text_payload(ctx, "contact_notes", "the attempts made to contact the customer")


def g_abandon(ctx: Ctx) -> None:
    ready_at = ctx.job.ready_at
    waited = (ctx.now - ready_at).days if ready_at is not None else 0
    limit = get_settings().abandoned_days
    if waited < limit:
        raise blocked(
            f"A device can be marked abandoned only after {limit} days ready; this one waited {waited}."
        )


# ---- the table --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    roles: frozenset[str]
    payload: Callable[[Ctx], None] | None = None
    guard: Callable[[Ctx], None] | None = None
    effect: Callable[[Ctx], None] | None = None


NON_TERMINAL = [s for s in JobStatus if s not in TERMINAL_STATUSES]
TRANSITIONS: dict[tuple[str, str], Rule] = {
    (S.RECEIVED, S.DIAGNOSING): Rule(ALL_ROLES, guard=g_provider_assigned),
    (S.DIAGNOSING, S.QUOTED): Rule(ALL_ROLES, guard=g_quote_issued),
    (S.QUOTED, S.APPROVED): Rule(ALL_ROLES, guard=g_quote_approved),
    (S.QUOTED, S.DECLINED): Rule(ALL_ROLES, payload=p_decline, guard=g_decline),
    (S.APPROVED, S.IN_PROGRESS): Rule(ADMINS, guard=g_start_in_house),
    (S.APPROVED, S.AT_VENDOR): Rule(
        ADMINS, payload=p_send_to_vendor, guard=g_send_to_vendor, effect=e_send_to_vendor
    ),
    (S.IN_PROGRESS, S.QUOTED): Rule(ALL_ROLES, payload=p_reason),
    (S.AT_VENDOR, S.QUOTED): Rule(ALL_ROLES, payload=p_reason),
    (S.IN_PROGRESS, S.READY): Rule(ADMINS, payload=p_ready, guard=g_device_back, effect=e_ready),
    (S.AT_VENDOR, S.READY): Rule(ADMINS, payload=p_ready, guard=g_device_back, effect=e_ready),
    (S.IN_PROGRESS, S.UNREPAIRABLE): Rule(ADMINS, payload=p_reason, guard=g_device_back),
    (S.AT_VENDOR, S.UNREPAIRABLE): Rule(ADMINS, payload=p_reason, guard=g_device_back),
    (S.READY, S.COLLECTED): Rule(ALL_ROLES, payload=p_collect, guard=g_collect, effect=e_collect),
    (S.READY, S.ABANDONED): Rule(ADMINS, payload=p_abandon, guard=g_abandon),
    **{(s, S.CANCELLED): Rule(ADMINS, payload=p_cancel, guard=g_cancel) for s in NON_TERMINAL},
}


def allowed_targets(job: ServiceJob, role: str | None) -> list[str]:
    """The moves this role may attempt from the job's state (guards decide at the moment of the call)."""
    return [to for (frm, to), rule in TRANSITIONS.items() if frm == job.status and role in rule.roles]


def transition_job(
    request: HttpRequest | None,
    actor: User,
    session: Any,
    job_id: int,
    *,
    target: str,
    version: int,
    reason: str = "",
    payload: dict[str, Any] | None = None,
) -> ServiceJob:
    require_action(actor, "services.manage")
    role = active_role(actor) or ""
    with transaction.atomic():
        job = (
            ServiceJob.objects.select_for_update(of=("self",))
            .select_related("service_type", "vendor", "location")
            .filter(pk=job_id)
            .first()
        )
        if job is None or not can_see_location(actor, session, job.location_id):
            raise ApiError(404, "not_found", "No such job.")
        if job.version != version:
            raise ApiError(
                409, "version_conflict", "This job was changed by someone else. Reload it.", "version"
            )
        rule = TRANSITIONS.get((job.status, target))
        if rule is None:
            raise ApiError(
                409,
                "invalid_status_transition",
                f"A job that is {job.status.replace('_', ' ')} cannot become {target.replace('_', ' ')}.",
                "target",
            )
        if role not in rule.roles:
            raise ApiError(403, "permission_denied", "Your role is not allowed to make this change.")
        ctx = Ctx(job=job, actor=actor, role=role, reason=reason.strip(), payload=payload or {})
        if rule.payload:
            rule.payload(ctx)
        if rule.guard:
            rule.guard(ctx)
        previous = job.status
        job.status = target
        if rule.effect:
            rule.effect(ctx)
        job.version += 1
        job.save()
        ServiceTimelineEntry.objects.create(
            job=job,
            kind=TimelineKind.STATUS,
            from_status=previous,
            to_status=target,
            reason=ctx.reason[:300],
            data=_timeline_data(ctx.payload),
            actor=actor,
            actor_role=role,
            created_at=ctx.now,
        )
        record_event(
            "service_job_status_changed",
            request=request,
            actor=actor,
            actor_role=role,
            location=job.location,
            target_type="service_job",
            target_ref=job.reference,
            before={"status": previous},
            after={"status": target, "reason": ctx.reason[:300]},
        )
    return job


SAFE_PAYLOAD_KEYS = (
    "diagnostic_fee",
    "deposit_decision",
    "override_deposit",
    "override_balance",
    "expected_back_on",
    "warranty_days",
)


def _timeline_data(payload: dict[str, Any]) -> dict[str, Any]:
    """What the timeline keeps of the payload: decisions and dates, never free text about the customer."""
    return {k: payload[k] for k in SAFE_PAYLOAD_KEYS if k in payload}

"""Jobs (BSV1.3, CR16): create, read scope, edit and assign a provider. Status changes live in
`state_machine.transition_job` (the only way a status moves).

Optimistic locking: every change sends the job's `version`; a stale one is 409 `version_conflict`. Closed jobs
(collected, declined, cancelled, abandoned, unrepairable) are read-only. Audit rows carry field names, never
the customer's details.
"""

import re
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.http import HttpRequest

from accounts.models import User, UserStatus
from audit.services import record_event
from branches.models import Location, LocationKind
from config.errors import ApiError
from customers.models import Customer
from inventory.models import Item
from roles.permissions import has_action, require_action
from roles.services import active_role
from services import customers as customer_rules
from services.models import (
    TERMINAL_STATUSES,
    JobStatus,
    ProviderType,
    Series,
    ServiceJob,
    ServiceTimelineEntry,
    ServiceType,
    TimelineKind,
    Vendor,
    VendorPaymentAllocation,
)
from services.numbering import next_number
from services.scope import can_see_location, scope_location_id, sees_every_branch

EDITABLE = (
    "device_description",
    "device_brand",
    "device_model",
    "accessories",
    "intake_condition",
    "password_held",
    "fault_reported",
    "diagnosis",
    "priority",
    "expected_ready_date",
)
PROVIDER_KEYS = ("provider_type", "technician_id", "vendor_id")


def job_queryset(user: User, session: Any) -> Any:
    qs = ServiceJob.objects.select_related("location", "customer", "service_type", "technician", "vendor")
    if sees_every_branch(user):
        return qs
    loc = scope_location_id(user, session)
    return qs.filter(location_id=loc) if loc is not None else qs.none()


def lock_job(actor: User, session: Any, job_id: int) -> ServiceJob:
    """The job under a row lock, or 404 when it is not in the caller's scope. Quote, part and payment actions
    take this lock first, so they run one at a time per job."""
    job = (
        ServiceJob.objects.select_for_update(of=("self",))
        .select_related("location")
        .filter(pk=job_id)
        .first()
    )
    if job is None or not can_see_location(actor, session, job.location_id):
        raise ApiError(404, "not_found", "No such job.")
    return job


def search(qs: Any, text: str) -> Any:
    """Match the device, the customer's name, a phone fragment (any format) and an SJ number."""
    text = text.strip()[:100]
    if not text:
        return qs
    q = Q(device_description__icontains=text) | Q(customer__name__icontains=text)
    if re.fullmatch(r"[+\d\s-]{4,}", text):
        fragment = re.sub(r"\D", "", text).lstrip("0")  # stored numbers are +233...: drop a leading 0
        if fragment:
            q |= Q(customer__phone__contains=fragment)
    number = text.upper().removeprefix("SJ-").lstrip("0")
    if number.isdigit():
        q |= Q(number=int(number))
    return qs.filter(q)


def _branch_for_new_job(actor: User, session: Any, location_id: int | None) -> Location:
    if sees_every_branch(actor):
        if location_id is None:
            raise ApiError(
                400, "validation_error", "Choose the branch the device was received at.", "location_id"
            )
        location = Location.objects.filter(pk=location_id).first()
    else:
        own = scope_location_id(actor, session)
        if own is None:
            raise ApiError(400, "validation_error", "Choose a working branch first.", "location_id")
        if location_id is not None and location_id != own:
            raise ApiError(403, "wrong_branch", "You cannot act in that branch.")
        location = Location.objects.filter(pk=own).first()
    if location is None or location.kind != LocationKind.BRANCH or not location.is_active:
        raise ApiError(400, "validation_error", "Choose an active branch.", "location_id")
    return location


def _technician(user_id: int) -> User:
    tech = User.objects.filter(pk=user_id, status=UserStatus.ACTIVE).first()
    if tech is None or not has_action(tech, "services.view"):
        raise ApiError(
            400, "validation_error", "Choose an active staff member who works on services.", "technician_id"
        )
    return tech


def _vendor(vendor_id: int) -> Vendor:
    vendor = Vendor.objects.filter(pk=vendor_id).first()
    if vendor is None or not vendor.is_active:
        raise ApiError(400, "validation_error", "Choose an active vendor.", "vendor_id")
    return vendor


def resolve_provider(data: dict[str, Any]) -> tuple[str, User | None, Vendor | None]:
    """The (type, technician, vendor) a request names: in-house needs a technician, vendor needs a vendor."""
    kind = data.get("provider_type", "")
    if kind == ProviderType.IN_HOUSE:
        if not data.get("technician_id") or data.get("vendor_id"):
            raise ApiError(
                400, "validation_error", "An in-house job needs a technician and no vendor.", "technician_id"
            )
        return kind, _technician(int(data["technician_id"])), None
    if kind == ProviderType.VENDOR:
        if not data.get("vendor_id") or data.get("technician_id"):
            raise ApiError(
                400, "validation_error", "A vendor job needs a vendor and no technician.", "vendor_id"
            )
        return kind, None, _vendor(int(data["vendor_id"]))
    raise ApiError(400, "validation_error", "Choose in_house or vendor.", "provider_type")


def create_job(request: HttpRequest | None, actor: User, session: Any, data: dict[str, Any]) -> ServiceJob:
    require_action(actor, "services.manage")
    location = _branch_for_new_job(actor, session, data.get("location_id"))
    provider = None
    if any(data.get(k) for k in PROVIDER_KEYS):
        require_action(actor, "services.assign")
        provider = resolve_provider(data)
    with transaction.atomic():
        customer = customer_rules.customer_queryset(actor, session).filter(pk=data["customer_id"]).first()
        if customer is None:
            raise ApiError(400, "validation_error", "Choose a customer you can see.", "customer_id")
        customer = Customer.objects.get(pk=customer.pk)
        archived = getattr(getattr(customer, "service_profile", None), "archived_at", None)
        if archived is not None:
            raise ApiError(409, "customer_archived", "That customer is archived.", "customer_id")
        stype = ServiceType.objects.filter(pk=data["service_type_id"], is_active=True).first()
        if stype is None:
            raise ApiError(400, "validation_error", "Choose an active service type.", "service_type_id")
        item = None
        if data.get("item_id"):
            item = Item.objects.filter(pk=data["item_id"]).first()
            if item is None:
                raise ApiError(400, "validation_error", "No such item.", "item_id")
        number, _ = next_number(Series.JOB)
        job = ServiceJob.objects.create(
            number=number,
            location=location,
            customer=customer,
            service_type=stype,
            created_by=actor,
            item=item,
            provider_type=provider[0] if provider else "",
            technician=provider[1] if provider else None,
            vendor=provider[2] if provider else None,
            **{k: data[k] for k in EDITABLE if k in data},
        )
        customer_rules._link(customer, location)
        role = active_role(actor) or ""
        ServiceTimelineEntry.objects.create(
            job=job, kind=TimelineKind.CREATED, to_status=JobStatus.RECEIVED, actor=actor, actor_role=role
        )
        record_event(
            "service_job_created",
            request=request,
            actor=actor,
            actor_role=role,
            location=location,
            target_type="service_job",
            target_ref=job.reference,
            after={"service_type": stype.name, "provider_type": job.provider_type or None},
        )
        if provider:
            record_event(
                "service_provider_assigned",
                request=request,
                actor=actor,
                actor_role=role,
                location=location,
                target_type="service_job",
                target_ref=job.reference,
                after={"provider_type": job.provider_type},
            )
    return job


def update_job(
    request: HttpRequest | None, actor: User, session: Any, job_id: int, data: dict[str, Any]
) -> ServiceJob:
    """Edit a job's own fields and/or its provider. `data["version"]` is required."""
    require_action(actor, "services.manage")
    changes = {k: v for k, v in data.items() if k != "version"}
    if not changes:
        raise ApiError(400, "validation_error", "Send a field to change.", "device_description")
    provider_change = any(k in changes for k in (*PROVIDER_KEYS, "provider_reason"))
    if provider_change:
        require_action(actor, "services.assign")
    with transaction.atomic():
        job = (
            ServiceJob.objects.select_for_update(of=("self",))
            .select_related("service_type", "location")
            .filter(pk=job_id)
            .first()
        )
        if job is None or not can_see_location(actor, session, job.location_id):
            raise ApiError(404, "not_found", "No such job.")
        if job.version != data["version"]:
            raise ApiError(409, "version_conflict", "Someone else changed this job. Reload it.", "version")
        if job.status in TERMINAL_STATUSES:
            raise ApiError(409, "job_closed", "A closed job cannot be changed.")
        role = active_role(actor) or ""
        touched = [k for k in EDITABLE if k in changes and getattr(job, k) != changes[k]]
        for key in touched:
            setattr(job, key, changes[key])
        moved = _change_provider(request, actor, role, job, changes) if provider_change else False
        if not touched and not moved:
            return job  # nothing differs: no version bump, no row
        job.version += 1
        job.save()
        if touched:
            ServiceTimelineEntry.objects.create(
                job=job, kind=TimelineKind.EDIT, data={"fields": touched}, actor=actor, actor_role=role
            )
            record_event(
                "service_job_updated",
                request=request,
                actor=actor,
                actor_role=role,
                location=job.location,
                target_type="service_job",
                target_ref=job.reference,
                before={"fields": touched},
                after={"fields": touched},
            )
    return job


def _change_provider(
    request: HttpRequest | None, actor: User, role: str, job: ServiceJob, changes: dict[str, Any]
) -> bool:
    if job.status in (JobStatus.READY, *TERMINAL_STATUSES):
        raise ApiError(
            409, "job_closed", "The provider cannot change once the work is finished.", "provider_type"
        )
    named = {k: changes.get(k) for k in PROVIDER_KEYS}
    kind, tech, vendor = resolve_provider(named)
    unchanged = (kind, getattr(tech, "pk", None), getattr(vendor, "pk", None)) == (
        job.provider_type,
        job.technician_id,
        job.vendor_id,
    )
    if unchanged:
        return False
    reassigning = bool(job.provider_type)
    reason = str(changes.get("provider_reason", "") or "").strip()
    if reassigning and not reason:
        raise ApiError(400, "validation_error", "Give a reason for changing the provider.", "provider_reason")
    if job.handoffs.filter(received_back_at__isnull=True).exists():
        raise ApiError(
            409, "transition_blocked", "The device is at a vendor. Record its return first.", "provider_type"
        )
    if VendorPaymentAllocation.objects.filter(handoff__job=job).exists():
        raise ApiError(
            409, "transition_blocked", "Money was already paid to the vendor for this job.", "provider_type"
        )
    job.provider_type, job.technician, job.vendor = kind, tech, vendor
    ServiceTimelineEntry.objects.create(
        job=job,
        kind=TimelineKind.PROVIDER,
        reason=reason[:300],
        data={"provider_type": kind},
        actor=actor,
        actor_role=role,
    )
    record_event(
        "service_provider_changed" if reassigning else "service_provider_assigned",
        request=request,
        actor=actor,
        actor_role=role,
        location=job.location,
        target_type="service_job",
        target_ref=job.reference,
        after={"provider_type": kind, "reason": reason[:300]} if reassigning else {"provider_type": kind},
    )
    return True

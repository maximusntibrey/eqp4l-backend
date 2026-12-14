"""Parts from stock to a service job (BSV1.6, CR16; plan sections 3.6 and 5.5).

Stock moves only through `post_stock_changes` (atomic, row locks, idempotency key, ledger row and audit row in
one transaction). An issue takes the part from the job's own branch and is blocked by short stock; a return
puts it back at the same place, can never exceed what was issued, and is linked to the issue's ledger row.
The cost of a part on a job is the average cost at the moment of issue (a snapshot, never rewritten).

Parts may be issued while work is open (diagnosing, quoted, approved, in progress, at the vendor); returns are
refused only once the job is collected (a collected job is read-only), so a declined, cancelled, abandoned or
unrepairable job can send its parts back. Writing off the rest of a part is for the admin roles, with a
reason; the stock already left on issue, so it moves nothing and the cost stays on the job.
"""

import uuid
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.http import HttpRequest

from accounts.models import User
from audit.services import record_event
from config.errors import ApiError
from inventory.models import Item, ItemCost, ItemStatus
from roles.permissions import require_action
from roles.services import active_role
from services import money
from services.jobs import lock_job
from services.models import (
    JobStatus,
    ServiceJob,
    ServiceJobPart,
    ServicePartReturn,
    ServiceTimelineEntry,
    TimelineKind,
)
from services.state_machine import ADMINS
from stock_ledger.models import Bucket, MovementType, SourceType, StockMovement
from stock_ledger.services import StockChange, post_stock_changes

PARTS_OPEN = (
    JobStatus.DIAGNOSING,
    JobStatus.QUOTED,
    JobStatus.APPROVED,
    JobStatus.IN_PROGRESS,
    JobStatus.AT_VENDOR,
)
COST_ROLES = ADMINS  # SA, WA, and BA (own branch jobs only: branch scope already limits what they reach)


def bad(message: str, field: str) -> ApiError:
    return ApiError(400, "validation_error", message, field)


def find_part(job: ServiceJob, part_id: int) -> ServiceJobPart:
    part = (
        ServiceJobPart.objects.select_for_update(of=("self",))
        .select_related("item", "location", "issued_by")
        .filter(pk=part_id, job=job)
        .first()
    )
    if part is None:
        raise ApiError(404, "not_found", "No such part on this job.")
    return part


def outstanding(part: ServiceJobPart) -> int:
    """Quantity still on the job: not returned and not written off."""
    return 0 if part.written_off_reason else part.quantity - part.returned_quantity


def net_cost(part: ServiceJobPart) -> Decimal:
    """The cost that stays on the job: what was not returned, at the snapshot unit cost."""
    return money.cents(Decimal(part.quantity - part.returned_quantity) * part.unit_cost)


def _timeline(job: ServiceJob, actor: User, event: str, reason: str, data: dict[str, Any]) -> None:
    ServiceTimelineEntry.objects.create(
        job=job,
        kind=TimelineKind.PART,
        reason=reason[:300],
        data={"event": event, **data},
        actor=actor,
        actor_role=active_role(actor) or "",
    )


def _audit(
    request: HttpRequest | None, actor: User, job: ServiceJob, action: str, after: dict[str, Any]
) -> None:
    record_event(
        action,
        request=request,
        actor=actor,
        actor_role=active_role(actor) or "",
        location=job.location,
        target_type="service_job",
        target_ref=job.reference,
        after=after,
    )


def issue_part(
    request: HttpRequest | None,
    actor: User,
    session: Any,
    job_id: int,
    item_id: int,
    quantity: int,
    operation_id: uuid.UUID,
) -> ServiceJobPart:
    require_action(actor, "services.manage")
    role = active_role(actor) or ""
    with transaction.atomic():
        job = lock_job(actor, session, job_id)
        if job.status not in PARTS_OPEN:
            raise ApiError(
                409,
                "parts_not_allowed",
                "Parts can be issued only while the job is open for work.",
            )
        item = Item.objects.filter(pk=item_id).first()
        if item is None or item.status == ItemStatus.DRAFT:
            raise bad("Choose an item that is in the catalogue.", "item_id")
        # Read the cost under its row lock, like a sale does: the snapshot is never stale.
        cost = ItemCost.objects.select_for_update().filter(item=item).first()
        part = ServiceJobPart.objects.create(
            job=job,
            item=item,
            location=job.location,
            quantity=quantity,
            unit_cost=cost.average_cost if cost is not None else Decimal("0.0000"),
            cost_known=cost is not None,
            issued_by=actor,
        )
        post_stock_changes(
            [
                StockChange(
                    location=job.location,
                    item=item,
                    bucket=Bucket.ON_HAND,
                    delta=-quantity,
                    movement_type=MovementType.SERVICE_JOB_ISSUE,
                    source_type=SourceType.SERVICE_JOB,
                    source_id=job.pk,
                    source_line_id=part.pk,
                    source_ref=job.reference,
                )
            ],
            actor=actor,
            actor_role=role,
            actor_location=job.location,
            operation_id=operation_id,
        )
        data = {"part_id": part.pk, "sku": item.sku, "quantity": quantity}
        _timeline(job, actor, "issued", "", data)
        _audit(request, actor, job, "service_part_issued", data)
    return part


def return_part(
    request: HttpRequest | None,
    actor: User,
    session: Any,
    job_id: int,
    part_id: int,
    quantity: int,
    reason: str,
    operation_id: uuid.UUID,
) -> ServiceJobPart:
    require_action(actor, "services.manage")
    role = active_role(actor) or ""
    reason = reason.strip()
    with transaction.atomic():
        job = lock_job(actor, session, job_id)
        part = find_part(job, part_id)
        if job.status == JobStatus.COLLECTED:
            raise ApiError(409, "job_closed", "A collected job is read-only.")
        if part.written_off_reason:
            raise ApiError(409, "part_written_off", "This part was written off and cannot be returned.")
        if quantity > outstanding(part):
            raise ApiError(
                409,
                "return_exceeds_issue",
                f"Only {outstanding(part)} of this part can still be returned.",
                "quantity",
            )
        issue_row = StockMovement.objects.filter(
            source_type=SourceType.SERVICE_JOB,
            source_id=job.pk,
            source_line_id=part.pk,
            movement_type=MovementType.SERVICE_JOB_ISSUE,
            bucket=Bucket.ON_HAND,
        ).first()
        step = ServicePartReturn.objects.create(
            part=part, quantity=quantity, reason=reason, returned_by=actor
        )
        post_stock_changes(
            [
                StockChange(
                    location=part.location,
                    item=part.item,
                    bucket=Bucket.ON_HAND,
                    delta=quantity,
                    movement_type=MovementType.SERVICE_JOB_RETURN,
                    source_type=SourceType.SERVICE_JOB,
                    source_id=job.pk,
                    source_line_id=step.pk,
                    source_ref=job.reference,
                    reverses_movement_id=issue_row.pk if issue_row is not None else None,
                )
            ],
            actor=actor,
            actor_role=role,
            actor_location=part.location,
            operation_id=operation_id,
            note=reason,
        )
        part.returned_quantity += quantity
        part.save(update_fields=["returned_quantity"])
        data = {"part_id": part.pk, "sku": part.item.sku, "quantity": quantity}
        _timeline(job, actor, "returned", reason, data)
        _audit(request, actor, job, "service_part_returned", data)
    return part


def write_off_part(
    request: HttpRequest | None, actor: User, session: Any, job_id: int, part_id: int, reason: str
) -> ServiceJobPart:
    """Admins only: the part will not come back (damaged, fitted and failed). No stock moves."""
    require_action(actor, "services.manage")
    if active_role(actor) not in ADMINS:
        raise ApiError(403, "permission_denied", "Only an admin can write off a part.")
    reason = reason.strip()
    if not reason:
        raise bad("Say why the part is written off.", "reason")
    with transaction.atomic():
        job = lock_job(actor, session, job_id)
        part = find_part(job, part_id)
        if job.status == JobStatus.COLLECTED:
            raise ApiError(409, "job_closed", "A collected job is read-only.")
        if outstanding(part) <= 0:
            raise ApiError(409, "nothing_to_write_off", "Nothing of this part is left to write off.")
        left = outstanding(part)
        part.written_off_reason = reason[:200]
        part.save(update_fields=["written_off_reason"])
        data = {"part_id": part.pk, "sku": part.item.sku, "quantity": left}
        _timeline(job, actor, "written_off", reason, data)
        _audit(request, actor, job, "service_part_written_off", {**data, "reason": reason[:200]})
    return part

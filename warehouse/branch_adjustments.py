"""Branch-level stock adjustments and reversals with approval (B16.1, CR7).

A request (Front Staff, Branch Admin or Super Admin) never touches stock. The approver's decision does: an
approval posts a normal `StockAdjustment` through `warehouse.services.post_adjustment` (the one stock service:
balances locked, ledger and audit rows in the same transaction). A rejection only records the decision.

Rules: a Branch Admin approves requests of the own branch only and never their own; only a Super Admin may
approve their own request, and that is flagged in the audit trail (workflow spec 8.3). A reversal links a new
compensating adjustment to the original, which stays unchanged and visible. Request, decision, adjustment and
ledger rows are all append-only.
"""

import uuid
from typing import Any

from django.db import connection, transaction
from django.db.models import Q, QuerySet
from django.http import HttpRequest

from accounts.models import User
from audit.services import record_event
from branches.models import Location, LocationKind
from config.errors import ApiError
from inventory.models import Item, ItemStatus
from notifications.services import notify_safe
from roles import constants as c
from roles.permissions import require_action, require_location, working_location_id
from roles.services import active_role
from warehouse import services
from warehouse.models import (
    AdjustmentDecision,
    AdjustmentReason,
    AdjustmentRequest,
    AdjustmentRequestLine,
    RequestDecision,
    StockAdjustment,
)


class RequestStatus:
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


def requests_for(user: User) -> QuerySet[AdjustmentRequest]:
    """Requests the user may see (outside it is 404): SA all, BA the own branch, FS the ones they made."""
    qs = AdjustmentRequest.objects.select_related(
        "requested_by", "location", "reverses", "decision", "decision__decided_by", "decision__adjustment"
    ).prefetch_related("lines__item")
    role = active_role(user)
    if role == c.SUPER_ADMIN:
        return qs
    if role == c.BRANCH_ADMIN and user.permanent_location_id is not None:
        return qs.filter(location_id=user.permanent_location_id)
    return qs.filter(requested_by=user)


def status_of(row: AdjustmentRequest) -> str:
    decision = getattr(row, "decision", None)
    if decision is None:
        return RequestStatus.PENDING
    return RequestStatus.APPROVED if decision.decision == RequestDecision.APPROVED else RequestStatus.REJECTED


def _branch_for_request(actor: User, data: dict[str, Any], session: Any) -> Location:
    """BA: the own branch. FS: the chosen working branch. SA: `branch_id`, else the chosen working branch."""
    branch_id = data.get("branch_id") if active_role(actor) == c.SUPER_ADMIN else None
    if branch_id is None:
        branch_id = working_location_id(actor, session)
    if branch_id is None:
        raise ApiError(400, "validation_error", "Choose a branch.", "branch_id")
    branch = Location.objects.filter(pk=branch_id, kind=LocationKind.BRANCH, is_active=True).first()
    if branch is None:
        raise ApiError(400, "validation_error", "Choose an active branch.", "branch_id")
    return branch


def _next_reference() -> tuple[int, str]:
    with connection.cursor() as cursor:  # append-only row: take the id first, so the reference is final
        cursor.execute("SELECT nextval(pg_get_serial_sequence('warehouse_adjustmentrequest', 'id'))")
        new_id = int(cursor.fetchone()[0])
    return new_id, f"ADQ-{new_id:06d}"


def _checked_lines(lines: list[dict[str, Any]], reason_type: str) -> dict[int, Item]:
    seen: set[int] = set()
    for i, line in enumerate(lines):
        if line["item_id"] in seen:
            raise ApiError(400, "validation_error", "Each item can appear once.", f"lines[{i}].item_id")
        seen.add(line["item_id"])
        if reason_type == AdjustmentReason.COUNT_CORRECTION:
            if line.get("counted_quantity") is None:
                raise ApiError(
                    400, "validation_error", "Enter the counted quantity.", f"lines[{i}].counted_quantity"
                )
        elif line.get("quantity") is None:
            raise ApiError(400, "validation_error", "Enter a quantity above 0.", f"lines[{i}].quantity")
    items = {i.pk: i for i in Item.objects.filter(pk__in=seen)}
    for i, line in enumerate(lines):
        item = items.get(line["item_id"])
        if item is None or item.status == ItemStatus.DRAFT:
            raise ApiError(
                400, "validation_error", "Choose an item that has been used.", f"lines[{i}].item_id"
            )
    return items


def create_request(
    request: HttpRequest, actor: User, data: dict[str, Any], operation_id: uuid.UUID
) -> AdjustmentRequest:
    """File an adjustment or a reversal for approval. Changes no stock."""
    require_action(actor, "adjustments.request")
    reason = data["reason"].strip()
    if not reason:
        raise ApiError(400, "validation_error", "Say why the stock is adjusted.", "reason")
    reason_type: str = data["reason_type"]
    role = active_role(actor) or ""
    with transaction.atomic():
        original: StockAdjustment | None = None
        lines: list[dict[str, Any]] = data.get("lines") or []
        if reason_type == AdjustmentReason.REVERSAL:
            if lines:
                raise ApiError(400, "validation_error", "A reversal takes no lines.", "lines")
            if data.get("reverses_id") is None:
                raise ApiError(400, "validation_error", "Choose the adjustment to reverse.", "reverses_id")
            # lock the original: two requests to reverse it cannot both be filed
            original = (
                StockAdjustment.objects.select_for_update(of=("self",))
                .select_related("location")
                .filter(pk=data["reverses_id"])
                .first()
            )
            if original is None or original.location.kind != LocationKind.BRANCH:
                raise ApiError(400, "validation_error", "Choose a branch adjustment.", "reverses_id")
            location = original.location
            try:
                require_location(actor, location, request.session)
            except ApiError as exc:
                if exc.status != 403:
                    raise
                # out of the caller's branch looks the same as a missing id: no ids of other branches leak
                raise ApiError(400, "validation_error", "Choose a branch adjustment.", "reverses_id") from exc
            if original.reason_type == AdjustmentReason.REVERSAL:
                raise ApiError(409, "conflict", "A reversal cannot be reversed.", "reverses_id")
            if original.reversals.exists():
                raise ApiError(409, "conflict", "This adjustment is already reversed.", "reverses_id")
            open_requests = AdjustmentRequest.objects.filter(reverses=original).filter(
                Q(decision__isnull=True) | Q(decision__decision=RequestDecision.APPROVED)
            )
            if open_requests.exists():
                raise ApiError(409, "conflict", "A reversal of this adjustment is already waiting.")
            items: dict[int, Item] = {}
        else:
            if data.get("reverses_id") is not None:
                raise ApiError(400, "validation_error", "Only a reversal names an adjustment.", "reverses_id")
            if not lines:
                raise ApiError(400, "validation_error", "Add at least one line.", "lines")
            location = _branch_for_request(actor, data, request.session)
            require_location(actor, location, request.session)
            items = _checked_lines(lines, reason_type)
        new_id, reference = _next_reference()
        row = AdjustmentRequest.objects.create(
            id=new_id,
            reference=reference,
            location=location,
            reason_type=reason_type,
            reason=reason,
            reverses=original,
            requested_by=actor,
            requested_role=role,
            operation_id=operation_id,
        )
        AdjustmentRequestLine.objects.bulk_create(
            [
                AdjustmentRequestLine(
                    request=row,
                    item=items[ln["item_id"]],
                    quantity=ln.get("quantity"),
                    counted_quantity=ln.get("counted_quantity"),
                )
                for ln in lines
            ]
        )
        record_event(
            "adjustment_requested",
            request=request,
            actor=actor,
            actor_role=role,
            location=location,
            target_type="adjustment_request",
            target_ref=reference,
            after={
                "reason_type": reason_type,
                "reason": reason,
                "lines": len(lines),
                **({"reverses": original.reference} if original else {}),
            },
            operation_id=operation_id,
        )
    payload = {"request_id": row.pk, "reference": reference, "branch": location.name, "kind": reason_type}
    notify_safe(
        "adjustment_requested",
        role=c.BRANCH_ADMIN,
        location=location,
        payload=payload,
        dedupe_key=f"adjustment_requested:ba:{row.pk}",
    )
    notify_safe(
        "adjustment_requested",
        role=c.SUPER_ADMIN,
        location=location,
        payload=payload,
        dedupe_key=f"adjustment_requested:sa:{row.pk}",
    )
    return row


def decide_request(
    request: HttpRequest,
    actor: User,
    request_id: int,
    data: dict[str, Any],
    operation_id: uuid.UUID,
) -> AdjustmentDecision:
    """Approve (posts the adjustment, atomically) or reject (reason required) one pending request."""
    require_action(actor, "adjustments.approve")
    verdict: str = data["decision"]
    note = (data.get("note") or "").strip()
    if verdict == RequestDecision.REJECTED and not note:
        raise ApiError(400, "validation_error", "Say why the request is rejected.", "note")
    role = active_role(actor) or ""
    with transaction.atomic():
        found = requests_for(actor).filter(pk=request_id).values_list("pk", flat=True).first()
        if found is None:
            raise ApiError(404, "not_found", "Request not found.")
        row = (
            AdjustmentRequest.objects.select_for_update(of=("self",))
            .select_related("location", "reverses")
            .get(pk=found)
        )
        require_location(actor, row.location, request.session)
        own = row.requested_by_id == actor.pk
        if own and role != c.SUPER_ADMIN:
            raise ApiError(403, "permission_denied", "You cannot decide your own request.")
        if AdjustmentDecision.objects.filter(request=row).exists():
            raise ApiError(409, "conflict", "This request has already been decided.")
        adjustment: StockAdjustment | None = None
        if verdict == RequestDecision.APPROVED:
            adjustment = _post(request, actor, row, operation_id, own)
        decision = AdjustmentDecision.objects.create(
            request=row,
            decision=verdict,
            note=note,
            decided_by=actor,
            decided_role=role,
            is_self_approval=own,
            adjustment=adjustment,
            operation_id=operation_id,
        )
        record_event(
            f"adjustment_{verdict}",
            request=request,
            actor=actor,
            actor_role=role,
            location=row.location,
            target_type="adjustment_request",
            target_ref=row.reference,
            after={
                "decision": verdict,
                "note": note,
                "adjustment": adjustment.reference if adjustment else "",
            },
            is_self_approval=own,
            operation_id=operation_id,
        )
    notify_safe(
        "adjustment_decided",
        recipient=row.requested_by,
        payload={
            "request_id": row.pk,
            "reference": row.reference,
            "branch": row.location.name,
            "decision": verdict,
            "note": note,
        },
        dedupe_key=f"adjustment_decided:{row.pk}",
    )
    return decision


def _post(
    request: HttpRequest, actor: User, row: AdjustmentRequest, operation_id: uuid.UUID, own: bool
) -> StockAdjustment:
    stored = list(row.lines.select_related("item"))
    reverses: StockAdjustment | None = row.reverses
    lines: list[dict[str, Any]]
    if reverses is not None:
        lines = [
            {"item_id": ln.item_id, "delta": -ln.quantity_delta}
            for ln in reverses.lines.select_related("item")
        ]
        items = {ln.item_id: ln.item for ln in reverses.lines.select_related("item")}
    else:
        lines = [
            {"item_id": ln.item_id, "quantity": ln.quantity, "counted_quantity": ln.counted_quantity}
            for ln in stored
        ]
        items = {ln.item_id: ln.item for ln in stored}
        for i, ln in enumerate(stored):
            if ln.item.status == ItemStatus.DRAFT:
                raise ApiError(
                    400, "validation_error", "Choose an item that has been used.", f"lines[{i}].item_id"
                )
    # reserved stock and the count are judged now, at approval, against the balances locked below
    return services.post_adjustment(
        request,
        actor,
        row.location,
        row.reason_type,
        row.reason,
        lines,
        items,
        operation_id,
        audit_action="stock_adjusted",
        reverses=reverses,
        extra_audit={"request": row.reference, "self_approved": own},
    )

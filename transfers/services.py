"""Dispatch and branch receiving (B5.2, B5.3). Stock moves only through `post_stock_changes`.

Dispatch: origin reserved +q. Receipt of accepted a: origin reserved -a and on_hand -a, destination
on_hand +a. A whole rejection returns the reserved stock to the origin at once (B13.1, CR3:
origin reserved -q,
status Rejected, reason required, no open shortfall). A short quantity stays reserved at the origin as an open
discrepancy until a person resolves it (ERD s6, B14.4).
"""

import uuid
from typing import Any, cast

from django.db import connection, transaction
from django.db.models import F, QuerySet
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import User
from audit.services import record_event
from branches.models import Location, LocationKind
from config.errors import ApiError
from inventory.models import StockBalance
from notifications.services import notify_safe
from roles import constants as c
from roles.permissions import can_act_in, require_action, require_location, working_location_id
from roles.services import active_role
from stock_ledger.models import Bucket, MovementType, SourceType
from stock_ledger.services import StockChange, post_stock_changes
from transfers.models import Dispatch, DispatchLine, DispatchResolution, DispatchStatus, ResolutionAction
from warehouse.services import active_items, active_warehouse

# action -> (movement type, [(side, bucket, sign)]); side "origin" or "destination". DEC 2026-11-18.
_EFFECTS: dict[str, tuple[str, list[tuple[str, str, int]]]] = {
    ResolutionAction.RETURN_TO_SENDER: (MovementType.RESOLUTION_RETURN, [("origin", Bucket.RESERVED, -1)]),
    ResolutionAction.CONFIRM_LOSS: (
        MovementType.RESOLUTION_LOSS,
        [("origin", Bucket.RESERVED, -1), ("origin", Bucket.ON_HAND, -1)],
    ),
    ResolutionAction.RECORD_DAMAGE: (
        MovementType.RESOLUTION_DAMAGE,
        [
            ("origin", Bucket.RESERVED, -1),
            ("origin", Bucket.ON_HAND, -1),
            ("destination", Bucket.QUARANTINED, 1),
        ],
    ),
}


def dispatch_queryset() -> QuerySet[Dispatch]:
    return Dispatch.objects.select_related(
        "origin_location", "destination_location", "dispatched_by", "received_by"
    ).prefetch_related("lines__item", "lines__resolutions")


def _open_dispatch(
    request: HttpRequest,
    actor: User,
    origin: Location,
    destination: Location,
    lines: list[dict[str, Any]],
    items: dict[int, Any],
    operation_id: uuid.UUID,
    *,
    post: bool = True,
    audit_action: str = "dispatch_created",
) -> tuple[Dispatch, list[StockChange]]:
    """Create one dispatch and its lines and reserve the stock at the origin.

    With `post` False the reservation changes are returned instead of posted, so a multi-branch assignment can
    post every branch's reservation as ONE stock operation. Call inside `transaction.atomic()`.
    """
    role = active_role(actor) or ""
    dispatch = Dispatch.objects.create(
        reference=uuid.uuid4().hex[:20],  # replaced below, once the id exists
        origin_location=origin,
        destination_location=destination,
        dispatched_by=actor,
        operation_id=operation_id,
    )
    dispatch.reference = f"TRF-{dispatch.pk:06d}"
    dispatch.save(update_fields=["reference"])
    rows = DispatchLine.objects.bulk_create(
        [DispatchLine(dispatch=dispatch, item=items[ln["item_id"]], qty_sent=ln["quantity"]) for ln in lines]
    )
    changes = [
        StockChange(
            location=origin,
            item=row.item,
            bucket=Bucket.RESERVED,
            delta=row.qty_sent,
            movement_type=MovementType.DISPATCH,
            source_type=SourceType.DISPATCH,
            source_id=dispatch.pk,
            source_line_id=row.pk,
            source_ref=dispatch.reference,
        )
        for row in rows
    ]
    if post:
        post_stock_changes(
            changes,
            actor=actor,
            actor_role=role,
            actor_location=origin,
            operation_id=operation_id,
        )
    record_event(
        audit_action,
        request=request,
        actor=actor,
        actor_role=role,
        location=origin,
        target_type="dispatch",
        target_ref=dispatch.reference,
        after={"destination": destination.code, "lines": len(rows)},
        operation_id=operation_id,
    )
    # B12.10: the receiving branch's admins are told (never fatal). A warehouse destination can be received by
    # Super Admin only (OQ-59), so the Super Admins are told instead (FIX-3).
    if destination.kind in (LocationKind.BRANCH, LocationKind.WAREHOUSE):
        is_branch = destination.kind == LocationKind.BRANCH
        notify_safe(
            "dispatch_incoming",
            role=c.BRANCH_ADMIN if is_branch else c.SUPER_ADMIN,
            location=destination,
            payload={
                "dispatch_id": dispatch.pk,
                "reference": dispatch.reference,
                "origin": origin.name,
                "lines": len(rows),
            },
            dedupe_key=f"dispatch_incoming:{dispatch.pk}",
        )
    return dispatch, [] if post else changes


def create_dispatch(
    request: HttpRequest, actor: User, data: dict[str, Any], operation_id: uuid.UUID
) -> Dispatch:
    require_action(actor, "dispatches.create")
    origin = active_warehouse(data.get("warehouse_id"))
    require_location(actor, origin, request.session)
    destination = Location.objects.filter(
        pk=data["destination_id"], kind=LocationKind.BRANCH, is_active=True
    ).first()
    if destination is None:
        raise ApiError(400, "validation_error", "Choose an active branch.", "destination_id")
    lines: list[dict[str, Any]] = data["lines"]
    items = active_items(lines, "dispatched")
    with transaction.atomic():
        dispatch, _ = _open_dispatch(request, actor, origin, destination, lines, items, operation_id)
    return dispatch


MAX_ASSIGNMENT_BRANCHES = 50


def assign_to_branches(
    request: HttpRequest, actor: User, data: dict[str, Any], operation_id: uuid.UUID
) -> list[Dispatch]:
    """Assign warehouse stock to one or more branches in ONE atomic action (B13.10, CR7; matrix M9).

    One dispatch per branch, all reserved in one stock operation: stock stays with the warehouse until each
    receiving Branch Admin approves. The quantity for one item across all branches may not exceed what is
    available (409 insufficient_stock naming the line `branches[i].lines[j].quantity`); any refusal saves
    nothing. Two simultaneous assignments of the last units cannot both succeed (the balance rows are locked).
    """
    require_action(actor, "dispatches.create")
    origin = active_warehouse(data.get("warehouse_id"))
    require_location(actor, origin, request.session)
    branches: list[dict[str, Any]] = data["branches"]
    if len(branches) > MAX_ASSIGNMENT_BRANCHES:
        raise ApiError(
            400, "validation_error", f"Use at most {MAX_ASSIGNMENT_BRANCHES} branches.", "branches"
        )
    seen_destinations: set[int] = set()
    destinations: dict[int, Location] = {}
    for i, entry in enumerate(branches):
        field = f"branches[{i}].destination_id"
        if entry["destination_id"] in seen_destinations:
            raise ApiError(400, "validation_error", "Each branch can appear once.", field)
        seen_destinations.add(entry["destination_id"])
        found = Location.objects.filter(
            pk=entry["destination_id"], kind=LocationKind.BRANCH, is_active=True
        ).first()
        if found is None:
            raise ApiError(400, "validation_error", "Choose an active branch.", field)
        destinations[entry["destination_id"]] = found
    all_items: dict[int, Any] = {}
    for i, entry in enumerate(branches):
        try:
            all_items.update(active_items(entry["lines"], "assigned"))
        except ApiError as exc:  # name the branch entry: the line error was relative to that entry
            field = (exc.field or "").replace("lines[", f"branches[{i}].lines[", 1)
            raise ApiError(exc.status, exc.code, exc.message, field) from None
    with transaction.atomic():
        locked = {
            b.item_id: b
            for b in StockBalance.objects.select_for_update()
            .filter(location=origin, item_id__in=list(all_items))
            .order_by("item_id")
        }
        remaining = {pk: (b.on_hand - b.reserved) for pk, b in locked.items()}
        for i, entry in enumerate(branches):  # cumulative: the first line that crosses the limit is named
            for j, line in enumerate(entry["lines"]):
                left = remaining.get(line["item_id"], 0)
                if line["quantity"] > left:
                    name = all_items[line["item_id"]].name
                    raise ApiError(
                        409,
                        "insufficient_stock",
                        f"Not enough stock of {name} at {origin.name}: {max(left, 0)} left to assign.",
                        f"branches[{i}].lines[{j}].quantity",
                    )
                remaining[line["item_id"]] = left - line["quantity"]
        dispatches: list[Dispatch] = []
        changes: list[StockChange] = []
        for i, entry in enumerate(branches):
            row_key = uuid.uuid5(operation_id, f"assignment-{i}")  # Dispatch.operation_id is unique per row
            dispatch, reserved = _open_dispatch(
                request,
                actor,
                origin,
                destinations[entry["destination_id"]],
                entry["lines"],
                all_items,
                row_key,
                post=False,
            )
            dispatches.append(dispatch)
            changes += reserved
        post_stock_changes(
            changes,
            actor=actor,
            actor_role=active_role(actor) or "",
            actor_location=origin,
            operation_id=operation_id,
        )
    return dispatches


def create_transfer(
    request: HttpRequest, actor: User, data: dict[str, Any], operation_id: uuid.UUID
) -> Dispatch:
    """Move stock between two branches, or between two warehouses (B13.12, CR2, CR3; matrix M10).

    Same reserve, receive, reject flow as an assignment (the sender's stock stays reserved until the receiver
    decides; a rejection returns it). Branch to branch: Super Admin, or the Branch Admin of the SENDING branch
    for its own stock only. Warehouse to warehouse: Super Admin only. Warehouse Admin and Front Staff never
    (no `transfers.branch_to_branch`); a warehouse to a branch is an assignment, not a transfer.
    """
    require_action(actor, "transfers.branch_to_branch")
    origin = Location.objects.filter(pk=data["origin_id"], is_active=True).first()
    destination = Location.objects.filter(pk=data["destination_id"], is_active=True).first()
    if origin is None:
        raise ApiError(400, "validation_error", "Choose an active place to send from.", "origin_id")
    if destination is None:
        raise ApiError(400, "validation_error", "Choose an active place to send to.", "destination_id")
    if origin.pk == destination.pk:
        raise ApiError(400, "validation_error", "Choose a different place to send to.", "destination_id")
    if origin.kind != destination.kind:
        message = (
            "A transfer is branch to branch or warehouse to warehouse; assign from a warehouse to a branch."
        )
        raise ApiError(400, "validation_error", message, "destination_id")
    require_location(actor, origin, request.session)  # a Branch Admin sends only the own branch's stock
    if origin.kind == LocationKind.WAREHOUSE and active_role(actor) != c.SUPER_ADMIN:
        raise ApiError(403, "permission_denied", "Only a Super Admin moves stock between warehouses.")
    lines: list[dict[str, Any]] = data["lines"]
    items = active_items(lines, "transferred")
    with transaction.atomic():
        dispatch, _ = _open_dispatch(
            request, actor, origin, destination, lines, items, operation_id, audit_action="transfer_created"
        )
    return dispatch


def _decide(
    dispatch: Dispatch, data: dict[str, Any]
) -> tuple[str, dict[int, tuple[int, int, int, str]], str]:
    """Validate the decision; returns (status, {line_id: (received, accepted, rejected, note)}, note)."""
    decision = data["decision"]
    lines = {ln.pk: ln for ln in dispatch.lines.all()}
    if decision == "reject":
        reason = data.get("reason", "").strip()
        if not reason:
            raise ApiError(400, "validation_error", "Say why the dispatch is rejected.", "reason")
        # Nothing is credited; the whole quantity returns to the sender automatically (B13.1, CR3).
        return (
            DispatchStatus.REJECTED,
            {i: (ln.qty_sent, 0, ln.qty_sent, "") for i, ln in lines.items()},
            reason,
        )
    note = data.get("note", "").strip()
    if decision == "approve_partial" and not note:
        raise ApiError(400, "validation_error", "Add a note for a partial receipt.", "note")
    sent = data.get("lines") or []
    if sorted(s["line_id"] for s in sent) != sorted(lines):
        raise ApiError(400, "validation_error", "Give every dispatch line exactly once.", "lines")
    decided: dict[int, tuple[int, int, int, str]] = {}
    for i, entry in enumerate(sent):
        line = lines[entry["line_id"]]
        received, accepted = entry["qty_received"], entry["qty_accepted"]
        if received > line.qty_sent:
            raise ApiError(400, "validation_error", "More arrived than was sent.", f"lines[{i}].qty_received")
        if accepted > received:
            raise ApiError(
                400, "validation_error", "Accepted cannot exceed received.", f"lines[{i}].qty_accepted"
            )
        if decision == "approve_all" and (received != line.qty_sent or accepted != line.qty_sent):
            raise ApiError(
                400, "validation_error", "Approve all needs every line in full.", f"lines[{i}].qty_accepted"
            )
        decided[line.pk] = (received, accepted, received - accepted, entry.get("line_note", ""))
    status = DispatchStatus.COMPLETED if decision == "approve_all" else DispatchStatus.PARTIALLY_RECEIVED
    return status, decided, note


def receive_dispatch(
    request: HttpRequest, actor: User, dispatch_id: int, data: dict[str, Any], operation_id: uuid.UUID
) -> Dispatch:
    require_action(actor, "dispatches.receive")
    role = active_role(actor) or ""
    with transaction.atomic():
        dispatch = (
            Dispatch.objects.select_for_update(of=("self",))
            .select_related("origin_location", "destination_location")
            .prefetch_related("lines__item")
            .filter(pk=dispatch_id)
            .first()
        )
        if dispatch is None:
            raise ApiError(404, "not_found", "Not found.")
        destination = dispatch.destination_location
        if not can_act_in(actor, destination, request.session):  # destination only; else 404 (OQ-30)
            raise ApiError(404, "not_found", "Not found.")
        if dispatch.status != DispatchStatus.IN_TRANSIT:
            raise ApiError(409, "conflict", "This dispatch already has a receiving decision.")
        status, decided, note = _decide(dispatch, data)
        changes: list[StockChange] = []
        returned = 0
        for line in dispatch.lines.all():
            received, accepted, rejected, line_note = decided[line.pk]
            line.qty_received, line.qty_accepted, line.qty_rejected = received, accepted, rejected
            line.line_note = line_note
            line.save(update_fields=["qty_received", "qty_accepted", "qty_rejected", "line_note"])
            if status == DispatchStatus.REJECTED:
                # B13.1 (CR3): a rejection gives the reserved stock straight back to the sender, same
                # transaction.
                returned += line.qty_sent
                changes.append(
                    StockChange(
                        location=dispatch.origin_location,
                        item=line.item,
                        bucket=Bucket.RESERVED,
                        delta=-line.qty_sent,
                        movement_type=MovementType.DISPATCH_RETURN,
                        source_type=SourceType.DISPATCH,
                        source_id=dispatch.pk,
                        source_line_id=line.pk,
                        source_ref=dispatch.reference,
                    )
                )
            if accepted:
                for location, bucket, delta in (
                    (dispatch.origin_location, Bucket.RESERVED, -accepted),
                    (dispatch.origin_location, Bucket.ON_HAND, -accepted),
                    (destination, Bucket.ON_HAND, accepted),
                ):
                    changes.append(
                        StockChange(
                            location=location,
                            item=line.item,
                            bucket=bucket,
                            delta=delta,
                            movement_type=MovementType.DISPATCH_RECEIPT,
                            source_type=SourceType.DISPATCH,
                            source_id=dispatch.pk,
                            source_line_id=line.pk,
                            source_ref=dispatch.reference,
                        )
                    )
        dispatch.status = status
        dispatch.received_at = timezone.now()
        dispatch.received_by = actor
        dispatch.receive_note = note
        if returned:
            dispatch.returned_at = dispatch.received_at
        dispatch.save(update_fields=["status", "received_at", "received_by", "receive_note", "returned_at"])
        if changes:
            post_stock_changes(
                changes,
                actor=actor,
                actor_role=role,
                actor_location=destination,
                operation_id=operation_id,
                note=note,
            )
        record_event(
            "dispatch_rejected" if status == DispatchStatus.REJECTED else "dispatch_received",
            request=request,
            actor=actor,
            actor_role=role,
            location=destination,
            target_type="dispatch",
            target_ref=dispatch.reference,
            before={"status": DispatchStatus.IN_TRANSIT},
            after={
                "status": status,
                "accepted": sum(d[1] for d in decided.values()),
                "shortfall": 0
                if returned
                else sum(ln.qty_sent - decided[ln.pk][1] for ln in dispatch.lines.all()),
                **({"returned_to_sender": returned, "reason": note} if returned else {}),
            },
            operation_id=operation_id,
        )
        _notify_sender(dispatch, status, note, decided)
    return dispatch


def _notify_sender(
    dispatch: Dispatch, status: str, note: str, decided: dict[int, tuple[int, int, int, str]]
) -> None:
    """Tell the sending warehouse's admins about a rejection or a shortfall (B12.10). Never fatal."""
    shortfall = sum(ln.qty_sent - decided[ln.pk][1] for ln in dispatch.lines.all())
    returned = (
        shortfall if status == DispatchStatus.REJECTED else 0
    )  # B13.1: a rejection is returned, not open
    if status == DispatchStatus.REJECTED:
        kind = "dispatch_rejected"
    elif shortfall:
        kind = "dispatch_shortfall"
    else:
        return
    notify_safe(
        kind,
        role=c.WAREHOUSE_ADMIN,
        location=dispatch.origin_location,
        payload={
            "dispatch_id": dispatch.pk,
            "reference": dispatch.reference,
            "destination": dispatch.destination_location.name,
            "shortfall": shortfall - returned,
            "returned": returned,
            "reason": note,
        },
        dedupe_key=f"{kind}:{dispatch.pk}",
    )


# A deactivated location keeps its shortfalls resolvable: stranded reserved stock must be cleanable (FIX-49).
def shortfall_lines(actor: User, session: Any) -> QuerySet[DispatchLine]:
    """Received lines with a shortfall that the actor may see (rows 33, 34)."""
    qs = DispatchLine.objects.select_related(
        "item", "dispatch__origin_location", "dispatch__destination_location", "dispatch__received_by"
    ).prefetch_related("resolutions__resolved_by")
    qs = qs.filter(qty_accepted__isnull=False, qty_sent__gt=F("qty_accepted"))
    qs = qs.filter(dispatch__returned_at__isnull=True)  # a rejection already returned its stock (B13.1)
    role = active_role(actor)
    if role == c.SUPER_ADMIN:
        return qs
    own = working_location_id(actor, session)
    if own is None or role not in (c.WAREHOUSE_ADMIN, c.BRANCH_ADMIN):
        return qs.none()
    side = (
        "dispatch__origin_location_id" if role == c.WAREHOUSE_ADMIN else "dispatch__destination_location_id"
    )
    return qs.filter(**{side: own})


def resolve_shortfall(
    request: HttpRequest, actor: User, line_id: int, data: dict[str, Any], operation_id: uuid.UUID
) -> DispatchLine:
    """Resolve part or all of one line's open shortfall through the stock service (B7.3, rows 34, 35)."""
    require_action(actor, "shortfalls.resolve")
    note = data["note"].strip()
    if not note:
        raise ApiError(400, "validation_error", "Say why, in a note.", "note")
    action, quantity = data["resolution"], data["quantity"]
    role = active_role(actor) or ""
    with transaction.atomic():
        # Out of scope is 404, like a missing id. The row lock serialises two resolvers of one line.
        visible = shortfall_lines(actor, request.session).filter(pk=line_id).values_list("pk", flat=True)
        line = (
            DispatchLine.objects.select_for_update(of=("self",))
            .select_related("item", "dispatch__origin_location", "dispatch__destination_location")
            .filter(pk__in=list(visible))
            .first()
        )
        if line is None:
            raise ApiError(404, "not_found", "Not found.")
        accepted = cast(int, line.qty_accepted)  # shortfall_lines only returns received lines
        resolved = sum(line.resolutions.values_list("quantity", flat=True))
        remaining = line.qty_sent - accepted - resolved
        if remaining <= 0:
            raise ApiError(409, "conflict", "This shortfall is already fully resolved.")
        if quantity > remaining:
            raise ApiError(400, "validation_error", f"Only {remaining} left to resolve.", "quantity")
        dispatch = line.dispatch
        origin, destination = dispatch.origin_location, dispatch.destination_location
        with connection.cursor() as cursor:  # append-only row: take the id first, so the reference is final
            cursor.execute("SELECT nextval(pg_get_serial_sequence('transfers_dispatchresolution', 'id'))")
            new_id = int(cursor.fetchone()[0])
        resolution = DispatchResolution.objects.create(
            id=new_id,
            reference=f"RES-{new_id:06d}",
            dispatch_line=line,
            action=action,
            quantity=quantity,
            note=note,
            resolved_by=actor,
            resolved_role=role,
            is_self_approval=dispatch.received_by_id == actor.pk,  # OQ-9c: flagged, allowed
            operation_id=operation_id,
        )
        movement_type, effects = _EFFECTS[action]
        post_stock_changes(
            [
                StockChange(
                    location=origin if side == "origin" else destination,
                    item=line.item,
                    bucket=bucket,
                    delta=sign * quantity,
                    movement_type=movement_type,
                    source_type=SourceType.DISPATCH_RESOLUTION,
                    source_id=resolution.pk,
                    source_line_id=line.pk,
                    source_ref=dispatch.reference,
                )
                for side, bucket, sign in effects
            ],
            actor=actor,
            actor_role=role,
            actor_location=origin if role == c.WAREHOUSE_ADMIN else destination,
            operation_id=operation_id,
            note=note,
            audit_action="shortfall_stock_posted",
        )
        record_event(
            "shortfall_resolved",
            request=request,
            actor=actor,
            actor_role=role,
            location=origin if role == c.WAREHOUSE_ADMIN else destination,
            target_type="dispatch",
            target_ref=dispatch.reference,
            before={"remaining": remaining},
            after={
                "action": action,
                "quantity": quantity,
                "remaining": remaining - quantity,
                "line_id": line.pk,
            },
            is_self_approval=resolution.is_self_approval,
            operation_id=operation_id,
        )
    return line

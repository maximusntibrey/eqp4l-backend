"""Branch price change requests (B15.7, CR6b): rules and state machine.

pending -> approved | rejected | withdrawn. Only a Branch Admin submits, only for the own branch and only one
pending request per item and branch. Super Admin and Warehouse Admin decide: approval creates or updates that
branch's override from the moment of approval (through `set_branch_overrides`, so the override rules,
audit and
notice all apply); a rejection needs a reason. Every step is audited and tells the other side.
"""

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import User
from audit.services import record_event
from branches.models import Location, LocationKind
from config.errors import ApiError
from inventory.models import Item, ItemStatus, PriceChangeRequest, PriceRequestStatus
from inventory.pricing import REASON_MAX, money, set_branch_overrides, standing_range, validate_range
from notifications.services import notify_safe
from roles import constants as c
from roles.permissions import require_action
from roles.services import active_role


def _own_branch(actor: User) -> Location:
    place = actor.permanent_location
    if place is None or place.kind != LocationKind.BRANCH:
        raise ApiError(403, "wrong_branch", "You can only ask for a price at your own branch.")
    return place


def _shape(row: PriceChangeRequest) -> dict[str, str | None]:
    return {
        "proposed_max": money(row.proposed_max),
        "proposed_min": money(row.proposed_min) if row.proposed_min is not None else None,
    }


def _audit(
    request: HttpRequest | None, actor: User, action: str, row: PriceChangeRequest, **values: object
) -> None:
    record_event(
        action,
        request=request,
        actor=actor,
        actor_role=active_role(actor) or "",
        location=row.location,
        target_type="price_request",
        target_ref=f"{row.item.sku}#{row.pk}",
        **values,  # type: ignore[arg-type]
    )


def _clean_reason(text: str, field: str, message: str) -> str:
    text = text.strip()
    if not text:
        raise ApiError(400, "validation_error", message, field)
    if len(text) > REASON_MAX:
        raise ApiError(400, "validation_error", f"Use at most {REASON_MAX} characters.", field)
    return text


def submit(
    request: HttpRequest | None,
    actor: User,
    item_id: int,
    proposed_max: Decimal,
    proposed_min: Decimal | None,
    reason: str,
) -> PriceChangeRequest:
    require_action(actor, "price_requests.submit")
    branch = _own_branch(actor)
    reason = _clean_reason(reason, "reason", "Say why the price should change.")
    if proposed_max <= 0:
        raise ApiError(400, "validation_error", "The maximum price must be above 0.", "proposed_max")
    with transaction.atomic():
        item = Item.objects.select_for_update().filter(pk=item_id).first()
        if item is None:
            raise ApiError(404, "not_found", "No such item.")
        if item.status == ItemStatus.DISCONTINUED:
            raise ApiError(400, "validation_error", "A discontinued item cannot be priced.", "item_id")
        current = standing_range(item.pk, branch.pk)
        if current is None:
            raise ApiError(
                400, "validation_error", "This item has no price yet; ask the head office.", "item_id"
            )
        floor = proposed_min if proposed_min is not None else current.min_price
        if floor is None:
            raise ApiError(400, "validation_error", "Send the minimum price too.", "proposed_min")
        try:
            validate_range(floor, proposed_max)
        except ApiError as exc:
            field = "proposed_min" if exc.field == "min_price" else "proposed_max"
            raise ApiError(exc.status, exc.code, exc.message, field) from None
        try:
            with transaction.atomic():
                row = PriceChangeRequest.objects.create(
                    item=item,
                    location=branch,
                    proposed_max=proposed_max,
                    proposed_min=proposed_min,
                    reason=reason,
                    requested_by=actor,
                )
        except IntegrityError:
            raise ApiError(
                409, "conflict", "This item already has a pending price request at your branch."
            ) from None
        _audit(request, actor, "price_request_submitted", row, after={**_shape(row), "reason": reason})
        _tell_deciders(row)
    return row


def _tell_deciders(row: PriceChangeRequest) -> None:
    payload = {
        "request_id": row.pk,
        "item_id": row.item_id,
        "sku": row.item.sku,
        "branch_id": row.location_id,
    }
    key = f"price-request-{row.pk}"
    notify_safe("price_request_submitted", role=c.SUPER_ADMIN, payload=payload, dedupe_key=key)
    for warehouse in Location.objects.filter(kind=LocationKind.WAREHOUSE, is_active=True):
        notify_safe(
            "price_request_submitted",
            role=c.WAREHOUSE_ADMIN,
            location=warehouse,
            payload=payload,
            dedupe_key=key,
        )


def _locked_pending(request_id: int) -> PriceChangeRequest:
    row = (
        PriceChangeRequest.objects.select_for_update(of=("self",))
        .select_related("item", "location", "requested_by")
        .filter(pk=request_id)
        .first()
    )
    if row is None:
        raise ApiError(404, "not_found", "No such price request.")
    if row.status != PriceRequestStatus.PENDING:
        raise ApiError(409, "conflict", f"This request is already {row.status}.")
    return row


def withdraw(request: HttpRequest | None, actor: User, request_id: int) -> PriceChangeRequest:
    require_action(actor, "price_requests.submit")
    branch = _own_branch(actor)
    with transaction.atomic():
        found = PriceChangeRequest.objects.filter(pk=request_id, location=branch).first()
        if found is None:  # another branch's request looks missing
            raise ApiError(404, "not_found", "No such price request.")
        row = _locked_pending(request_id)
        row.status, row.decided_by, row.decided_at = PriceRequestStatus.WITHDRAWN, actor, timezone.now()
        row.save(update_fields=["status", "decided_by", "decided_at"])
        _audit(request, actor, "price_request_withdrawn", row, before=_shape(row))
    return row


def approve(request: HttpRequest | None, actor: User, request_id: int) -> PriceChangeRequest:
    require_action(actor, "price_requests.decide")
    with transaction.atomic():
        row = _locked_pending(request_id)
        current = standing_range(row.item_id, row.location_id)
        low = row.proposed_min if row.proposed_min is not None else (current.min_price if current else None)
        if low is None or low > row.proposed_max:
            raise ApiError(
                409,
                "conflict",
                "The branch's minimum is now above the requested maximum. "
                "Reject it and ask for a new request.",
            )
        set_branch_overrides(
            request,
            actor,
            row.item_id,
            [row.location_id],
            low,
            row.proposed_max,
            f"Approved price request #{row.pk}",
        )
        row.status, row.decided_by, row.decided_at = PriceRequestStatus.APPROVED, actor, timezone.now()
        row.save(update_fields=["status", "decided_by", "decided_at"])
        _audit(
            request,
            actor,
            "price_request_approved",
            row,
            before=_shape(row),
            after={"min_price": money(low), "max_price": money(row.proposed_max)},
        )
        notify_safe(
            "price_request_approved",
            recipient=row.requested_by,
            payload={"request_id": row.pk, "sku": row.item.sku, "max_price": money(row.proposed_max)},
            dedupe_key=f"price-request-decided-{row.pk}",
        )
    return row


def reject(request: HttpRequest | None, actor: User, request_id: int, reason: str) -> PriceChangeRequest:
    require_action(actor, "price_requests.decide")
    reason = _clean_reason(reason, "reason", "Say why the request is rejected.")
    with transaction.atomic():
        row = _locked_pending(request_id)
        row.status, row.decided_by, row.decided_at = PriceRequestStatus.REJECTED, actor, timezone.now()
        row.decision_reason = reason
        row.save(update_fields=["status", "decided_by", "decided_at", "decision_reason"])
        _audit(request, actor, "price_request_rejected", row, before=_shape(row), after={"reason": reason})
        notify_safe(
            "price_request_rejected",
            recipient=row.requested_by,
            payload={"request_id": row.pk, "sku": row.item.sku, "reason": reason},
            dedupe_key=f"price-request-decided-{row.pk}",
        )
    return row

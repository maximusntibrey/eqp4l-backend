"""Quotes (BSV1.4, CR16; plan sections 3.5, 5.1, 5.2): revisions, issue, the approval record and expiry.

One quote revision is a document. A draft may be edited; once issued it is frozen (409 `quote_frozen`), its
totals are a snapshot, and only a new revision can change the price. Every action runs in one transaction
under the job's row lock, so two clerks cannot approve the same revision or start two drafts. Audit rows name
the quote and the actor, never the customer or the person who approved on the customer's behalf.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import User
from audit.services import record_event
from config.errors import ApiError
from inventory.models import Item
from inventory.pricing import accra_today
from roles.permissions import require_action
from roles.services import active_role
from services import money
from services.flag import get_settings
from services.jobs import lock_job
from services.models import (
    ApprovalMethod,
    JobStatus,
    QuoteState,
    ServiceJob,
    ServiceQuote,
    ServiceQuoteLine,
    ServiceTimelineEntry,
    TimelineKind,
)

OPEN_JOB = (JobStatus.DIAGNOSING, JobStatus.QUOTED)  # where a revision may be written or issued
LINE_FIELDS = ("line_type", "description", "quantity", "unit_price", "item_id", "taxable", "is_discount")
CAP = Decimal("10000000000")  # the columns hold 10 integer digits


def bad(message: str, field: str) -> ApiError:
    return ApiError(400, "validation_error", message, field)


def find_quote(job: ServiceJob, revision: int, *, lock: bool = False) -> ServiceQuote:
    qs = ServiceQuote.objects.select_related("job", "created_by", "approval_recorded_by")
    quote = qs.filter(job=job, revision=revision).first()
    if quote is None:
        raise ApiError(404, "not_found", "No such quote revision.")
    return quote


def line_total(line: dict[str, Any]) -> Decimal:
    return money.cents(Decimal(line["quantity"]) * Decimal(line["unit_price"]))


def totals(lines: list[dict[str, Any]]) -> tuple[Decimal, Decimal, Decimal]:
    """(subtotal, tax, total). Tax applies to the taxable lines only, and only while tax is switched on."""
    cfg = get_settings()
    subtotal = sum((line_total(ln) for ln in lines), money.ZERO)
    base = sum((line_total(ln) for ln in lines if ln.get("taxable", True)), money.ZERO)
    tax = money.ZERO
    if cfg.tax_enabled and base > 0:
        tax = money.cents(base * cfg.tax_rate / Decimal(100))
    total = subtotal + tax
    if abs(subtotal) >= CAP or abs(total) >= CAP:
        raise bad("The quote total is too large.", "lines")
    if total < 0:
        raise bad("The discounts are larger than the lines.", "lines")
    return subtotal, tax, total


def _existing_lines(quote: ServiceQuote) -> list[dict[str, Any]]:
    return [
        {
            "line_type": ln.line_type,
            "description": ln.description,
            "quantity": ln.quantity,
            "unit_price": ln.unit_price,
            "item_id": ln.item_id,
            "taxable": ln.taxable,
            "is_discount": ln.is_discount,
            "discount_reason": ln.discount_reason,
        }
        for ln in quote.lines.order_by("id")
    ]


def _check_items(lines: list[dict[str, Any]]) -> None:
    wanted = {ln["item_id"] for ln in lines if ln.get("item_id")}
    if wanted and Item.objects.filter(pk__in=wanted).count() != len(wanted):
        raise bad("A line names an item that does not exist.", "lines")


def _write_lines(quote: ServiceQuote, lines: list[dict[str, Any]]) -> None:
    quote.lines.all().delete()
    ServiceQuoteLine.objects.bulk_create(
        [
            ServiceQuoteLine(
                quote=quote,
                line_type=ln["line_type"],
                description=ln["description"],
                quantity=ln["quantity"],
                unit_price=ln["unit_price"],
                line_total=line_total(ln),
                item_id=ln.get("item_id"),
                taxable=ln.get("taxable", True),
                is_discount=ln.get("is_discount", False),
                discount_reason=ln.get("discount_reason", ""),
            )
            for ln in lines
        ]
    )
    quote.subtotal, quote.tax, quote.total = totals(lines)


def _record(
    request: HttpRequest | None,
    actor: User,
    job: ServiceJob,
    quote: ServiceQuote,
    event: str,
    *,
    audit: str,
    reason: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    role = active_role(actor) or ""
    ServiceTimelineEntry.objects.create(
        job=job,
        kind=TimelineKind.QUOTE,
        reason=reason[:300],
        data={"quote": quote.number, "event": event, **(extra or {})},
        actor=actor,
        actor_role=role,
    )
    record_event(
        audit,
        request=request,
        actor=actor,
        actor_role=role,
        location=job.location,
        target_type="service_quote",
        target_ref=quote.number,
        after={"job": job.reference, "revision": quote.revision, "total": str(quote.total), **(extra or {})},
    )


def create_quote(
    request: HttpRequest | None, actor: User, session: Any, job_id: int, data: dict[str, Any]
) -> ServiceQuote:
    """A new draft revision. The first one is revision 1; later ones need a reason and copy the lines of the
    latest revision unless `lines` are sent."""
    require_action(actor, "services.manage")
    with transaction.atomic():
        job = lock_job(actor, session, job_id)
        if job.status not in OPEN_JOB:
            raise ApiError(
                409,
                "quote_not_allowed",
                "A quote can be written only while the job is being diagnosed or quoted.",
            )
        latest = job.quotes.order_by("-revision").first()
        if latest is not None and latest.state == QuoteState.DRAFT:
            raise ApiError(409, "draft_exists", "Finish or issue the draft revision first.")
        reason = str(data.get("reason", "")).strip()
        if latest is not None and not reason:
            raise bad("Say why a new revision is needed.", "reason")
        if "lines" in data:
            lines = list(data["lines"])
        else:
            lines = _existing_lines(latest) if latest is not None else []
        _check_items(lines)
        quote = ServiceQuote.objects.create(
            job=job,
            revision=1 if latest is None else latest.revision + 1,
            reason=reason,
            no_charge=bool(data.get("no_charge", False)),
            valid_until=data.get("valid_until"),
            created_by=actor,
        )
        _write_lines(quote, lines)
        quote.save()
        record_event(
            "service_quote_drafted",
            request=request,
            actor=actor,
            actor_role=active_role(actor) or "",
            location=job.location,
            target_type="service_quote",
            target_ref=quote.number,
            after={"job": job.reference, "revision": quote.revision, "total": str(quote.total)},
        )
    return quote


def update_quote(
    request: HttpRequest | None, actor: User, session: Any, job_id: int, revision: int, data: dict[str, Any]
) -> ServiceQuote:
    require_action(actor, "services.manage")
    with transaction.atomic():
        job = lock_job(actor, session, job_id)
        quote = find_quote(job, revision)
        if quote.state != QuoteState.DRAFT:
            raise ApiError(409, "quote_frozen", "An issued revision cannot be changed. Write a new revision.")
        if "reason" in data:
            quote.reason = str(data["reason"]).strip()
        if "no_charge" in data:
            quote.no_charge = bool(data["no_charge"])
        if "valid_until" in data:
            quote.valid_until = data["valid_until"]
        if "lines" in data:
            lines = list(data["lines"])
            _check_items(lines)
            _write_lines(quote, lines)
        quote.save()
        record_event(
            "service_quote_edited",
            request=request,
            actor=actor,
            actor_role=active_role(actor) or "",
            location=job.location,
            target_type="service_quote",
            target_ref=quote.number,
            after={"job": job.reference, "revision": quote.revision, "fields": sorted(data)},
        )
    return quote


def issue_quote(
    request: HttpRequest | None, actor: User, session: Any, job_id: int, revision: int
) -> ServiceQuote:
    require_action(actor, "services.manage")
    with transaction.atomic():
        job = lock_job(actor, session, job_id)
        quote = find_quote(job, revision)
        if quote.state != QuoteState.DRAFT:
            raise ApiError(409, "quote_frozen", "This revision was already issued.")
        if job.status not in OPEN_JOB:
            raise ApiError(
                409, "quote_not_allowed", "A quote can be issued only while the job is open for it."
            )
        lines = _existing_lines(quote)
        if not lines:
            raise bad("Add at least one line before issuing.", "lines")
        subtotal, tax, total = totals(lines)
        if quote.no_charge:
            if any(line_total(ln) != 0 for ln in lines):
                raise bad("A no-charge quote has every line at 0.00.", "no_charge")
            if not quote.reason.strip():
                raise bad("Say why there is no charge (warranty or goodwill).", "reason")
        elif total == 0:
            raise bad("A quote with a zero total must be marked no charge, with a reason.", "no_charge")
        today = accra_today()
        if quote.valid_until is None:
            quote.valid_until = today + timedelta(days=get_settings().quote_validity_days)
        elif quote.valid_until < today:
            raise bad("The validity date has passed.", "valid_until")
        quote.subtotal, quote.tax, quote.total = subtotal, tax, total
        quote.state = QuoteState.ISSUED
        quote.issued_at = timezone.now()
        quote.save()
        for older in job.quotes.filter(state__in=[QuoteState.ISSUED, QuoteState.APPROVED]).exclude(
            pk=quote.pk
        ):
            older.state = QuoteState.SUPERSEDED
            older.save(update_fields=["state"])
            _record(request, actor, job, older, "superseded", audit="service_quote_superseded")
        _record(request, actor, job, quote, "issued", audit="service_quote_issued")
    return quote


def _current_issued(job: ServiceJob, quote: ServiceQuote) -> None:
    if quote.state == QuoteState.SUPERSEDED:
        raise ApiError(409, "quote_not_current", "A newer revision replaced this one.")
    if quote.state != QuoteState.ISSUED:
        raise ApiError(409, "quote_not_issued", f"This revision is {quote.state}, not waiting for an answer.")
    current = money.current_quote(job)
    if current is None or current.pk != quote.pk:
        raise ApiError(409, "quote_not_current", "A newer revision replaced this one.")


def approve_quote(
    request: HttpRequest | None,
    actor: User,
    session: Any,
    job_id: int,
    revision: int,
    data: dict[str, Any],
) -> ServiceQuote:
    """Record the customer's approval, given to staff in person, by phone, message or in writing.

    The staff user is the one recorded (the audit trail keeps them); the customer's name is kept on the
    quote only. A walk-in verbal approval is allowed only at or under the Super Admin's threshold (0 = off),
    with a reason (plan decision 8)."""
    require_action(actor, "services.manage")
    method = data["method"]
    note = str(data.get("note", "")).strip()
    if method == ApprovalMethod.WALK_IN_VERBAL and not note:
        raise bad("Give the reason for a verbal approval.", "note")
    with transaction.atomic():
        job = lock_job(actor, session, job_id)
        quote = find_quote(job, revision)
        if job.status != JobStatus.QUOTED:
            raise ApiError(409, "quote_not_allowed", "Approval is recorded while the job is quoted.")
        _current_issued(job, quote)
        if quote.valid_until is not None and quote.valid_until < accra_today():
            raise ApiError(409, "quote_expired", "This quote has expired. Issue a new revision.")
        if method == ApprovalMethod.WALK_IN_VERBAL:
            limit = get_settings().verbal_approval_threshold
            if limit <= 0 or quote.total > limit:
                raise ApiError(
                    409,
                    "verbal_not_allowed",
                    "Verbal approval is not allowed for this total. Record it another way.",
                    "method",
                )
        quote.state = QuoteState.APPROVED
        quote.approved_by_name = str(data["approved_by_name"]).strip()
        quote.approval_method = method
        quote.approval_recorded_by = actor
        quote.approved_at = timezone.now()
        quote.approval_note = note
        quote.save()
        _record(
            request, actor, job, quote, "approved", audit="service_quote_approved", extra={"method": method}
        )
    return quote


def decline_quote(
    request: HttpRequest | None, actor: User, session: Any, job_id: int, revision: int, reason: str
) -> ServiceQuote:
    require_action(actor, "services.manage")
    reason = reason.strip()
    if not reason:
        raise bad("Say why the customer declined.", "reason")
    with transaction.atomic():
        job = lock_job(actor, session, job_id)
        quote = find_quote(job, revision)
        _current_issued(job, quote)
        quote.state = QuoteState.DECLINED
        quote.save(update_fields=["state"])
        _record(request, actor, job, quote, "declined", audit="service_quote_declined", reason=reason)
    return quote


def is_expired(quote: ServiceQuote, today: date | None = None) -> bool:
    return (
        quote.state == QuoteState.ISSUED
        and quote.valid_until is not None
        and quote.valid_until < (today or accra_today())
    )

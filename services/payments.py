"""Customer payments on a service job (BSV1.5, CR16; plan sections 3.9, 5.4 and 5.9).

The ledger (`ServicePayment`) is append-only: a mistake is a reversing entry with a reason, never an edit.
Every action takes the job row lock first, so two clerks cannot overpay, and an idempotency key makes a retry
return the first entry instead of charging twice. Every entry gets a gap-free receipt number (SR-0001) and a
frozen snapshot the PDF is drawn from; a failed PDF never rolls a payment back.

Rules (built where the plan is silent: see OQ-BSV1-7):
- deposit: needs a current quote (issued, approved or declined revision); total paid may not pass its total.
- part_payment and final_payment: need an approved quote; total paid may not pass the charge.
  A final_payment must settle the balance exactly.
- refund: a reason, never more than is paid, never for Front Staff. A Branch Admin may refund only while no
  work has started (status before in_progress, no parts, no handoff); then Warehouse Admin or Super Admin.
- reversal: a reason, of an entry not yet reversed and not itself a reversal; same role rule as a refund;
  it may not leave the net paid below zero or above the cap.
- no new money in on a collected, cancelled or abandoned job (409 `job_closed`).
"""

import uuid
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import User
from audit.services import record_event
from config.errors import ApiError
from roles import constants as c
from roles.permissions import require_action
from roles.services import active_role
from sales.models import PaymentMethod
from services import money
from services.jobs import lock_job
from services.models import (
    JobStatus,
    PaymentKind,
    QuoteState,
    Series,
    ServiceJob,
    ServicePayment,
    ServiceTimelineEntry,
    TimelineKind,
)
from services.numbering import next_number

SHOP = "Payless4Laptops"
CLOSED_FOR_NEW_MONEY = (JobStatus.COLLECTED, JobStatus.CANCELLED, JobStatus.ABANDONED)
# A Branch Admin may refund only before any work has started (plan 5.4).
BEFORE_WORK = (
    JobStatus.RECEIVED,
    JobStatus.DIAGNOSING,
    JobStatus.QUOTED,
    JobStatus.APPROVED,
    JobStatus.DECLINED,
    JobStatus.CANCELLED,
)
MONEY_OUT_ROLES = frozenset({c.SUPER_ADMIN, c.WAREHOUSE_ADMIN, c.BRANCH_ADMIN})
UNLIMITED_ROLES = frozenset({c.SUPER_ADMIN, c.WAREHOUSE_ADMIN})
CHARGE_KINDS = (PaymentKind.DEPOSIT, PaymentKind.PART_PAYMENT, PaymentKind.FINAL_PAYMENT)


def bad(message: str, field: str | None = None) -> ApiError:
    return ApiError(400, "validation_error", message, field)


def is_reversal(payment: ServicePayment) -> bool:
    return payment.reversed_of_id is not None


def signed(payment: ServicePayment) -> Decimal:
    refund, reversal = payment.kind == PaymentKind.REFUND, is_reversal(payment)
    sign = 1 if (not refund and not reversal) or (refund and reversal) else -1
    return payment.amount * sign


def work_started(job: ServiceJob) -> bool:
    return job.status not in BEFORE_WORK or job.parts.exists() or job.handoffs.exists()


def cap(job: ServiceJob) -> Decimal | None:
    """The most the customer can have paid in total: the approved charge, else the current quote's total.
    None when there is no quote to measure against."""
    quote = money.current_quote(job)
    if quote is None or quote.state == QuoteState.DRAFT:
        return None
    return money.cents(quote.total)


def summary(job: ServiceJob) -> dict[str, str]:
    return {
        "charge": str(money.charge(job)),
        "paid_total": str(money.net_paid(job)),
        "balance": str(money.balance(job)),
        "deposit_required": str(money.deposit_required(job)),
    }


def method_for(code: str) -> PaymentMethod:
    method = PaymentMethod.objects.filter(code=code, is_active=True).first()
    if method is None:
        raise bad("Choose a payment method.", "payment_method")
    return method


def _record(
    request: HttpRequest | None,
    actor: User,
    job: ServiceJob,
    *,
    kind: str,
    method: PaymentMethod,
    amount: Decimal,
    reference: str,
    reason: str,
    operation_id: uuid.UUID,
    reversed_of: ServicePayment | None,
) -> ServicePayment:
    _, number = next_number(Series.RECEIPT)
    now = timezone.now()
    payment = ServicePayment(
        job=job,
        kind=kind,
        method=method,
        amount=amount,
        reference=reference,
        received_by=actor,
        received_at=now,
        receipt_number=number,
        reversed_of=reversed_of,
        reason=reason,
        operation_id=operation_id,
    )
    # The snapshot needs the figures AFTER this entry, so compute them from the ledger plus this entry.
    before = money.net_paid(job)
    after = before + signed(payment)
    figures = _figures_after(job, after)
    payment.snapshot = _build_snapshot(job, payment, actor, reversed_of, figures)
    payment.save()
    event = (
        "service_payment_reversed"
        if reversed_of is not None
        else "service_refund_recorded"
        if kind == PaymentKind.REFUND
        else "service_payment_recorded"
    )
    data = {"receipt": number, "kind": kind, "amount": str(amount), "method": method.code}
    if reversed_of is not None:
        data["reverses"] = reversed_of.receipt_number
    if reason:
        data["reason"] = reason[:200]
    ServiceTimelineEntry.objects.create(
        job=job,
        kind=TimelineKind.PAYMENT,
        reason=reason[:300],
        data={"event": event, **{k: v for k, v in data.items() if k != "reason"}},
        actor=actor,
        actor_role=active_role(actor) or "",
    )
    record_event(
        event,
        request=request,
        actor=actor,
        actor_role=active_role(actor) or "",
        location=job.location,
        target_type="service_job",
        target_ref=job.reference,
        after=data,
        operation_id=operation_id,
    )
    return payment


def _figures_after(job: ServiceJob, paid: Decimal) -> dict[str, str]:
    charge = money.charge(job)
    return {
        "charge": str(charge),
        "paid_total": str(money.cents(paid)),
        "balance": str(money.cents(charge - paid)),
    }


def _build_snapshot(
    job: ServiceJob,
    payment: ServicePayment,
    actor: User,
    reversed_of: ServicePayment | None,
    figures: dict[str, str],
) -> dict[str, Any]:
    return {
        "shop": SHOP,
        "number": payment.receipt_number,
        "entry": "reversal"
        if reversed_of is not None
        else ("refund" if payment.kind == PaymentKind.REFUND else "payment"),
        "kind": payment.kind,
        "reverses": reversed_of.receipt_number if reversed_of is not None else None,
        "job_reference": job.reference,
        "branch": {"name": job.location.name, "code": job.location.code},
        "customer": {"name": job.customer.name, "phone": job.customer.phone},
        "device": job.device_description,
        "service_type": job.service_type.name,
        "payment_method": payment.method.code,
        "amount": str(payment.amount),
        "reference": payment.reference,
        "reason": payment.reason,
        "received_by": actor.full_name,
        "received_at": payment.received_at.isoformat(),
        **figures,
    }


def rebuild_snapshot(payment: ServicePayment) -> dict[str, Any]:
    """A snapshot for an entry written before snapshots existed (never stored; the ledger stays untouched)."""
    job = payment.job
    after = money.net_paid(job)
    return _build_snapshot(job, payment, payment.received_by, payment.reversed_of, _figures_after(job, after))


def _replay(job: ServiceJob, operation_id: uuid.UUID) -> ServicePayment | None:
    existing = ServicePayment.objects.filter(operation_id=operation_id).first()
    if existing is None:
        return None
    if existing.job_id != job.pk:
        raise ApiError(409, "idempotency_conflict", "This Idempotency-Key was already used.")
    return existing


def _may_move_money_out(actor: User, job: ServiceJob, what: str) -> None:
    role = active_role(actor)
    if role not in MONEY_OUT_ROLES:
        raise ApiError(403, "permission_denied", f"Front Staff cannot record a {what}.")
    if role not in UNLIMITED_ROLES and work_started(job):
        raise ApiError(
            403,
            "refund_needs_admin",
            f"Work has started on this job, so a {what} needs a Warehouse Admin or Super Admin.",
        )


def record_payment(
    request: HttpRequest | None,
    actor: User,
    session: Any,
    job_id: int,
    *,
    kind: str,
    method_code: str,
    amount: Decimal,
    reference: str,
    reason: str,
    operation_id: uuid.UUID,
) -> ServicePayment:
    require_action(actor, "services.manage")
    reference, reason = reference.strip(), reason.strip()
    if amount <= 0:
        raise bad("The amount must be more than zero.", "amount")
    with transaction.atomic():
        job = lock_job(actor, session, job_id)
        replay = _replay(job, operation_id)
        if replay is not None:
            return replay
        method = method_for(method_code)
        paid = money.net_paid(job)
        if kind == PaymentKind.REFUND:
            _may_move_money_out(actor, job, "refund")  # FIX-2: the role first, then the input
            if not reason:
                raise bad("Say why the money is refunded.", "reason")
            if amount > paid:
                raise ApiError(
                    409,
                    "refund_exceeds_paid",
                    f"Only {paid} has been paid, so that is the most to refund.",
                    "amount",
                )
        else:
            if job.status in CLOSED_FOR_NEW_MONEY:
                raise ApiError(409, "job_closed", "No payment can be taken on a closed job.")
            ceiling = cap(job)
            if ceiling is None:
                raise ApiError(409, "no_quote", "Issue a quote before taking a payment.")
            if kind != PaymentKind.DEPOSIT and money.approved_quote(job) is None:
                raise ApiError(
                    409, "quote_not_approved", "The customer must approve the quote before this payment."
                )
            if paid + amount > ceiling:
                raise ApiError(
                    409,
                    "overpayment",
                    f"That would take the total paid above {ceiling}. The most that can still be paid is "
                    f"{max(ceiling - paid, Decimal('0.00'))}.",
                    "amount",
                )
            if kind == PaymentKind.FINAL_PAYMENT and amount != ceiling - paid:
                raise ApiError(
                    409,
                    "final_payment_not_balance",
                    f"A final payment must settle the balance of {ceiling - paid}.",
                    "amount",
                )
        return _record(
            request,
            actor,
            job,
            kind=kind,
            method=method,
            amount=amount,
            reference=reference,
            reason=reason,
            operation_id=operation_id,
            reversed_of=None,
        )


def reverse_payment(
    request: HttpRequest | None,
    actor: User,
    session: Any,
    job_id: int,
    payment_id: int,
    *,
    reason: str,
    operation_id: uuid.UUID,
) -> ServicePayment:
    require_action(actor, "services.manage")
    reason = reason.strip()
    if not reason:
        raise bad("Say why the entry is reversed.", "reason")
    with transaction.atomic():
        job = lock_job(actor, session, job_id)
        replay = _replay(job, operation_id)
        if replay is not None:
            return replay
        target = (
            ServicePayment.objects.select_for_update(of=("self",))
            .select_related("method")
            .filter(pk=payment_id, job=job)
            .first()
        )
        if target is None:
            raise ApiError(404, "not_found", "No such payment on this job.")
        _may_move_money_out(actor, job, "reversal")
        if is_reversal(target):
            raise ApiError(409, "already_a_reversal", "A reversal cannot itself be reversed.")
        if ServicePayment.objects.filter(reversed_of=target).exists():
            raise ApiError(409, "already_reversed", "This entry was already reversed.")
        paid = money.net_paid(job)
        new_total = paid - signed(target)
        if new_total < 0:
            raise ApiError(
                409,
                "reversal_exceeds_paid",
                "Reversing this would leave less than nothing paid. Reverse the later refund first.",
            )
        ceiling = cap(job)
        if target.kind == PaymentKind.REFUND and ceiling is not None and new_total > ceiling:
            raise ApiError(409, "overpayment", f"That would take the total paid above {ceiling}.")
        return _record(
            request,
            actor,
            job,
            kind=target.kind,
            method=target.method,
            amount=target.amount,
            reference=target.reference,
            reason=reason,
            operation_id=operation_id,
            reversed_of=target,
        )

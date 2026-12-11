"""Job money, derived from the ledgers (plan principle 4): nothing here is stored or editable.

paid = deposits and payments minus refunds, where a reversal counts the opposite way to the entry it reverses.
charge = the total of the current approved quote revision (the final charge arrives with BSV2.3).
balance = charge minus paid.
"""

from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Case, DecimalField, F, Sum, Value, When
from django.db.models.functions import Coalesce

from services.models import PaymentKind, QuoteState, ServiceJob, ServicePayment, ServiceQuote

ZERO = Decimal("0.00")
CENT = Decimal("0.01")


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def net_paid(job: ServiceJob) -> Decimal:
    sign = Case(
        When(kind=PaymentKind.REFUND, reversed_of__isnull=True, then=Value(-1)),
        When(kind=PaymentKind.REFUND, reversed_of__isnull=False, then=Value(1)),
        When(reversed_of__isnull=False, then=Value(-1)),
        default=Value(1),
    )
    total = ServicePayment.objects.filter(job=job).aggregate(
        t=Coalesce(Sum(F("amount") * sign, output_field=DecimalField(max_digits=14, decimal_places=2)), ZERO)
    )["t"]
    return cents(Decimal(total))


def current_quote(job: ServiceJob) -> ServiceQuote | None:
    """The highest revision that has not been superseded."""
    return job.quotes.exclude(state=QuoteState.SUPERSEDED).order_by("-revision").first()


def approved_quote(job: ServiceJob) -> ServiceQuote | None:
    quote = current_quote(job)
    return quote if quote is not None and quote.state == QuoteState.APPROVED else None


def charge(job: ServiceJob) -> Decimal:
    quote = approved_quote(job)
    return cents(quote.total) if quote is not None else ZERO


def balance(job: ServiceJob) -> Decimal:
    return cents(charge(job) - net_paid(job))


def deposit_required(job: ServiceJob) -> Decimal:
    """The deposit the service type asks for (a percentage of the approved quote); zero by default."""
    return cents(charge(job) * job.service_type.min_deposit_percent / Decimal(100))


def unreturned_parts(job: ServiceJob) -> int:
    return sum(1 for p in job.parts.all() if p.returned_quantity < p.quantity and not p.written_off_reason)

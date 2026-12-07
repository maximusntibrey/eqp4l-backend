"""Data protection operations (B15.5, Ghana Data Protection Act 2012): retention, export, erase.

- Retention: a customer with no sale for `CUSTOMER_RETENTION_DAYS` (default 2555, about seven years; the
period
  is a placeholder pending the owner and legal advice, D17) has the personal details erased.
- Erase: name, phone, e-mail and consent are replaced; the row and its sales stay (the sales are financial
  records), so totals and stock history do not change. The phone becomes a reserved +999 placeholder that is
  not a real number, so the same person may come back later as a new customer.
- Export: everything held about one customer as JSON (their record, their sales, their consent wording).
- Frozen receipts and credit notes are append-only financial records kept for the statutory period; they are
  not rewritten (see docs/DATA_PROTECTION.md).
Audit events name the customer by reference and never carry the personal values.
"""

from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import Max, QuerySet
from django.db.models.functions import Coalesce
from django.utils import timezone

from audit.services import record_event
from customers.models import Customer

ERASED_NAME = "Erased customer"


def retention_days() -> int:
    return int(settings.CUSTOMER_RETENTION_DAYS)


def expired_customers(days: int | None = None, now: Any = None) -> QuerySet[Customer]:
    """Customers not yet erased whose last sale (or creation, if none) is older than the retention period."""
    cutoff = (now or timezone.now()) - timedelta(days=days if days is not None else retention_days())
    return (
        Customer.objects.filter(erased_at__isnull=True)
        .annotate(last_activity=Coalesce(Max("sales__sold_at"), "created_at"))
        .filter(last_activity__lt=cutoff)
        .order_by("pk")
    )


def erase_customer(customer_id: int, *, reason: str, actor: Any = None, ref_source: str = "") -> bool:
    """Erase one customer's personal details. Returns False when already erased. Audited, no values."""
    with transaction.atomic():
        customer = Customer.objects.select_for_update().get(pk=customer_id)
        if customer.erased_at is not None:
            return False
        customer.name = ERASED_NAME
        customer.phone = f"+999{customer.pk:010d}"[:16]
        customer.email = ""
        customer.consent_text = ""
        customer.consent_at = None
        customer.erased_at = timezone.now()
        customer.save()
        from sales.models import ReceiptShare  # local: the sales app imports customers

        revoked = ReceiptShare.objects.filter(
            receipt__sale__customer=customer, revoked_at__isnull=True
        ).update(revoked_at=timezone.now())
        record_event(
            "customer_shares_revoked",
            actor=actor,
            actor_login_id="" if actor else "system",
            actor_role="" if actor is None else "super_admin",
            target_type="customer",
            target_ref=customer.reference,
            after={"count": revoked},
        )
        record_event(
            "customer_erased",
            actor=actor,
            actor_login_id="" if actor else "system",
            actor_role="" if actor is None else "super_admin",
            target_type="customer",
            target_ref=customer.reference,
            after={"reason": reason[:200], "source": ref_source or "command"},
        )
    return True


def apply_retention(days: int | None = None, *, dry_run: bool = False) -> list[str]:
    """Erase every expired customer; returns their references. A dry run only lists them."""
    done: list[str] = []
    for customer in list(expired_customers(days)):
        if dry_run or erase_customer(customer.pk, reason="retention period passed", ref_source="retention"):
            done.append(customer.reference)
    return done


def export_customer(customer: Customer) -> dict[str, Any]:
    """Everything held about one customer (for a data-subject access request)."""
    sales = [
        {
            "reference": sale.reference,
            "sold_at": sale.sold_at.isoformat(),
            "branch": sale.location.name,
            "status": sale.status,
            "total": str(sale.total),
            "payment_method": sale.payment_method.code,
            "consent_text": sale.consent_text,
            "consent_at": sale.consent_at.isoformat() if sale.consent_at else None,
            "receipts": [r.number for r in sale.receipts.order_by("id")],
        }
        for sale in customer.sales.select_related("location", "payment_method").order_by("id")
    ]
    return {
        "reference": customer.reference,
        "name": customer.name,
        "phone": customer.phone,
        "email": customer.email,
        "consent_text": customer.consent_text,
        "consent_at": customer.consent_at.isoformat() if customer.consent_at else None,
        "created_at": customer.created_at.isoformat(),
        "erased_at": customer.erased_at.isoformat() if customer.erased_at else None,
        "sales": sales,
    }

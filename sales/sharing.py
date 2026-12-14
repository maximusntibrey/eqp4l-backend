"""Receipt sharing (B15.2, CR5b): secure links and e-mail.

The token is 128 random bits. It is derived from the request's Idempotency-Key (so a replay shows the same
value) and only its SHA-256 is stored. A share expires or is revoked: the public lookup then behaves exactly
like an unknown token. No e-mail address is stored or audited; the e-mail body holds the link, the receipt
number, the shop and the total, nothing else.
"""

import hashlib
import logging
import re
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.utils import timezone

from sales.models import EmailStatus, Receipt, ReceiptShare
from sales.receipts import with_staff_name

log = logging.getLogger(__name__)
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{22}$")  # 16 bytes, base64url without padding
PUBLIC_PATH = "/api/v1/public/receipts/{token}/"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def link_for(token: str) -> str:
    base = str(settings.RECEIPT_LINK_BASE).rstrip("/")
    return f"{base}/r/{token}" if base else PUBLIC_PATH.format(token=token)


def status_of(share: ReceiptShare, now: Any = None) -> str:
    now = now or timezone.now()
    if share.revoked_at is not None:
        return "revoked"
    return "expired" if share.expires_at <= now else "active"


def clean_email(value: str) -> str:
    try:
        validate_email(value)
    except ValidationError:
        raise ValueError("Enter a valid e-mail address.") from None
    return value.strip()


def find_active(token: str) -> ReceiptShare | None:
    """The live share for a token, or None for anything else (malformed, unknown, expired, revoked)."""
    if not TOKEN_RE.match(token or ""):
        return None
    return (
        ReceiptShare.objects.select_related("receipt")
        .filter(token_hash=hash_token(token), revoked_at__isnull=True, expires_at__gt=timezone.now())
        .first()
    )


PUBLIC_FIELDS = (
    "kind", "shop", "sale_reference", "sold_at", "staff_name", "payment_method", "total", "original_receipt"
)  # fmt: skip
PUBLIC_LINE_FIELDS = ("sku", "item_name", "category", "attributes", "quantity", "unit_price", "line_total")


def public_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """What a person holding the link may see, by whitelist: the receipt with the seller's NAME (never the
    login ID), the customer's name only (no phone or e-mail) and only the known line fields. A field added to
    the snapshot later stays private until it is listed here."""
    full = with_staff_name(snapshot)
    out: dict[str, Any] = {key: full[key] for key in PUBLIC_FIELDS if key in full}
    branch = full.get("branch") or {}
    out["branch"] = {"code": branch.get("code", ""), "name": branch.get("name", "")}
    customer = full.get("customer")
    out["customer"] = {"name": customer.get("name", "")} if customer else None
    out["lines"] = [{k: line[k] for k in PUBLIC_LINE_FIELDS if k in line} for line in full.get("lines", [])]
    return out


def create_share(*, receipt: Receipt, user: Any, token: str, channel: str, hours: int) -> ReceiptShare:
    now = timezone.now()
    return ReceiptShare.objects.create(
        receipt=receipt,
        token_hash=hash_token(token),
        channel=channel,
        created_by=user,
        created_at=now,
        expires_at=now + timedelta(hours=hours),
    )


def send_receipt_email(share: ReceiptShare, token: str, address: str) -> str:
    """Send the link; returns the e-mail status. A failure is logged without the address or link."""
    if not settings.EMAIL_CONFIGURED:
        return EmailStatus.NOT_CONFIGURED
    snapshot = share.receipt.snapshot
    shop = snapshot.get("shop", "")
    body = (
        f"Thank you for shopping with {shop}.\n\n"
        f"Your {'credit note' if share.receipt.kind == 'credit_note' else 'receipt'} "
        f"{share.receipt.number} (total GHS {snapshot.get('total', '')}) is here:\n"
        f"{link_for(token)}\n\n"
        f"The link works until {share.expires_at.strftime('%d %b %Y %H:%M')} UTC. "
        "If you did not buy from us, ignore this message."
    )
    try:
        sent = send_mail(
            f"Your {shop} receipt {share.receipt.number}",
            body,
            settings.DEFAULT_FROM_EMAIL,
            [address],
            fail_silently=False,
        )
    except Exception:
        log.warning("receipt e-mail for share %s failed", share.pk, exc_info=False)
        return EmailStatus.FAILED
    return EmailStatus.SENT if sent else EmailStatus.FAILED

"""Customer sign-in and account actions (BST2.1; STOREFRONT_PLAN 5.2, 10 and decisions 11 and 14).

Sign-in is a phone number plus an SMS code, with no password:
1. `request_code(phone)`: always answers the same, for a known phone, a new one and a deleted one (enumeration
   safe). An unknown phone gets an UNVERIFIED account (purged after 30 days if never verified). A code is six
   digits, lives 10 minutes, is stored only as a keyed hash, allows 5 guesses and is used once.
2. `verify_code(phone, code, name)`: every failure (unknown phone, wrong, expired, used, locked) is the same
   400 `invalid_code`. Five wrong codes in a row lock the account for 15 minutes; during a lockout even the
   right code is refused with the same answer. A good code verifies the phone, links the in-store customer
   with
   the same number, and opens a session.
Throttles: per client address in the view (429), and per phone here (a gap between sends and an hourly cap:
nothing is sent and the answer stays the same 202, FIX-1).
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.utils import timezone

from audit.services import record_event
from config.errors import ApiError
from customers.models import Customer
from customers.phone import HELP, InvalidPhone, normalise_phone
from shop_accounts.auth import hash_token
from shop_accounts.models import ShopCart, ShopCode, ShopCustomer, ShopSession
from shop_accounts.sms import SmsError, get_adapter

DELETED_NAME = "Deleted customer"
INVALID_CODE = "That code is wrong or has expired. Ask for a new one."


def invalid_code() -> ApiError:
    return ApiError(400, "invalid_code", INVALID_CODE, "code")


def clean_phone(raw: str) -> str:
    try:
        return normalise_phone(raw)
    except InvalidPhone:
        raise ApiError(400, "validation_error", HELP, "phone") from None


def code_hash(phone: str, code: str) -> str:
    """Keyed hash of the code, bound to the phone, so a stolen table gives no usable code."""
    key = str(settings.SECRET_KEY).encode()
    return hmac.new(key, f"shop-code:{phone}:{code}".encode(), hashlib.sha256).hexdigest()


def audit(
    request: HttpRequest | None,
    customer: ShopCustomer | None,
    action: str,
    after: dict[str, Any] | None = None,
) -> None:
    ref = customer.reference if customer is not None else ""
    record_event(
        action,
        request=request,
        actor_login_id=f"shop:{ref}" if ref else "shop",
        actor_role="shop_customer",
        target_type="shop_customer",
        target_ref=ref,
        after=after or {},
    )


def request_code(request: HttpRequest | None, raw_phone: str, name: str = "") -> None:
    """Send a sign-in code. The caller always shows the same message whatever happens here, a per-phone
    throttle included (nothing is sent then); only the per-address throttle answers 429."""
    phone = clean_phone(raw_phone)
    with transaction.atomic():
        customer = (
            ShopCustomer.objects.select_for_update().filter(phone=phone, deleted_at__isnull=True).first()
        )
        if customer is None:
            try:
                with transaction.atomic():
                    customer = ShopCustomer.objects.create(phone=phone, name=name.strip()[:120])
            except IntegrityError:  # two first requests at once: use the row the other one made
                customer = ShopCustomer.objects.select_for_update().get(phone=phone)
            audit(request, customer, "shop_account_created")
        elif not customer.is_verified and name.strip() and not customer.name:
            customer.name = name.strip()[:120]
            customer.save(update_fields=["name"])
        now = timezone.now()  # after the lock: a waiting twin must see the other one's code as in the past
        recent = customer.codes.filter(created_at__gt=now - timedelta(hours=1))
        last = recent.order_by("-created_at").first()
        wait = int(settings.SHOP_CODE_RESEND_SECONDS)
        if recent.count() >= int(settings.SHOP_CODES_PER_HOUR) or (
            last is not None and now - last.created_at < timedelta(seconds=wait)
        ):
            # FIX-1: a throttled phone answers exactly like a new one and sends nothing, so the answer never
            # shows that a code was sent to this number recently. The real limit is the per-address throttle.
            return
        code = f"{secrets.randbelow(1_000_000):06d}"
        ShopCode.objects.create(
            customer=customer,
            code_hash=code_hash(phone, code),
            expires_at=now + timedelta(seconds=int(settings.SHOP_CODE_TTL_SECONDS)),
        )
        minutes = int(settings.SHOP_CODE_TTL_SECONDS) // 60
        text = f"Your Payless4Laptops code is {code}. It works for {minutes} minutes."
        try:
            get_adapter().send(phone, text)
        except SmsError:
            # The code row is rolled back with the request: nothing is left that could be guessed.
            raise ApiError(
                503, "sms_unavailable", "We could not send the code. Try again in a moment."
            ) from None
        audit(request, customer, "shop_code_requested")


@dataclass
class SignedIn:
    customer: ShopCustomer
    token: str
    expires_at: Any


def link_pos_customer(customer: ShopCustomer) -> None:
    """Link the in-store customer with the same verified number, so past purchases can show up later."""
    pos = Customer.objects.filter(phone=customer.phone, erased_at__isnull=True).first()
    if pos is not None and customer.pos_customer_id != pos.pk:
        customer.pos_customer = pos
        customer.save(update_fields=["pos_customer"])


def verify_code(request: HttpRequest | None, raw_phone: str, code: str, name: str = "") -> SignedIn:
    """Check a code and sign in. Wrong guesses are counted and committed, then refused."""
    phone = clean_phone(raw_phone)
    now = timezone.now()
    outcome = _check(phone, code.strip(), name.strip(), now)
    customer, failed = outcome
    if customer is None:
        raise invalid_code()
    if failed:
        audit(request, customer, "shop_code_failed")
        raise invalid_code()
    token = secrets.token_urlsafe(32)
    with transaction.atomic():
        customer = ShopCustomer.objects.select_for_update().get(pk=customer.pk)
        first_time = not customer.is_verified
        if first_time:
            customer.phone_verified_at = now
        customer.last_login_at = now
        if name and not customer.name:
            customer.name = name[:120]
        customer.save()
        link_pos_customer(customer)
        session = ShopSession.objects.create(
            customer=customer,
            token_hash=hash_token(token),
            expires_at=now + timedelta(days=int(settings.SHOP_SESSION_DAYS)),
        )
        audit(request, customer, "shop_account_verified" if first_time else "shop_signed_in")
    return SignedIn(customer, token, session.expires_at)


def _check(phone: str, code: str, name: str, now: Any) -> tuple[ShopCustomer | None, bool]:
    """(customer, failed). `customer` is None when the phone has no usable account. A correct code is marked
    used here; a wrong one is counted and may lock the account. Runs in its own transaction so a refusal still
    keeps the counters."""
    with transaction.atomic():
        customer = (
            ShopCustomer.objects.select_for_update().filter(phone=phone, deleted_at__isnull=True).first()
        )
        if customer is None:
            # same work as a real check, so the answer takes about as long
            hmac.compare_digest(code_hash(phone, code), code_hash(phone, "000000"))
            return None, True
        if customer.locked_until is not None and customer.locked_until > now:
            return customer, True
        latest = (
            customer.codes.select_for_update()
            .filter(consumed_at__isnull=True, expires_at__gt=now)
            .order_by("-created_at")
            .first()
        )
        if latest is None or latest.attempts >= int(settings.SHOP_CODE_MAX_ATTEMPTS):
            return customer, True
        if hmac.compare_digest(latest.code_hash, code_hash(phone, code)):
            if not customer.name and not name:
                raise ApiError(400, "validation_error", "Tell us your name to finish signing up.", "name")
            latest.consumed_at = now
            latest.save(update_fields=["consumed_at"])
            customer.failed_attempts = 0
            customer.locked_until = None
            customer.save(update_fields=["failed_attempts", "locked_until"])
            return customer, False
        latest.attempts += 1
        latest.save(update_fields=["attempts"])
        customer.failed_attempts += 1
        if customer.failed_attempts >= int(settings.SHOP_LOCKOUT_AFTER):
            customer.locked_until = now + timedelta(minutes=int(settings.SHOP_LOCKOUT_MINUTES))
            customer.failed_attempts = 0
        customer.save(update_fields=["failed_attempts", "locked_until"])
        return customer, True


def sign_out(request: HttpRequest | None, session: ShopSession) -> None:
    ShopSession.objects.filter(pk=session.pk, revoked_at__isnull=True).update(revoked_at=timezone.now())
    audit(request, session.customer, "shop_signed_out")


def delete_account(request: HttpRequest | None, customer: ShopCustomer) -> None:
    """Deletion on request: personal details replaced, addresses, codes and sessions removed. The row stays so
    orders keep their link (a financial record); the in-store customer record is untouched and follows its own
    retention."""
    with transaction.atomic():
        row = ShopCustomer.objects.select_for_update().get(pk=customer.pk)
        if row.deleted_at is not None:
            return
        row.addresses.all().delete()
        row.codes.all().delete()
        ShopCart.objects.filter(customer=row).delete()
        row.sessions.update(revoked_at=timezone.now())
        row.name = DELETED_NAME
        row.email = ""
        row.phone = f"+999{row.pk:010d}"[:16]
        row.pos_customer = None
        row.deleted_at = timezone.now()
        row.save()
        audit(request, row, "shop_account_deleted")


def export_account(request: HttpRequest | None, customer: ShopCustomer) -> dict[str, Any]:
    """Everything held about the customer (a data-subject access request)."""
    body: dict[str, Any] = {
        "reference": customer.reference,
        "phone": customer.phone,
        "name": customer.name,
        "email": customer.email,
        "created_at": customer.created_at.isoformat(),
        "phone_verified_at": customer.phone_verified_at.isoformat() if customer.phone_verified_at else None,
        "last_login_at": customer.last_login_at.isoformat() if customer.last_login_at else None,
        "in_store_customer": customer.pos_customer.reference if customer.pos_customer else None,
        "addresses": [
            {
                "label": a.label,
                "recipient_name": a.recipient_name,
                "phone": a.phone,
                "line1": a.line1,
                "line2": a.line2,
                "city": a.city,
                "region": a.region,
                "is_default": a.is_default,
            }
            for a in customer.addresses.all()
        ],
    }
    from shop_accounts import cart as cart_service  # local: the cart module imports this app's models

    body["cart"] = cart_service.export_cart(customer)
    audit(request, customer, "shop_account_exported")
    return body


def purge_unverified(days: int | None = None, *, dry_run: bool = False) -> int:
    """Delete accounts never verified within `days` (default 30). Returns how many (or would be)."""
    cutoff = timezone.now() - timedelta(
        days=days if days is not None else int(settings.SHOP_UNVERIFIED_PURGE_DAYS)
    )
    stale = ShopCustomer.objects.filter(phone_verified_at__isnull=True, created_at__lt=cutoff)
    count = stale.count()
    if count and not dry_run:
        with transaction.atomic():
            stale.delete()
            record_event(
                "shop_unverified_purged",
                actor_login_id="system",
                target_type="shop_customer",
                after={
                    "count": count,
                    "days": days if days is not None else int(settings.SHOP_UNVERIFIED_PURGE_DAYS),
                },
            )
    return count

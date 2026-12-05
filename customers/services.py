"""Customer rules (B13.9, B13.16): find or create by phone at sale time, and audited edits.

A sale names its customer (name and phone, email optional). The phone is normalised (`customers.phone`) and
the
customer is looked up by it: an existing customer is reused and never duplicated, whatever the formatting and
whatever name is typed; a new phone makes a new customer. Two sales with one new phone at the same moment
create ONE customer (the database unique constraint decides, the loser reads the winner's row).
Audit events never carry the name, phone or email: they name the customer by reference and the changed fields.
"""

from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import User
from audit.services import record_event
from config.errors import ApiError
from customers.models import Customer
from customers.phone import InvalidPhone, normalise_phone
from roles.permissions import require_action
from roles.services import active_role

NAME_MAX = 200
CONSENT_MAX = 2000


def clean_customer(data: dict[str, Any] | None, prefix: str = "customer") -> dict[str, str]:
    """Check the customer part of a sale. Errors name the field, e.g. `customer.phone`."""
    if not data:
        raise ApiError(400, "validation_error", "Enter the customer's name and phone number.", prefix)
    name = str(data.get("name", "")).strip()
    if not name:
        raise ApiError(400, "validation_error", "Enter the customer's name.", f"{prefix}.name")
    if len(name) > NAME_MAX:
        raise ApiError(400, "validation_error", f"Use at most {NAME_MAX} characters.", f"{prefix}.name")
    try:
        phone = normalise_phone(str(data.get("phone", "")))
    except InvalidPhone as exc:
        raise ApiError(400, "validation_error", str(exc), f"{prefix}.phone") from None
    email = str(data.get("email", "") or "").strip()
    if email:
        try:
            validate_email(email)
        except DjangoValidationError:
            raise ApiError(
                400, "validation_error", "Enter a valid email address.", f"{prefix}.email"
            ) from None
    consent = str(data.get("consent_text", "") or "").strip()
    if len(consent) > CONSENT_MAX:
        raise ApiError(
            400, "validation_error", f"Use at most {CONSENT_MAX} characters.", f"{prefix}.consent_text"
        )
    return {"name": name, "phone": phone, "email": email, "consent_text": consent}


def find_or_create_customer(
    request: HttpRequest | None, actor: User, clean: dict[str, str]
) -> tuple[Customer, bool]:
    """The customer for this phone number: the existing one, else a new one. Call inside a transaction."""
    existing = Customer.objects.filter(phone=clean["phone"]).first()
    if existing is not None:
        return existing, False
    consent = {
        "consent_text": clean["consent_text"],
        "consent_at": timezone.now() if clean["consent_text"] else None,
    }
    try:
        with transaction.atomic():  # a savepoint: losing the race must not break the sale's transaction
            customer = Customer.objects.create(
                phone=clean["phone"],
                name=clean["name"],
                email=clean["email"],
                created_by=actor,
                updated_by=actor,
                **consent,
            )
    except IntegrityError:  # another sale created this phone first: use that one
        return Customer.objects.get(phone=clean["phone"]), False
    record_event(
        "customer_created",
        request=request,
        actor=actor,
        target_type="customer",
        target_ref=customer.reference,
        after={
            "source": "sale",
            "has_email": bool(customer.email),
            "consent_recorded": bool(customer.consent_at),
        },
    )
    return customer, True


def update_customer(
    request: HttpRequest | None, actor: User, customer_id: int, changes: dict[str, str]
) -> Customer:
    """Edit a customer's name or email (SA and WA, `customers.edit`). The phone is the identity: never edited.

    The audit event lists the changed field NAMES only, never the old or new personal values.
    """
    require_action(actor, "customers.edit")
    if not changes or set(changes) - {"name", "email"}:
        raise ApiError(400, "validation_error", "Send a name or an email to change.", "name")
    with transaction.atomic():
        customer = Customer.objects.select_for_update().filter(pk=customer_id).first()
        if customer is None:
            raise ApiError(404, "not_found", "No such customer.")
        changed: list[str] = []
        if "name" in changes:
            name = changes["name"].strip()
            if not name or len(name) > NAME_MAX:
                raise ApiError(400, "validation_error", "Enter the customer's name.", "name")
            if name != customer.name:
                customer.name, changed = name, [*changed, "name"]
        if "email" in changes:
            email = changes["email"].strip()
            if email:
                try:
                    validate_email(email)
                except DjangoValidationError:
                    raise ApiError(400, "validation_error", "Enter a valid email address.", "email") from None
            if email != customer.email:
                customer.email, changed = email, [*changed, "email"]
        if changed:
            customer.updated_by = actor
            customer.save()
            record_event(
                "customer_updated",
                request=request,
                actor=actor,
                actor_role=active_role(actor) or "",
                target_type="customer",
                target_ref=customer.reference,
                before={"fields": changed},
                after={"fields": changed},
            )
    return customer

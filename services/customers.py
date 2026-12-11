"""Service customers (BSV1.2, CR16): the shared sales customer record plus what services adds.

Owner decision 7: one person, one history. A service customer IS a `customers.Customer` (identified by the
normalised phone number); `ServiceCustomerProfile` holds the address, notes and the archive flag and
`ServiceCustomerBranch` records where the customer was registered or served, which decides who sees them.
No hard delete: archive only. Audit rows name fields, never personal values.
"""

from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import User
from audit.services import record_event
from branches.models import Location
from config.errors import ApiError
from customers.models import Customer
from customers.services import clean_customer
from roles.permissions import has_action, require_action
from roles.services import active_role
from services.models import ServiceCustomerBranch, ServiceCustomerProfile
from services.scope import scope_location_id, sees_every_branch

ADDRESS_MAX = 300
NOTES_MAX = 2000


def customer_queryset(user: User, session: Any) -> Any:
    """Customers the user may see: all for SA and WA; for BA and FS those registered or served at their
    branch, or with a sale there (the sales rule, so the two screens agree). Erased ones are never listed."""
    qs = Customer.objects.filter(erased_at__isnull=True).select_related("service_profile")
    if sees_every_branch(user):
        return qs
    loc = scope_location_id(user, session)
    if loc is None:
        return Customer.objects.none()
    served = ServiceCustomerBranch.objects.filter(customer=OuterRef("pk"), location_id=loc)
    return qs.filter(Q(Exists(served)) | Q(sales__location_id=loc)).distinct()


def _own_location(actor: User, session: Any) -> Location | None:
    """Where a new customer is registered: the branch the actor works in. SA and WA may have none."""
    loc_id = scope_location_id(actor, session)
    if loc_id is None:
        if sees_every_branch(actor):
            chosen = session.get("working_branch_id") if session is not None else None
            return Location.objects.filter(pk=chosen).first() if chosen else None
        raise ApiError(400, "validation_error", "Choose a working branch first.", "location_id")
    return Location.objects.get(pk=loc_id)


def _clean_text(data: dict[str, Any], key: str, limit: int) -> str | None:
    if key not in data:
        return None
    value = str(data[key] or "").strip()
    if len(value) > limit:
        raise ApiError(400, "validation_error", f"Use at most {limit} characters.", key)
    return value


def _link(customer: Customer, location: Location | None, *, details_visible: bool = True) -> bool:
    if location is None:
        return False
    _, created = ServiceCustomerBranch.objects.get_or_create(
        customer=customer, location=location, defaults={"details_visible": details_visible}
    )
    return created


def hidden_detail_ids(user: User, session: Any, customer_ids: list[int]) -> set[int]:
    """Customers whose email, address and notes this user must not see: for Branch Admin and Front Staff, the
    ones their branch only linked by phone from another branch. Super Admin and Warehouse Admin see all."""
    loc = scope_location_id(user, session)
    if loc is None or not customer_ids:
        return set()
    return set(
        ServiceCustomerBranch.objects.filter(
            customer_id__in=customer_ids, location_id=loc, details_visible=False
        ).values_list("customer_id", flat=True)
    )


def register_customer(
    request: HttpRequest | None, actor: User, session: Any, data: dict[str, Any], use_existing: bool = False
) -> tuple[Customer, bool]:
    """Create a service customer, or - when the phone is known - warn, or (with `use_existing`) link the known
    one to this branch. Returns (customer, created)."""
    require_action(actor, "services.manage")
    clean = clean_customer(data)
    address = _clean_text(data, "address", ADDRESS_MAX) or ""
    notes = _clean_text(data, "notes", NOTES_MAX) or ""
    location = _own_location(actor, session)
    with transaction.atomic():
        existing = Customer.objects.select_for_update().filter(phone=clean["phone"]).first()
        if existing is None:
            try:
                with transaction.atomic():
                    customer = Customer.objects.create(
                        phone=clean["phone"],
                        name=clean["name"],
                        email=clean["email"],
                        consent_text=clean["consent_text"],
                        consent_at=timezone.now() if clean["consent_text"] else None,
                        created_by=actor,
                        updated_by=actor,
                    )
            except IntegrityError:  # another clerk registered this phone a moment ago
                existing = Customer.objects.get(phone=clean["phone"])
            else:
                ServiceCustomerProfile.objects.create(customer=customer, address=address, notes=notes)
                _link(customer, location)
                record_event(
                    "customer_created",
                    request=request,
                    actor=actor,
                    location=location,
                    target_type="customer",
                    target_ref=customer.reference,
                    after={"source": "service", "has_email": bool(customer.email)},
                )
                return customer, True
        profile = ServiceCustomerProfile.objects.filter(customer=existing).first()
        if profile is not None and profile.archived_at is not None:
            raise ApiError(
                409, "customer_archived", "That customer is archived. Ask an admin to restore them.", "phone"
            )
        if not use_existing:
            raise ApiError(
                409,
                "duplicate_phone",
                f"A customer with this phone number already exists ({existing.reference}). "
                "Use that customer instead.",
                "phone",
            )
        if _link(existing, location, details_visible=False):
            record_event(
                "service_customer_linked",
                request=request,
                actor=actor,
                location=location,
                target_type="customer",
                target_ref=existing.reference,
            )
        return existing, False


def update_customer_profile(
    request: HttpRequest | None, actor: User, session: Any, customer_id: int, changes: dict[str, Any]
) -> Customer:
    """Edit a service customer. Name and email need `customers.edit` (SA, WA, as for sales customers); address
    and notes need `services.manage` and the customer in scope; archive and restore need `customers.edit`."""
    require_action(actor, "services.manage")
    if not changes:
        raise ApiError(400, "validation_error", "Send a field to change.", "name")
    admin_fields = {"name", "email", "archived"} & set(changes)
    if admin_fields and not has_action(actor, "customers.edit"):
        raise ApiError(403, "permission_denied", "Your role is not allowed to do this.")
    with transaction.atomic():
        found = customer_queryset(actor, session).filter(pk=customer_id).first()
        if found is None:
            raise ApiError(404, "not_found", "No such customer.")
        customer = Customer.objects.select_for_update().get(pk=found.pk)
        profile, _ = ServiceCustomerProfile.objects.get_or_create(customer=customer)
        changed: list[str] = []
        if "name" in changes:
            name = str(changes["name"]).strip()
            if not name:
                raise ApiError(400, "validation_error", "Enter the customer's name.", "name")
            if name != customer.name:
                customer.name = name
                changed.append("name")
        if "email" in changes and str(changes["email"]).strip() != customer.email:
            customer.email = str(changes["email"]).strip()
            changed.append("email")
        for key, limit in (("address", ADDRESS_MAX), ("notes", NOTES_MAX)):
            value = _clean_text(changes, key, limit)
            if value is not None and value != getattr(profile, key):
                setattr(profile, key, value)
                changed.append(key)
        if "archived" in changes:
            want = bool(changes["archived"])
            if want != (profile.archived_at is not None):
                profile.archived_at = timezone.now() if want else None
                changed.append("archived")
        if changed:
            customer.updated_by = actor
            customer.save()
            profile.save()
            record_event(
                "service_customer_updated",
                request=request,
                actor=actor,
                actor_role=active_role(actor) or "",
                target_type="customer",
                target_ref=customer.reference,
                before={"fields": changed},
                after={"fields": changed},
            )
    return customer

"""The service type catalogue (BSV1.2, plan 3.2): Super Admin and Warehouse Admin manage it, staff read it.

Suggested ranges are guidance only and never enforced. No delete: a type is deactivated, and then cannot be
chosen for a new job (jobs already using it keep it).
"""

from decimal import Decimal
from typing import Any

from django.db import IntegrityError, transaction
from django.http import HttpRequest

from accounts.models import User
from audit.services import record_event
from config.errors import ApiError
from roles.permissions import require_action
from services.models import ServiceType

FIELDS = (
    "name",
    "description",
    "default_warranty_days",
    "is_active",
    "suggested_min",
    "suggested_max",
    "taxable",
    "min_deposit_percent",
)


def _plain(value: Any) -> Any:
    return str(value) if isinstance(value, Decimal) else value


def _check_range(low: Decimal | None, high: Decimal | None) -> None:
    if low is not None and high is not None and low > high:
        raise ApiError(
            400, "validation_error", "The suggested minimum cannot exceed the maximum.", "suggested_min"
        )


def _name_taken(name: str, exclude: int | None = None) -> bool:
    qs = ServiceType.objects.filter(name__iexact=name)
    return (qs.exclude(pk=exclude) if exclude else qs).exists()


def create_type(request: HttpRequest | None, actor: User, data: dict[str, Any]) -> ServiceType:
    require_action(actor, "services.catalog.manage")
    _check_range(data.get("suggested_min"), data.get("suggested_max"))
    if _name_taken(data["name"]):
        raise ApiError(409, "conflict", "A service type with that name already exists.", "name")
    try:
        with transaction.atomic():
            row = ServiceType.objects.create(**{k: v for k, v in data.items() if k in FIELDS})
            record_event(
                "service_type_created",
                request=request,
                actor=actor,
                target_type="service_type",
                target_ref=str(row.pk),
                after={"name": row.name},
            )
    except IntegrityError:  # a clash decided by the database (two requests at once)
        raise ApiError(409, "conflict", "A service type with that name already exists.", "name") from None
    return row


def update_type(
    request: HttpRequest | None, actor: User, type_id: int, changes: dict[str, Any]
) -> ServiceType:
    require_action(actor, "services.catalog.manage")
    if not changes:
        raise ApiError(400, "validation_error", "Send a field to change.", "name")
    with transaction.atomic():
        row = ServiceType.objects.select_for_update().filter(pk=type_id).first()
        if row is None:
            raise ApiError(404, "not_found", "No such service type.")
        merged_min = changes.get("suggested_min", row.suggested_min)
        merged_max = changes.get("suggested_max", row.suggested_max)
        _check_range(merged_min, merged_max)
        if "name" in changes and _name_taken(changes["name"], exclude=row.pk):
            raise ApiError(409, "conflict", "A service type with that name already exists.", "name")
        before: dict[str, Any] = {}
        after: dict[str, Any] = {}
        for field, value in changes.items():
            if field in FIELDS and getattr(row, field) != value:
                before[field], after[field] = _plain(getattr(row, field)), _plain(value)
                setattr(row, field, value)
        if after:
            row.save()
            record_event(
                "service_type_updated",
                request=request,
                actor=actor,
                target_type="service_type",
                target_ref=str(row.pk),
                before=before,
                after=after,
            )
    return row

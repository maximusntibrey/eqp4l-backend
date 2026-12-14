"""Services settings (plan 3.12): Super Admin only, every change audited with the changed values."""

from decimal import Decimal
from typing import Any

from django.db import transaction
from django.http import HttpRequest

from accounts.models import User
from audit.services import record_event
from roles.permissions import require_action
from services.flag import get_settings
from services.models import ServiceSettings

# Draft intake-receipt wording (plan 5.6, owner decision 15: accepted as drafted, with a local consumer-rules
# check before go-live). `{days}` is the abandoned-device period from the settings.
ABANDONED_NOTICE = (
    "Devices not collected within {days} days of the ready notice may be disposed of or sold to recover "
    "repair and storage charges."
)

FIELDS = (
    "tolerance_percent",
    "tax_enabled",
    "tax_rate",
    "quote_validity_days",
    "verbal_approval_threshold",
    "abandoned_days",
)


def _plain(value: Any) -> Any:
    return str(value) if isinstance(value, Decimal) else value


def update_settings(request: HttpRequest | None, actor: User, changes: dict[str, Any]) -> ServiceSettings:
    require_action(actor, "services.settings.manage")
    with transaction.atomic():
        get_settings(create=True)
        row = ServiceSettings.objects.select_for_update().get(pk=1)
        before: dict[str, Any] = {}
        after: dict[str, Any] = {}
        for field, value in changes.items():
            old = getattr(row, field)
            if old != value:
                before[field], after[field] = _plain(old), _plain(value)
                setattr(row, field, value)
        if after:
            row.updated_by = actor
            row.save()
            record_event(
                "service_setting_changed",
                request=request,
                actor=actor,
                target_type="service_settings",
                target_ref="1",
                before=before,
                after=after,
            )
    return row

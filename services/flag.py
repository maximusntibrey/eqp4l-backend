"""The services feature flag and the settings row (BSV1.1).

`SERVICES_ENABLED` (environment, default off) hides the whole module: every services endpoint except the
settings read answers 404 `not_found`, exactly as if the module did not exist. Nothing else in the system
changes when it is off.
"""

from django.conf import settings
from django.utils import timezone
from rest_framework.permissions import BasePermission
from rest_framework.request import Request

from config.errors import ApiError
from services.models import ServiceSettings


def services_enabled() -> bool:
    return bool(settings.SERVICES_ENABLED)


class ServicesEnabled(BasePermission):
    """Permission class: 404 while the flag is off. Put it AFTER the login checks, so anonymous callers still
    get 401 and the flag state is not revealed to them."""

    def has_permission(self, request: Request, view: object) -> bool:
        if not services_enabled():
            raise ApiError(404, "not_found", "Not found.")
        return True


def get_settings(*, create: bool = False) -> ServiceSettings:
    """The one settings row. A read never writes: with no row yet it returns an unsaved one holding the
    defaults. Only a change (`create=True`) creates the row."""
    if create:
        row, _ = ServiceSettings.objects.get_or_create(pk=1)
        return row
    return ServiceSettings.objects.filter(pk=1).first() or ServiceSettings(pk=1, updated_at=timezone.now())


def service_permissions(action: str) -> list[type[BasePermission]]:
    """`action_permissions(action)` plus the feature flag, checked last (see `ServicesEnabled`)."""
    from roles.permissions import action_permissions

    return [*action_permissions(action), ServicesEnabled]

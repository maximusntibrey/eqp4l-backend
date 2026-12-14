"""Services endpoints. Every one except the settings read answers 404 while SERVICES_ENABLED is off."""

from typing import Any, cast

from drf_spectacular.utils import extend_schema
from rest_framework import generics
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.models import User
from config.errors import ApiError
from config.idempotency import idempotent
from inventory.views import ERROR, IDEMPOTENCY
from roles.permissions import action_permissions
from services.flag import get_settings, service_permissions, services_enabled
from services.serializers import ServiceSettingsSerializer, ServiceSettingsUpdateSerializer
from services.settings_service import update_settings


def settings_body() -> dict[str, Any]:
    row = get_settings()
    data = dict(ServiceSettingsSerializer(row).data)
    data["enabled"] = services_enabled()
    return data


class ServiceSettingsView(generics.GenericAPIView[Any]):
    """GET answers even while the module is off (it carries `enabled`); PATCH needs it on."""

    serializer_class = ServiceSettingsSerializer

    def get_permissions(self) -> list[BasePermission]:
        if self.request.method == "GET":
            perms = action_permissions("services.view")
        else:
            perms = service_permissions("services.settings.manage")
        return [p() for p in perms]

    @extend_schema(
        operation_id="serviceSettingsRetrieve",
        tags=["services"],
        responses={200: ServiceSettingsSerializer, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        return Response(settings_body())

    @extend_schema(
        operation_id="serviceSettingsUpdate",
        tags=["services"],
        request=ServiceSettingsUpdateSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: ServiceSettingsSerializer, 400: ERROR, 403: ERROR, 404: ERROR},
    )
    def patch(self, request: Request) -> Response:
        user = cast(User, request.user)
        serializer = ServiceSettingsUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        changes = dict(serializer.validated_data)
        if not changes:
            raise ApiError(
                400, "validation_error", "Send at least one setting to change.", "tolerance_percent"
            )

        def work() -> tuple[int, Any]:
            update_settings(request._request, user, changes)
            return 200, settings_body()

        return idempotent(request, work)

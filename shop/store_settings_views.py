"""Store settings endpoints (BST1.3): the global row and the per-branch pickup settings."""

import re
from typing import Any, cast

from drf_spectacular.utils import extend_schema
from rest_framework import generics, serializers
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.models import User
from accounts.serializers import ErrorSerializer
from config.errors import ApiError
from config.idempotency import idempotent
from inventory.views import IDEMPOTENCY
from roles.permissions import action_permissions
from shop import store_settings as rules
from shop.models import BranchStoreSettings, StoreSettings

ERROR = ErrorSerializer
CLOCK = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")


class StoreSettingsSerializer(serializers.ModelSerializer[StoreSettings]):
    class Meta:
        model = StoreSettings
        fields = [
            "unpaid_hold_minutes",
            "cash_requires_verified_account",
            "cash_max_open_orders",
            "cash_no_show_strike_limit",
            "contact_phone",
            "contact_email",
            "contact_address",
            "updated_at",
        ]
        read_only_fields = fields


class StoreSettingsUpdateSerializer(serializers.Serializer[object]):
    unpaid_hold_minutes = serializers.IntegerField(min_value=5, max_value=1440, required=False)
    cash_requires_verified_account = serializers.BooleanField(required=False)
    cash_max_open_orders = serializers.IntegerField(min_value=1, max_value=10, required=False)
    cash_no_show_strike_limit = serializers.IntegerField(min_value=1, max_value=20, required=False)
    contact_phone = serializers.CharField(max_length=30, required=False, allow_blank=True)
    contact_email = serializers.EmailField(max_length=254, required=False, allow_blank=True)
    contact_address = serializers.CharField(max_length=300, required=False, allow_blank=True)


class OpeningHoursEntrySerializer(serializers.Serializer[object]):
    day = serializers.IntegerField(min_value=0, max_value=6, help_text="0 Monday to 6 Sunday.")
    opens = serializers.RegexField(CLOCK, help_text="HH:MM, 24 hours, Africa/Accra.")
    closes = serializers.RegexField(CLOCK, help_text="HH:MM, later than `opens`.")

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs["closes"] <= attrs["opens"]:
            raise serializers.ValidationError({"closes": "Closing time must be after opening time."})
        return attrs


class BranchStoreSettingsSerializer(serializers.Serializer[object]):
    location_id = serializers.IntegerField()
    location_name = serializers.CharField()
    pickup_enabled = serializers.BooleanField()
    opening_hours = OpeningHoursEntrySerializer(many=True)
    address = serializers.CharField(allow_blank=True)
    phone = serializers.CharField(allow_blank=True)
    map_url = serializers.CharField(allow_blank=True)
    updated_at = serializers.DateTimeField(allow_null=True)


class BranchStoreSettingsUpdateSerializer(serializers.Serializer[object]):
    pickup_enabled = serializers.BooleanField(required=False)
    opening_hours = OpeningHoursEntrySerializer(many=True, required=False)
    address = serializers.CharField(max_length=300, required=False, allow_blank=True)
    phone = serializers.CharField(max_length=30, required=False, allow_blank=True)
    map_url = serializers.CharField(max_length=300, required=False, allow_blank=True)

    def validate_phone(self, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"\+?[0-9][0-9 ()-]{5,28}", value):
            raise serializers.ValidationError("Use digits, spaces and an optional leading +.")
        return value

    def validate_map_url(self, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"https://[^\s\\\x00-\x1f\x7f/]+[^\s\\\x00-\x1f\x7f]*", value):
            raise serializers.ValidationError("Use an https:// address.")
        return value

    def validate_opening_hours(self, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        days = [h["day"] for h in value]
        if len(days) != len(set(days)):
            raise serializers.ValidationError("Each day may appear once.")
        return [
            {"day": h["day"], "opens": h["opens"], "closes": h["closes"]}
            for h in sorted(value, key=lambda h: h["day"])
        ]


def branch_body(location: Any, row: BranchStoreSettings | None) -> dict[str, Any]:
    return dict(BranchStoreSettingsSerializer(rules.branch_row(location, row)).data)


class StoreSettingsView(generics.GenericAPIView[Any]):
    permission_classes = action_permissions("shop.settings.manage")
    serializer_class = StoreSettingsSerializer

    @extend_schema(
        operation_id="storeSettingsRetrieve",
        tags=["store"],
        responses={200: StoreSettingsSerializer, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        return Response(StoreSettingsSerializer(rules.get_global()).data)

    @extend_schema(
        operation_id="storeSettingsUpdate",
        tags=["store"],
        request=StoreSettingsUpdateSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: StoreSettingsSerializer, 400: ERROR, 403: ERROR},
    )
    def patch(self, request: Request) -> Response:
        user = cast(User, request.user)
        serializer = StoreSettingsUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        changes = dict(serializer.validated_data)
        if not changes:
            raise ApiError(
                400, "validation_error", "Send at least one setting to change.", "unpaid_hold_minutes"
            )

        def work() -> tuple[int, Any]:
            return 200, dict(
                StoreSettingsSerializer(rules.update_global(request._request, user, changes)).data
            )

        return idempotent(request, work)


class BranchStoreSettingsListView(generics.GenericAPIView[Any]):
    permission_classes = action_permissions("shop.settings.manage")
    serializer_class = BranchStoreSettingsSerializer
    filter_backends = ()

    @extend_schema(
        operation_id="branchStoreSettingsList",
        tags=["store"],
        responses={200: BranchStoreSettingsSerializer(many=True), 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        page = self.paginate_queryset(rules.branch_queryset()) or []
        rows = {r.location_id: r for r in BranchStoreSettings.objects.filter(location__in=page)}
        return self.get_paginated_response([branch_body(loc, rows.get(loc.pk)) for loc in page])


class BranchStoreSettingsDetailView(generics.GenericAPIView[Any]):
    permission_classes = action_permissions("shop.settings.manage")
    serializer_class = BranchStoreSettingsSerializer

    @extend_schema(
        operation_id="branchStoreSettingsRetrieve",
        tags=["store"],
        responses={200: BranchStoreSettingsSerializer, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, location_id: int) -> Response:
        location = rules.find_branch(location_id)
        row = BranchStoreSettings.objects.filter(location=location).first()
        return Response(branch_body(location, row))

    @extend_schema(
        operation_id="branchStoreSettingsUpdate",
        tags=["store"],
        request=BranchStoreSettingsUpdateSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: BranchStoreSettingsSerializer, 400: ERROR, 403: ERROR, 404: ERROR},
    )
    def patch(self, request: Request, location_id: int) -> Response:
        user = cast(User, request.user)
        serializer = BranchStoreSettingsUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        changes = dict(serializer.validated_data)
        if not changes:
            raise ApiError(
                400,
                "validation_error",
                "Send pickup_enabled, opening_hours, address, phone or map_url.",
                "pickup_enabled",
            )

        def work() -> tuple[int, Any]:
            row = rules.update_branch(request._request, user, location_id, changes)
            return 200, branch_body(row.location, row)

        return idempotent(request, work)

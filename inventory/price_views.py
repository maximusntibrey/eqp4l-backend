"""Branch price override endpoints (B12.9; CR6). Read and write: SA and WA only (matrix M2, M4).

Every write goes through `inventory.pricing`, which re-checks `prices.manage` server-side.
"""

from decimal import Decimal
from typing import Any, cast

from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from config.idempotency import idempotent
from inventory import pricing
from inventory.models import BranchPrice, Item
from inventory.views import ERROR, IDEMPOTENCY, WRITE_ERRORS
from roles.permissions import action_permissions


class BranchOverrideSerializer(serializers.ModelSerializer[BranchPrice]):
    branch_id = serializers.IntegerField(source="location_id", read_only=True)
    branch_name = serializers.CharField(source="location.name", read_only=True)
    min_price = serializers.SerializerMethodField()
    max_price = serializers.SerializerMethodField()

    class Meta:
        model = BranchPrice
        fields = ["branch_id", "branch_name", "min_price", "max_price", "reason", "updated_at"]

    def get_min_price(self, obj: BranchPrice) -> str:
        return pricing.money(obj.min_price)

    def get_max_price(self, obj: BranchPrice) -> str:
        return pricing.money(obj.max_price)


class BranchOverrideWriteSerializer(serializers.Serializer[object]):
    branch_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=100)
    min_price = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    max_price = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)
    reason = serializers.CharField(max_length=pricing.REASON_MAX, allow_blank=True)


class BranchOverrideListView(APIView):
    """GET lists an item's overrides; PUT gives the chosen branches their own range (all or nothing)."""

    def get_permissions(self) -> list[BasePermission]:
        action = "prices.view_all_ranges" if self.request.method == "GET" else "prices.manage"
        return [p() for p in action_permissions(action)]

    @extend_schema(
        operation_id="itemPriceOverridesList",
        tags=["items"],
        responses={200: BranchOverrideSerializer(many=True), 401: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        item = get_object_or_404(Item, pk=id)
        return Response(BranchOverrideSerializer(pricing.list_overrides(item.pk), many=True).data)

    @extend_schema(
        operation_id="itemPriceOverridesSet",
        tags=["items"],
        parameters=[IDEMPOTENCY],
        request=BranchOverrideWriteSerializer,
        responses={200: BranchOverrideSerializer(many=True), **WRITE_ERRORS},
    )
    def put(self, request: Request, id: int) -> Response:
        data = BranchOverrideWriteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        body = data.validated_data
        low: Decimal | None = body.get("min_price")
        high: Decimal | None = body.get("max_price")

        def work() -> tuple[int, Any]:
            rows = pricing.set_branch_overrides(
                request._request, cast(User, request.user), id, body["branch_ids"], low, high, body["reason"]
            )
            fresh = BranchPrice.objects.filter(pk__in=[r.pk for r in rows]).select_related("location")
            return 200, BranchOverrideSerializer(fresh.order_by("location__name"), many=True).data

        return idempotent(request, work)


class BranchOverrideDetailView(APIView):
    permission_classes = action_permissions("prices.manage")

    @extend_schema(
        operation_id="itemPriceOverridesRemove",
        tags=["items"],
        parameters=[
            IDEMPOTENCY,
            OpenApiParameter("reason", OpenApiTypes.STR, OpenApiParameter.QUERY, required=False),
        ],
        responses={204: None, **WRITE_ERRORS},
    )
    def delete(self, request: Request, id: int, branch_id: int) -> Response:
        reason = request.query_params.get("reason", "")

        def work() -> tuple[int, Any]:
            pricing.remove_branch_override(request._request, cast(User, request.user), id, branch_id, reason)
            return 204, {}

        return idempotent(request, work)

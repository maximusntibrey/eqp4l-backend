"""Branch price override endpoints (B12.9; CR6). Read and write: SA and WA only (matrix M2, M4).

Every write goes through `inventory.pricing`, which re-checks `prices.manage` server-side.
"""

from decimal import Decimal
from typing import Any, cast

from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics, serializers
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from config.idempotency import idempotent
from inventory import pricing
from inventory.item_search import text_search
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


# ---- bulk minimum and the report of items without one (B14.20; CR8) --------------------------------------


class BulkMinimumLineSerializer(serializers.Serializer[object]):
    item_id = serializers.IntegerField(min_value=1)
    min_price = serializers.DecimalField(max_digits=12, decimal_places=2)


class BulkMinimumSerializer(serializers.Serializer[object]):
    lines = BulkMinimumLineSerializer(many=True, allow_empty=False, max_length=pricing.MAX_BULK_LINES)  # type: ignore[call-arg]
    reason = serializers.CharField(max_length=pricing.REASON_MAX, required=False, allow_blank=True)


class BulkMinimumResultLineSerializer(serializers.Serializer[object]):
    item_id = serializers.IntegerField()
    sku = serializers.CharField()
    old_min_price = serializers.CharField(allow_null=True)
    min_price = serializers.CharField()


class BulkMinimumResultSerializer(serializers.Serializer[object]):
    requested = serializers.IntegerField()
    changed = serializers.IntegerField()
    items = BulkMinimumResultLineSerializer(many=True)


class BulkMinimumView(APIView):
    """POST sets many base minimums at once, all or nothing, audited per item (SA, WA: `prices.manage`)."""

    permission_classes = action_permissions("prices.manage")

    @extend_schema(
        operation_id="itemsBulkMinimum",
        tags=["items"],
        parameters=[IDEMPOTENCY],
        request=BulkMinimumSerializer,
        responses={200: BulkMinimumResultSerializer, **WRITE_ERRORS},
    )
    def post(self, request: Request) -> Response:
        data = BulkMinimumSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        body = data.validated_data

        def work() -> tuple[int, Any]:
            done = pricing.set_base_minimums(
                request._request, cast(User, request.user), body["lines"], body.get("reason", "")
            )
            return 200, {
                "requested": len(body["lines"]),
                "changed": len(done),
                "items": [
                    {
                        "item_id": item.pk,
                        "sku": item.sku,
                        "old_min_price": None if old is None else pricing.money(old),
                        "min_price": pricing.money(new),
                    }
                    for item, old, new in done
                ],
            }

        return idempotent(request, work)


class MissingMinimumSerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    sku = serializers.CharField()
    name = serializers.CharField()
    category_id = serializers.IntegerField()
    status = serializers.CharField()
    max_price = serializers.SerializerMethodField()
    problem = serializers.SerializerMethodField()

    def get_max_price(self, obj: Item) -> str | None:
        price = getattr(obj, "price", None)
        return None if price is None else pricing.money(price.max_price)

    def get_problem(self, obj: Item) -> str:
        return "no_price" if getattr(obj, "price", None) is None else "no_minimum"


class MissingMinimumQuerySerializer(serializers.Serializer[object]):
    category_id = serializers.IntegerField(required=False, min_value=1)
    q = serializers.CharField(required=False, allow_blank=True)


class MissingMinimumListView(generics.GenericAPIView[Item]):
    """The go-live checklist report: every item that cannot be sold for want of a minimum (SA, WA)."""

    filter_backends = ()
    serializer_class = MissingMinimumSerializer  # type: ignore[assignment]
    permission_classes = action_permissions("prices.manage")

    @extend_schema(
        operation_id="itemsMissingMinimum",
        tags=["items"],
        parameters=[MissingMinimumQuerySerializer],
        responses={200: MissingMinimumSerializer(many=True), 400: ERROR, 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        query = MissingMinimumQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        qs = pricing.items_needing_minimum()
        if "category_id" in query.validated_data:
            qs = qs.filter(category_id=query.validated_data["category_id"])
        if query.validated_data.get("q"):
            qs = text_search(qs, query.validated_data["q"])
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

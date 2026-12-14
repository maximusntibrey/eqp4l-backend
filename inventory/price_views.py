"""Branch price override endpoints (B12.9; CR6). Read and write: SA and WA only (matrix M2, M4).

Every write goes through `inventory.pricing`, which re-checks `prices.manage` server-side.
"""

from decimal import Decimal
from typing import Any, cast

from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_field
from rest_framework import generics, serializers
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from config.idempotency import idempotent
from inventory import price_requests, pricing
from inventory.item_search import text_search
from inventory.models import BranchPrice, Item, PriceChangeRequest, PriceRequestStatus, PriceWindow
from inventory.views import ERROR, IDEMPOTENCY, WRITE_ERRORS
from roles import constants as c
from roles.permissions import action_permissions
from roles.services import active_role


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


# ---- effective-dated promotions (B15.8; CR6) ---------------------------------------------------------------


WINDOW_STATUS_CHOICES = ["scheduled", "running", "ended", "cancelled"]


class PriceWindowSerializer(serializers.ModelSerializer[PriceWindow]):
    branch_id = serializers.IntegerField(source="location_id", allow_null=True, read_only=True)
    branch_name = serializers.SerializerMethodField()
    min_price = serializers.SerializerMethodField()
    max_price = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()

    class Meta:
        model = PriceWindow
        fields = [
            "id",
            "branch_id",
            "branch_name",
            "min_price",
            "max_price",
            "starts_on",
            "ends_on",
            "reason",
            "status",
            "created_at",
        ]

    def get_min_price(self, obj: PriceWindow) -> str:
        return pricing.money(obj.min_price)

    def get_max_price(self, obj: PriceWindow) -> str:
        return pricing.money(obj.max_price)

    def get_branch_name(self, obj: PriceWindow) -> str | None:
        return obj.location.name if obj.location else None

    @extend_schema_field(serializers.ChoiceField(choices=WINDOW_STATUS_CHOICES))
    def get_status(self, obj: PriceWindow) -> str:
        today = pricing.accra_today()
        if obj.cancelled_at is not None:
            return "cancelled"
        if obj.ends_on < today:
            return "ended"
        return "scheduled" if obj.starts_on > today else "running"


class PriceWindowWriteSerializer(serializers.Serializer[object]):
    branch_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    min_price = serializers.DecimalField(max_digits=12, decimal_places=2)
    max_price = serializers.DecimalField(max_digits=12, decimal_places=2)
    starts_on = serializers.DateField()
    ends_on = serializers.DateField()
    reason = serializers.CharField(max_length=pricing.REASON_MAX, allow_blank=True)


class PriceWindowListView(APIView):
    """GET lists an item's promotions (SA, WA); POST adds one for a branch or every branch."""

    def get_permissions(self) -> list[BasePermission]:
        action = "prices.view_all_ranges" if self.request.method == "GET" else "prices.manage"
        return [p() for p in action_permissions(action)]

    @extend_schema(
        operation_id="itemPriceWindowsList",
        tags=["items"],
        responses={200: PriceWindowSerializer(many=True), 401: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        item = get_object_or_404(Item, pk=id)
        return Response(PriceWindowSerializer(pricing.list_windows(item.pk), many=True).data)

    @extend_schema(
        operation_id="itemPriceWindowsCreate",
        tags=["items"],
        parameters=[IDEMPOTENCY],
        request=PriceWindowWriteSerializer,
        responses={201: PriceWindowSerializer, **WRITE_ERRORS},
    )
    def post(self, request: Request, id: int) -> Response:
        data = PriceWindowWriteSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        body = data.validated_data

        def work() -> tuple[int, Any]:
            row = pricing.create_window(
                request._request,
                cast(User, request.user),
                id,
                branch_id=body.get("branch_id"),
                min_price=body["min_price"],
                max_price=body["max_price"],
                starts_on=body["starts_on"],
                ends_on=body["ends_on"],
                reason=body["reason"],
            )
            return 201, PriceWindowSerializer(
                PriceWindow.objects.select_related("location").get(pk=row.pk)
            ).data

        return idempotent(request, work)


class PriceWindowDetailView(APIView):
    permission_classes = action_permissions("prices.manage")

    @extend_schema(
        operation_id="itemPriceWindowsCancel",
        tags=["items"],
        parameters=[IDEMPOTENCY],
        responses={200: PriceWindowSerializer, **WRITE_ERRORS},
    )
    def delete(self, request: Request, id: int, window_id: int) -> Response:
        def work() -> tuple[int, Any]:
            row = pricing.cancel_window(request._request, cast(User, request.user), id, window_id)
            return 200, PriceWindowSerializer(
                PriceWindow.objects.select_related("location").get(pk=row.pk)
            ).data

        return idempotent(request, work)


# ---- branch price change requests (B15.7; CR6b) -------------------------------------------------------


class PriceRequestSerializer(serializers.ModelSerializer[PriceChangeRequest]):
    item_id = serializers.IntegerField(read_only=True)
    sku = serializers.CharField(source="item.sku", read_only=True)
    item_name = serializers.CharField(source="item.name", read_only=True)
    branch_id = serializers.IntegerField(source="location_id", read_only=True)
    branch_name = serializers.CharField(source="location.name", read_only=True)
    proposed_max = serializers.SerializerMethodField()
    proposed_min = serializers.SerializerMethodField()
    requested_by = serializers.CharField(source="requested_by.login_id", read_only=True)
    decided_by = serializers.SerializerMethodField()

    class Meta:
        model = PriceChangeRequest
        fields = [
            "id",
            "item_id",
            "sku",
            "item_name",
            "branch_id",
            "branch_name",
            "proposed_max",
            "proposed_min",
            "reason",
            "status",
            "requested_by",
            "requested_at",
            "decided_by",
            "decided_at",
            "decision_reason",
        ]

    def get_proposed_max(self, obj: PriceChangeRequest) -> str:
        return pricing.money(obj.proposed_max)

    def get_proposed_min(self, obj: PriceChangeRequest) -> str | None:
        return pricing.money(obj.proposed_min) if obj.proposed_min is not None else None

    def get_decided_by(self, obj: PriceChangeRequest) -> str | None:
        return obj.decided_by.login_id if obj.decided_by else None


class PriceRequestCreateSerializer(serializers.Serializer[object]):
    item_id = serializers.IntegerField(min_value=1)
    proposed_max = serializers.DecimalField(max_digits=12, decimal_places=2)
    proposed_min = serializers.DecimalField(max_digits=12, decimal_places=2, required=False, allow_null=True)
    reason = serializers.CharField(max_length=pricing.REASON_MAX, allow_blank=True)


class PriceRequestRejectSerializer(serializers.Serializer[object]):
    reason = serializers.CharField(max_length=pricing.REASON_MAX, allow_blank=True)


class PriceRequestQuerySerializer(serializers.Serializer[object]):
    status = serializers.ChoiceField(choices=PriceRequestStatus.choices, required=False)
    branch_id = serializers.IntegerField(required=False, min_value=1)
    item_id = serializers.IntegerField(required=False, min_value=1)


def _request_qs(request: Request) -> Any:
    qs = PriceChangeRequest.objects.select_related("item", "location", "requested_by", "decided_by")
    user = cast(User, request.user)
    if active_role(user) == c.BRANCH_ADMIN:
        qs = qs.filter(
            location_id=user.permanent_location_id or 0
        )  # a Branch Admin reads the own branch only
    return qs


def _fresh(row: PriceChangeRequest) -> Any:
    return PriceRequestSerializer(
        PriceChangeRequest.objects.select_related("item", "location", "requested_by", "decided_by").get(
            pk=row.pk
        )
    ).data


class PriceRequestListCreateView(generics.GenericAPIView[PriceChangeRequest]):
    filter_backends = ()
    serializer_class = PriceRequestSerializer

    def get_permissions(self) -> list[BasePermission]:
        action = "price_requests.view" if self.request.method == "GET" else "price_requests.submit"
        return [p() for p in action_permissions(action)]

    @extend_schema(
        operation_id="priceRequestsList",
        tags=["price-requests"],
        parameters=[PriceRequestQuerySerializer],
        responses={200: PriceRequestSerializer(many=True), 400: ERROR, 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        query = PriceRequestQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        qs = _request_qs(request)
        for field, lookup in (("status", "status"), ("branch_id", "location_id"), ("item_id", "item_id")):
            if field in query.validated_data:
                qs = qs.filter(**{lookup: query.validated_data[field]})
        page = self.paginate_queryset(qs.order_by("-requested_at", "-id"))
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    @extend_schema(
        operation_id="priceRequestsCreate",
        tags=["price-requests"],
        parameters=[IDEMPOTENCY],
        request=PriceRequestCreateSerializer,
        responses={201: PriceRequestSerializer, **WRITE_ERRORS},
    )
    def post(self, request: Request) -> Response:
        data = PriceRequestCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        body = data.validated_data

        def work() -> tuple[int, Any]:
            row = price_requests.submit(
                request._request,
                cast(User, request.user),
                body["item_id"],
                body["proposed_max"],
                body.get("proposed_min"),
                body["reason"],
            )
            return 201, _fresh(row)

        return idempotent(request, work)


class PriceRequestActionView(APIView):
    """withdraw (Branch Admin), approve and reject (SA, WA) one request."""

    permission_classes: list[Any] = []
    action = ""

    def get_permissions(self) -> list[BasePermission]:
        needed = "price_requests.submit" if self.action == "withdraw" else "price_requests.decide"
        return [p() for p in action_permissions(needed)]

    def run(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)

        def work() -> tuple[int, Any]:
            if self.action == "withdraw":
                row = price_requests.withdraw(request._request, user, id)
            elif self.action == "approve":
                row = price_requests.approve(request._request, user, id)
            else:
                body = PriceRequestRejectSerializer(data=request.data)
                body.is_valid(raise_exception=True)
                row = price_requests.reject(request._request, user, id, body.validated_data["reason"])
            return 200, _fresh(row)

        return idempotent(request, work)


class PriceRequestWithdrawView(PriceRequestActionView):
    action = "withdraw"

    @extend_schema(
        operation_id="priceRequestsWithdraw",
        tags=["price-requests"],
        parameters=[IDEMPOTENCY],
        request=None,
        responses={200: PriceRequestSerializer, **WRITE_ERRORS},
    )
    def post(self, request: Request, id: int) -> Response:
        return self.run(request, id)


class PriceRequestApproveView(PriceRequestActionView):
    action = "approve"

    @extend_schema(
        operation_id="priceRequestsApprove",
        tags=["price-requests"],
        parameters=[IDEMPOTENCY],
        request=None,
        responses={200: PriceRequestSerializer, **WRITE_ERRORS},
    )
    def post(self, request: Request, id: int) -> Response:
        return self.run(request, id)


class PriceRequestRejectView(PriceRequestActionView):
    action = "reject"

    @extend_schema(
        operation_id="priceRequestsReject",
        tags=["price-requests"],
        parameters=[IDEMPOTENCY],
        request=PriceRequestRejectSerializer,
        responses={200: PriceRequestSerializer, **WRITE_ERRORS},
    )
    def post(self, request: Request, id: int) -> Response:
        return self.run(request, id)

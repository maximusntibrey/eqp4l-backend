"""Goods receipt API (B5.1; PERMISSION_TABLE rows 25 and 27).

Write: SA and WA (own warehouse). Read: SA all, WA own warehouse only (out of scope is 404), the central
warehouse user every warehouse, read-only. BA and FS never.
"""

from typing import Any, cast

from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, extend_schema_field
from rest_framework import generics, serializers
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.serializers import ErrorSerializer
from branches.models import LocationKind
from config.idempotency import idempotent, operation_id_for
from inventory.models import Item
from inventory.serializers import ListColumnSerializer, list_columns
from inventory.services import money
from inventory.views import ATTRIBUTE_FILTER
from roles import constants as c
from roles.permissions import action_permissions, has_action
from roles.services import active_role
from warehouse import services, summary
from warehouse.models import (
    AdjustmentReason,
    GoodsReceipt,
    GoodsReceiptLine,
    StockAdjustment,
    StockAdjustmentLine,
)

ERROR = OpenApiResponse(ErrorSerializer)
IDEMPOTENCY = OpenApiParameter("Idempotency-Key", OpenApiTypes.UUID, OpenApiParameter.HEADER, required=True)


class ReceiptLineWriteSerializer(serializers.Serializer[object]):
    item_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=1_000_000)
    unit_cost = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0)


class GoodsReceiptCreateSerializer(serializers.Serializer[object]):
    warehouse_id = serializers.IntegerField(min_value=1, required=False)  # only with several warehouses
    supplier_name = serializers.CharField(max_length=200)  # trimmed and non-blank by default
    notes = serializers.CharField(max_length=1000, required=False, allow_blank=True)
    lines = ReceiptLineWriteSerializer(many=True, allow_empty=False)


class ReceiptLineSerializer(serializers.ModelSerializer[GoodsReceiptLine]):
    sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")
    unit_cost = serializers.SerializerMethodField()

    class Meta:
        model = GoodsReceiptLine
        fields = ["id", "item_id", "sku", "item_name", "quantity", "unit_cost"]

    def get_unit_cost(self, obj: GoodsReceiptLine) -> str | None:
        return money(obj.unit_cost)

    def to_representation(self, instance: GoodsReceiptLine) -> Any:
        data = super().to_representation(instance)
        request = self.context.get("request")  # no request: the writer's own create response (SA, WA)
        if request is not None and not has_action(request.user, "items.view_cost"):
            data.pop("unit_cost")  # cost is SA and WA only (central warehouse reads without it)
        return data


class GoodsReceiptSerializer(serializers.ModelSerializer[GoodsReceipt]):
    location_id = serializers.IntegerField()
    received_by = serializers.CharField(source="received_by.login_id")
    lines = ReceiptLineSerializer(many=True)

    class Meta:
        model = GoodsReceipt
        fields = [
            "id",
            "reference",
            "location_id",
            "supplier_name",
            "notes",
            "lines",
            "received_at",
            "received_by",
        ]


class ReceiptQuerySerializer(serializers.Serializer[object]):
    supplier_name = serializers.CharField(required=False, allow_blank=True)


def _queryset() -> Any:
    return GoodsReceipt.objects.select_related("received_by").prefetch_related("lines__item")


def _scoped(user: User) -> Any:
    role = active_role(user)
    if role == c.SUPER_ADMIN:
        return _queryset()
    if role == c.CENTRAL_WAREHOUSE:
        return _queryset().filter(location__kind=LocationKind.WAREHOUSE)
    if user.permanent_location_id is None:
        return _queryset().none()
    return _queryset().filter(location_id=user.permanent_location_id)


class GoodsReceiptListCreateView(generics.GenericAPIView[GoodsReceipt]):
    filter_backends = ()
    serializer_class = GoodsReceiptSerializer

    def get_permissions(self) -> list[BasePermission]:
        action = "goods_receipts.view" if self.request.method == "GET" else "goods_receipts.manage"
        return [p() for p in action_permissions(action)]

    @extend_schema(
        operation_id="goodsReceiptsList",
        tags=["goods-receipts"],
        parameters=[ReceiptQuerySerializer],
        responses={200: GoodsReceiptSerializer(many=True), 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        query = ReceiptQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        qs = _scoped(cast(User, request.user)).order_by("-id")
        if name := query.validated_data.get("supplier_name", "").strip():
            qs = qs.filter(supplier_name__icontains=name)
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    @extend_schema(
        operation_id="goodsReceiptsCreate",
        tags=["goods-receipts"],
        parameters=[IDEMPOTENCY],
        request=GoodsReceiptCreateSerializer,
        responses={201: GoodsReceiptSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        data = GoodsReceiptCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)

        def work() -> tuple[int, dict[str, Any]]:
            receipt = services.create_receipt(
                request._request, cast(User, request.user), data.validated_data, operation_id
            )
            # the request context hides the unit cost from a writer without items.view_cost (central)
            shown = GoodsReceiptSerializer(_queryset().get(pk=receipt.pk), context={"request": request})
            return 201, dict(shown.data)

        return idempotent(request, work)


class GoodsReceiptDetailView(APIView):
    permission_classes = action_permissions("goods_receipts.view")

    @extend_schema(
        operation_id="goodsReceiptsRead",
        tags=["goods-receipts"],
        parameters=[OpenApiParameter("id", OpenApiTypes.INT, OpenApiParameter.PATH)],
        responses={200: GoodsReceiptSerializer, 401: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        return Response(
            GoodsReceiptSerializer(
                get_object_or_404(_scoped(cast(User, request.user)), pk=id), context={"request": request}
            ).data
        )


# ---- stock adjustments (B13.11; matrix M8) ---------------------------------------------------------------


class AdjustmentLineWriteSerializer(serializers.Serializer[object]):
    item_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(
        min_value=1, max_value=1_000_000, required=False
    )  # damage, loss, found
    counted_quantity = serializers.IntegerField(min_value=0, max_value=1_000_000, required=False)  # count


# a reversal is only ever posted by an approved branch request (B16.1)
CREATE_REASONS = [(v, lbl) for v, lbl in AdjustmentReason.choices if v != AdjustmentReason.REVERSAL]


class AdjustmentCreateSerializer(serializers.Serializer[object]):
    warehouse_id = serializers.IntegerField(min_value=1, required=False)  # only with several warehouses
    reason_type = serializers.ChoiceField(choices=CREATE_REASONS)  # no reversal here (B16.1)
    reason = serializers.CharField(max_length=services.REASON_MAX)  # trimmed and non-blank by default
    lines = AdjustmentLineWriteSerializer(many=True, allow_empty=False, max_length=200)  # type: ignore[call-arg]


class AdjustmentLineSerializer(serializers.ModelSerializer[StockAdjustmentLine]):
    sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")

    class Meta:
        model = StockAdjustmentLine
        fields = ["id", "item_id", "sku", "item_name", "quantity_delta", "counted_quantity", "on_hand_after"]


class AdjustmentSerializer(serializers.ModelSerializer[StockAdjustment]):
    location_id = serializers.IntegerField()
    reverses_id = serializers.IntegerField(allow_null=True)
    created_by = serializers.CharField(source="created_by.login_id")
    lines = AdjustmentLineSerializer(many=True)

    class Meta:
        model = StockAdjustment
        fields = [
            "id",
            "reference",
            "location_id",
            "reason_type",
            "reason",
            "reverses_id",
            "lines",
            "created_by",
            "created_at",
        ]


def _adjustments(user: User) -> Any:
    qs = StockAdjustment.objects.select_related("created_by").prefetch_related("lines__item")
    role = active_role(user)
    if role == c.SUPER_ADMIN:
        return qs
    if role == c.CENTRAL_WAREHOUSE:
        return qs.filter(location__kind=LocationKind.WAREHOUSE)
    if user.permanent_location_id is None:
        return qs.none()
    return qs.filter(location_id=user.permanent_location_id)


class AdjustmentListCreateView(generics.GenericAPIView[StockAdjustment]):
    filter_backends = ()
    serializer_class = AdjustmentSerializer
    permission_classes = action_permissions("warehouse.adjust")  # SA, WA, central (M8); BA and FS 403

    @extend_schema(
        operation_id="stockAdjustmentsList",
        tags=["warehouse"],
        responses={200: AdjustmentSerializer(many=True), 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        page = self.paginate_queryset(_adjustments(cast(User, request.user)).order_by("-id"))
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    @extend_schema(
        operation_id="stockAdjustmentsCreate",
        tags=["warehouse"],
        parameters=[IDEMPOTENCY],
        request=AdjustmentCreateSerializer,
        responses={201: AdjustmentSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        data = AdjustmentCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)

        def work() -> tuple[int, dict[str, Any]]:
            row = services.adjust_stock(
                request._request, cast(User, request.user), data.validated_data, operation_id
            )
            fresh = _adjustments(cast(User, request.user)).get(pk=row.pk)
            return 201, dict(AdjustmentSerializer(fresh).data)

        return idempotent(request, work)


class AdjustmentDetailView(APIView):
    permission_classes = action_permissions("warehouse.adjust")

    @extend_schema(
        operation_id="stockAdjustmentsRead",
        tags=["warehouse"],
        parameters=[OpenApiParameter("id", OpenApiTypes.INT, OpenApiParameter.PATH)],
        responses={200: AdjustmentSerializer, 401: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        row = get_object_or_404(_adjustments(cast(User, request.user)), pk=id)  # out of scope is 404
        return Response(AdjustmentSerializer(row).data)


# ---- the warehouse summary per item (B13.14; matrix M6) ---------------------------------------------


class SummaryAssignmentSerializer(serializers.Serializer[object]):
    branch_id = serializers.IntegerField()
    branch_name = serializers.CharField()
    quantity = serializers.IntegerField(help_text="On hand at the branch.")
    available = serializers.IntegerField(help_text="On hand minus reserved at the branch.")
    in_transit = serializers.IntegerField(help_text="Open dispatch lines from the warehouse to the branch.")


class WarehouseSummaryRowSerializer(serializers.Serializer[object]):
    item_id = serializers.IntegerField()
    sku = serializers.CharField()
    name = serializers.CharField()
    category_id = serializers.IntegerField()
    status = serializers.CharField()
    total = serializers.IntegerField(allow_null=True)
    unassigned = serializers.IntegerField(allow_null=True)
    in_transit = serializers.IntegerField()
    on_hold = serializers.IntegerField(allow_null=True)
    assigned = serializers.IntegerField()
    assignments = SummaryAssignmentSerializer(many=True)
    low_stock = serializers.BooleanField()
    zero_stock = serializers.BooleanField()
    list_columns = serializers.SerializerMethodField()

    @extend_schema_field(ListColumnSerializer(many=True))
    def get_list_columns(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        return list_columns(row["item"], self.context)


class WarehouseSummaryQuerySerializer(serializers.Serializer[object]):
    q = serializers.CharField(required=False, allow_blank=True)
    category_id = serializers.IntegerField(required=False, min_value=1)
    status = serializers.ChoiceField(choices=["draft", "active"], required=False)
    flag = serializers.ChoiceField(choices=["low", "zero"], required=False)
    warehouse_id = serializers.IntegerField(required=False, min_value=1)


class WarehouseSummaryView(generics.GenericAPIView[Item]):
    """GET /warehouse/summary/: one row per item with total, unassigned, in transit and assigned (M6)."""

    filter_backends = ()
    serializer_class = WarehouseSummaryRowSerializer  # type: ignore[assignment]
    permission_classes = action_permissions("warehouse.view")  # SA, WA, central; BA own branch; FS 403

    @extend_schema(
        operation_id="warehouseSummary",
        tags=["warehouse"],
        parameters=[WarehouseSummaryQuerySerializer, ATTRIBUTE_FILTER],
        responses={200: WarehouseSummaryRowSerializer(many=True), 400: ERROR, 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        query = WarehouseSummaryQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        qs, scope = summary.summary_queryset(request, query.validated_data, request.query_params)
        page = self.paginate_queryset(qs)
        rows = summary.rows_for(list(page or []), scope)
        context = {**self.get_serializer_context()}
        return self.get_paginated_response(
            WarehouseSummaryRowSerializer(rows, many=True, context=context).data
        )

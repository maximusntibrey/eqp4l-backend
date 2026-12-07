"""Sales API (B6.1, B6.2, B6.5; PERMISSION_TABLE rows 36, 38, 39).

Plain sale payloads never carry cost. The cost snapshot (4 dp in the DB) is shown at 2 dp only by the
Super Admin-only `/costed-sales/` operations (table row 48, OQ-31).
"""

from datetime import date, datetime, time, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, extend_schema_field
from rest_framework import generics, serializers
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.serializers import BranchSerializer, ErrorSerializer
from audit.services import record_event
from config.errors import ApiError
from config.idempotency import idempotent, operation_id_for
from inventory.services import money
from inventory.stock_views import visible_location
from reports.files import IgnoreAcceptNegotiation, file_response
from reports.render import receipt_pdf
from roles import constants as c
from roles.permissions import action_permissions
from roles.services import active_role
from sales import services
from sales.models import Receipt, ReceiptKind, Sale, SaleCancellation, SaleLine, SaleStatus
from sales.receipts import with_staff_name

ERROR = OpenApiResponse(ErrorSerializer)
IDEMPOTENCY = OpenApiParameter("Idempotency-Key", OpenApiTypes.UUID, OpenApiParameter.HEADER, required=True)
ACCRA = ZoneInfo("Africa/Accra")
PAYMENT_CODES = ["cash", "mobile_money", "card"]


class SaleLineWriteSerializer(serializers.Serializer[object]):
    item_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=1_000_000)
    # B13.7: the actual price per unit, GHS 2 dp; default the branch's effective maximum. Range checked in
    # the service.
    unit_price = serializers.DecimalField(max_digits=12, decimal_places=2, required=False)


class SaleCustomerWriteSerializer(serializers.Serializer[object]):
    """B13.9: who bought. The phone is the identity (normalised on the server); the email is optional.

    Content is checked in `customers.services.clean_customer`, so the field names in the error are exact
    (`customer.name`, `customer.phone`, `customer.email`)."""

    name = serializers.CharField(max_length=200, allow_blank=True, required=False)
    phone = serializers.CharField(max_length=40, allow_blank=True, required=False)
    email = serializers.CharField(max_length=254, allow_blank=True, required=False)
    consent_text = serializers.CharField(max_length=2000, allow_blank=True, required=False)


class SaleCreateSerializer(serializers.Serializer[object]):
    customer = SaleCustomerWriteSerializer(required=False)  # required by the service, with a clear message
    payment_method = serializers.CharField(max_length=30)  # a configurable code, checked in the service
    lines = SaleLineWriteSerializer(many=True, allow_empty=False, max_length=200)  # type: ignore[call-arg]


class SaleCancelSerializer(serializers.Serializer[object]):
    reason = serializers.CharField(max_length=1000)  # trimmed and non-blank by default


class SaleLineSerializer(serializers.ModelSerializer[SaleLine]):
    sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")
    unit_price = serializers.SerializerMethodField()  # the actual price charged
    max_price = serializers.SerializerMethodField()  # the list price when sold (B13.8)
    discount = serializers.SerializerMethodField()  # per unit: max_price minus unit_price
    line_total = serializers.SerializerMethodField()

    class Meta:
        model = SaleLine
        fields = [
            "id",
            "item_id",
            "sku",
            "item_name",
            "quantity",
            "unit_price",
            "max_price",
            "discount",
            "line_total",
        ]

    def get_unit_price(self, obj: SaleLine) -> str | None:
        return money(obj.unit_price)

    def get_max_price(self, obj: SaleLine) -> str | None:
        return money(obj.max_price_snapshot)

    def get_discount(self, obj: SaleLine) -> str | None:
        return money(obj.discount)

    def get_line_total(self, obj: SaleLine) -> str | None:
        return money(obj.line_total)


class CostedSaleLineSerializer(SaleLineSerializer):
    unit_cost = serializers.SerializerMethodField()
    min_price = serializers.SerializerMethodField()  # B13.8: the minimum when sold, Super Admin only

    class Meta(SaleLineSerializer.Meta):
        fields = [*SaleLineSerializer.Meta.fields, "min_price", "unit_cost"]

    def get_min_price(self, obj: SaleLine) -> str | None:
        return money(obj.min_price_snapshot)

    def get_unit_cost(self, obj: SaleLine) -> str | None:
        return money(obj.unit_cost_snapshot)  # 4 dp in the DB, 2 dp in the API


class SaleCancellationSerializer(serializers.ModelSerializer[SaleCancellation]):
    cancelled_by = serializers.CharField(source="cancelled_by.login_id")

    class Meta:
        model = SaleCancellation
        fields = ["reason", "cancelled_by", "cancelled_role", "cancelled_at"]


class SaleCustomerSerializer(serializers.Serializer[object]):
    """The customer of a sale, shown to the roles that can view the sale (SA, BA, FS; matrix M22)."""

    id = serializers.IntegerField()
    reference = serializers.CharField()
    name = serializers.CharField()
    phone = serializers.CharField()
    email = serializers.CharField(allow_blank=True)


class SaleSerializer(serializers.ModelSerializer[Sale]):
    customer = SaleCustomerSerializer(allow_null=True)
    location = BranchSerializer()
    staff = serializers.CharField(source="staff.login_id")
    staff_name = serializers.CharField(source="staff.full_name")
    payment_method = serializers.CharField(source="payment_method.code")
    status = serializers.ChoiceField(choices=SaleStatus.choices)
    total = serializers.SerializerMethodField()
    lines = SaleLineSerializer(many=True)
    cancellation = SaleCancellationSerializer(allow_null=True)
    receipt_number = serializers.SerializerMethodField()  # B14.11; null for sales before CR5
    credit_note_number = serializers.SerializerMethodField()  # B14.14; set once the sale is voided

    class Meta:
        model = Sale
        fields = [
            "id",
            "reference",
            "location",
            "staff",
            "staff_name",
            "status",
            "payment_method",
            "customer",
            "total",
            "sold_at",
            "lines",
            "cancellation",
            "receipt_number",
            "credit_note_number",
        ]

    def get_total(self, obj: Sale) -> str | None:
        return money(obj.total)

    def _number(self, obj: Sale, kind: str) -> str | None:
        return next((r.number for r in obj.receipts.all() if r.kind == kind), None)

    @extend_schema_field(OpenApiTypes.STR)
    def get_receipt_number(self, obj: Sale) -> str | None:
        return self._number(obj, ReceiptKind.RECEIPT)

    @extend_schema_field(OpenApiTypes.STR)
    def get_credit_note_number(self, obj: Sale) -> str | None:
        return self._number(obj, ReceiptKind.CREDIT_NOTE)


class ReceiptSerializer(serializers.ModelSerializer[Receipt]):
    snapshot = serializers.JSONField()

    class Meta:
        model = Receipt
        fields = ["number", "kind", "issued_at", "snapshot"]


class CostedSaleSerializer(SaleSerializer):
    lines = CostedSaleLineSerializer(many=True)


class SaleQuerySerializer(serializers.Serializer[object]):
    branch = serializers.IntegerField(required=False, min_value=1)
    status = serializers.ChoiceField(choices=SaleStatus.choices, required=False)
    payment_method = serializers.ChoiceField(choices=PAYMENT_CODES, required=False)
    item_id = serializers.IntegerField(required=False, min_value=1)
    staff_id = serializers.IntegerField(required=False, min_value=1)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)


def _day_start(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=ACCRA)


def _in_scope(request: Request) -> Any:
    """Sales the caller may see: SA every branch (optional `branch`), BA and FS their own branch only."""
    qs = services.sale_queryset()
    location = visible_location(request, None)
    return qs.filter(location_id=location) if location is not None else qs


def _filtered_sales(request: Request) -> Any:
    query = SaleQuerySerializer(data=request.query_params)
    query.is_valid(raise_exception=True)
    params = query.validated_data
    location = visible_location(request, params.get("branch"))
    qs = services.sale_queryset().order_by("-id")
    if location is not None:
        qs = qs.filter(location_id=location)
    for field, lookup in (
        ("status", "status"),
        ("payment_method", "payment_method__code"),
        ("item_id", "lines__item_id"),
        ("staff_id", "staff_id"),
    ):
        if field in params:
            qs = qs.filter(**{lookup: params[field]})
    if "date_from" in params:
        qs = qs.filter(sold_at__gte=_day_start(params["date_from"]))
    if "date_to" in params:  # the whole last day, Accra time
        qs = qs.filter(sold_at__lt=_day_start(params["date_to"] + timedelta(days=1)))
    return qs


class SaleListCreateView(generics.GenericAPIView[Sale]):
    filter_backends = ()
    serializer_class = SaleSerializer
    permission_classes = action_permissions("sales.record")  # SA, BA, FS (rows 36, 38)

    @extend_schema(
        operation_id="salesList",
        tags=["sales"],
        parameters=[SaleQuerySerializer],
        responses={200: SaleSerializer(many=True), 400: ERROR, 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        qs = _filtered_sales(request)
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    @extend_schema(
        operation_id="salesCreate",
        tags=["sales"],
        parameters=[IDEMPOTENCY],
        request=SaleCreateSerializer,
        responses={201: SaleSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        data = SaleCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)

        def work() -> tuple[int, dict[str, Any]]:
            sale = services.record_sale(
                request._request, cast(User, request.user), data.validated_data, operation_id
            )
            return 201, dict(SaleSerializer(services.sale_queryset().get(pk=sale.pk)).data)

        try:
            return idempotent(request, work)
        except services.PriceRangeRefused as refused:
            # the transaction has rolled back: record the blocked attempt on its own (B14.5)
            services.log_blocked_price(request._request, cast(User, request.user), refused)
            raise


def _own_sale_or_404(request: Request, sale_id: int) -> Sale:
    sale = _in_scope(request).filter(pk=sale_id).first()
    if sale is None:  # another branch's sale looks the same as a missing one (OQ-30)
        raise ApiError(404, "not_found", "No such sale.")
    return cast(Sale, sale)


class SaleDetailView(APIView):
    permission_classes = action_permissions("sales.record")

    @extend_schema(
        operation_id="salesRead",
        tags=["sales"],
        parameters=[OpenApiParameter("id", OpenApiTypes.INT, OpenApiParameter.PATH)],
        responses={200: SaleSerializer, 401: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        return Response(SaleSerializer(_own_sale_or_404(request, id)).data)


class SaleReceiptsView(APIView):
    """B14.11: the frozen receipt (and credit note) of a sale a caller may view. Never any minimum or cost."""

    permission_classes = action_permissions("sales.record")

    @extend_schema(
        operation_id="salesReceipts",
        tags=["sales"],
        parameters=[OpenApiParameter("id", OpenApiTypes.INT, OpenApiParameter.PATH)],
        responses={200: ReceiptSerializer(many=True), 401: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        sale = _own_sale_or_404(request, id)
        return Response(ReceiptSerializer(sale.receipts.order_by("id"), many=True).data)


class ReceiptPdfView(APIView):
    """B14.13 (CR5b): the receipt (or credit note) as a PDF, drawn from its frozen snapshot only. Anyone who
    can view the sale may download it (SA any branch, BA and FS the own branch); another branch's receipt
    looks like a missing one. Every download is audit-logged (who, which receipt; no customer details)."""

    permission_classes = action_permissions("receipts.download")
    content_negotiation_class = IgnoreAcceptNegotiation

    @extend_schema(
        operation_id="receiptsPdf",
        tags=["sales"],
        parameters=[OpenApiParameter("number", OpenApiTypes.STR, OpenApiParameter.PATH)],
        responses={
            200: OpenApiResponse(description="The receipt as a PDF file.", response=OpenApiTypes.BINARY),
            401: ERROR,
            403: ERROR,
            404: ERROR,
        },
    )
    def get(self, request: Request, number: str) -> Any:
        receipt = (
            Receipt.objects.filter(number=number, sale__in=_in_scope(request)).select_related("sale").first()
        )
        if receipt is None:
            raise ApiError(404, "not_found", "No such receipt.")
        user = cast(User, request.user)
        record_event(
            "receipt_downloaded",
            request=request._request,
            actor=user,
            actor_role=active_role(user) or "",
            location=receipt.sale.location,
            target_type="receipt",
            target_ref=receipt.number,
            after={"sale_reference": receipt.sale.reference, "kind": receipt.kind},
        )
        return file_response(
            receipt_pdf(with_staff_name(receipt.snapshot), receipt.number), "pdf", f"{receipt.number}.pdf"
        )


class SaleCancelView(APIView):
    permission_classes = action_permissions("sales.cancel")  # SA, BA (row 39); BA own branch in the service

    @extend_schema(
        operation_id="salesCancel",
        tags=["sales"],
        parameters=[OpenApiParameter("id", OpenApiTypes.INT, OpenApiParameter.PATH), IDEMPOTENCY],
        request=SaleCancelSerializer,
        responses={200: SaleSerializer, 400: ERROR, 401: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request, id: int) -> Response:
        data = SaleCancelSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        operation_id = operation_id_for(request)

        def work() -> tuple[int, dict[str, Any]]:
            sale = services.cancel_sale(
                request._request, cast(User, request.user), id, data.validated_data["reason"], operation_id
            )
            return 200, dict(SaleSerializer(services.sale_queryset().get(pk=sale.pk)).data)

        return idempotent(request, work)


class SuperAdminOnly(BasePermission):
    """Table row 48: the sale cost snapshot is for the Super Admin only (WA has no sales access)."""

    def has_permission(self, request: Request, view: Any) -> bool:
        return active_role(cast(User, request.user)) == c.SUPER_ADMIN


class CostedSaleListView(generics.GenericAPIView[Sale]):
    filter_backends = ()
    serializer_class = CostedSaleSerializer
    permission_classes = [*action_permissions("items.view_cost"), SuperAdminOnly]

    @extend_schema(
        operation_id="costedSalesList",
        tags=["sales"],
        parameters=[SaleQuerySerializer],
        responses={200: CostedSaleSerializer(many=True), 400: ERROR, 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        page = self.paginate_queryset(_filtered_sales(request))
        return self.get_paginated_response(self.get_serializer(page, many=True).data)


class CostedSaleDetailView(APIView):
    permission_classes = [*action_permissions("items.view_cost"), SuperAdminOnly]

    @extend_schema(
        operation_id="costedSalesRead",
        tags=["sales"],
        parameters=[OpenApiParameter("id", OpenApiTypes.INT, OpenApiParameter.PATH)],
        responses={200: CostedSaleSerializer, 401: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        return Response(CostedSaleSerializer(_own_sale_or_404(request, id)).data)

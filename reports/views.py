"""Report endpoints (B14.15 sales, B14.16 stock; CR5c). JSON by default, or a PDF, CSV or XLSX download with
`export`. Scope is applied in the query before anything is added up; every generation is audit-logged."""

from typing import Any, cast

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.serializers import ErrorSerializer
from audit.services import record_event
from branches.models import Location, LocationKind
from config.errors import ApiError
from config.throttling import ReadRateThrottle
from inventory.item_search import text_search
from inventory.models import Category, Item
from inventory.stock_views import by_role, scoped_balances, visible_location
from reports import render
from reports.files import IgnoreAcceptNegotiation, audit_params, file_response, sha256
from reports.model import Report, to_json
from reports.sales_report import build_sales_report
from reports.stock_report import build_stock_report
from roles.permissions import action_permissions
from roles.services import active_role
from sales.models import PaymentMethod
from stock_ledger.models import StockMovement

ERROR = OpenApiResponse(ErrorSerializer)
EXPORTS = ["pdf", "csv", "xlsx"]
RENDERERS = {"pdf": render.report_pdf, "csv": render.report_csv, "xlsx": render.report_xlsx}
FILE_RESPONSES: dict[int | str, Any] = {
    200: OpenApiResponse(
        description="JSON report, or the file when `export` is pdf, csv or xlsx.",
        response=OpenApiTypes.OBJECT,
    ),
    400: ERROR,
    401: ERROR,
    403: ERROR,
}


class ReportQuerySerializer(serializers.Serializer[object]):
    date_from = serializers.DateField()
    date_to = serializers.DateField()
    export = serializers.ChoiceField(choices=EXPORTS, required=False)


class SalesReportQuerySerializer(ReportQuerySerializer):
    branch = serializers.IntegerField(required=False, min_value=1)
    category_id = serializers.IntegerField(required=False, min_value=1)
    item_id = serializers.IntegerField(required=False, min_value=1)
    staff_id = serializers.IntegerField(required=False, min_value=1)
    payment_method = serializers.CharField(required=False, max_length=30)


class StockReportQuerySerializer(ReportQuerySerializer):
    location_id = serializers.IntegerField(required=False, min_value=1)
    category_id = serializers.IntegerField(required=False, min_value=1)
    q = serializers.CharField(required=False, allow_blank=True, max_length=100)
    flag = serializers.ChoiceField(choices=["low", "zero"], required=False)


def _location(location_id: int | None, kinds: tuple[str, ...], field: str) -> Location | None:
    if location_id is None:
        return None
    place = Location.objects.filter(pk=location_id, kind__in=kinds).first()
    if place is None:
        raise ApiError(400, "validation_error", "No such location.", field)
    return place


def _category(category_id: int | None) -> Category | None:
    if category_id is None:
        return None
    found = Category.objects.filter(pk=category_id).first()
    if found is None:
        raise ApiError(400, "validation_error", "No such category.", "category_id")
    return found


def _deliver(
    request: Request,
    report: Report,
    export: str | None,
    params: dict[str, Any],
    *,
    where: Location | None,
    stem: str,
) -> Any:
    """Render, audit (who, which report, which filters, which format, a content hash) and answer.

    The hash is of the bytes sent, so a stored copy can later be shown to be the file that was generated
    (the stored, immutable history of generated files is B15.3)."""
    content = RENDERERS[export](report) if export else None
    user = cast(User, request.user)
    record_event(
        "report_generated",
        request=request._request,
        actor=user,
        actor_role=active_role(user) or "",
        location=where,
        target_type="report",
        target_ref=report.kind,
        after={
            "report": report.kind,
            "format": export or "json",
            "filters": audit_params(params),
            "rows": {t.key: len(t.rows) for t in report.tables},
            "sha256": sha256(content) if content else None,
        },
    )
    if content is None or export is None:
        return Response(to_json(report))
    name = f"{stem}-{params['date_from'].isoformat()}-to-{params['date_to'].isoformat()}.{export}"
    return file_response(content, export, name)


class SalesReportView(APIView):
    """Sales report: SA every branch (optional `branch`), BA the own branch. WA, FS and central are 403."""

    permission_classes = action_permissions("reports.sales")
    content_negotiation_class = IgnoreAcceptNegotiation
    throttle_classes = [ReadRateThrottle]

    @extend_schema(
        operation_id="reportsSales",
        tags=["reports"],
        parameters=[SalesReportQuerySerializer],
        responses=FILE_RESPONSES,
    )
    def get(self, request: Request) -> Any:
        query = SalesReportQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = dict(query.validated_data)
        visible = visible_location(request, params.get("branch"))  # BA: the own branch, another is 403
        where = _location(visible, (LocationKind.BRANCH,), "branch")
        category = _category(params.get("category_id"))
        if params.get("item_id") and not Item.objects.filter(pk=params["item_id"]).exists():
            raise ApiError(400, "validation_error", "No such item.", "item_id")
        if params.get("staff_id") and not User.objects.filter(pk=params["staff_id"]).exists():
            raise ApiError(400, "validation_error", "No such staff member.", "staff_id")
        method = params.get("payment_method")
        if method and not PaymentMethod.objects.filter(code=method).exists():
            raise ApiError(400, "validation_error", "No such payment method.", "payment_method")
        labels = [
            (k, v)
            for k, v in (
                ("Category", category.name if category else ""),
                ("Payment method", method or ""),
            )
            if v
        ]
        report = build_sales_report(
            date_from=params["date_from"],
            date_to=params["date_to"],
            location_id=where.pk if where else None,
            scope_label=where.name if where else "All branches",
            category_id=params.get("category_id"),
            item_id=params.get("item_id"),
            staff_id=params.get("staff_id"),
            payment_method=method,
            filter_labels=labels,
        )
        return _deliver(request, report, params.get("export"), params, where=where, stem="sales-report")


class StockReportView(APIView):
    """Stock report: SA every location; WA the own warehouse and every branch; central every warehouse; BA the
    own branch. FS is 403."""

    permission_classes = action_permissions("reports.stock")
    content_negotiation_class = IgnoreAcceptNegotiation
    throttle_classes = [ReadRateThrottle]

    @extend_schema(
        operation_id="reportsStock",
        tags=["reports"],
        parameters=[StockReportQuerySerializer],
        responses=FILE_RESPONSES,
    )
    def get(self, request: Request) -> Any:
        query = StockReportQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = dict(query.validated_data)
        visible = visible_location(request, params.get("location_id"))
        where = _location(visible, (LocationKind.BRANCH, LocationKind.WAREHOUSE), "location_id")
        category = _category(params.get("category_id"))
        balances = scoped_balances(request, visible)
        movements: Any = by_role(
            request,
            StockMovement.objects.filter(location_id=visible)
            if visible is not None
            else StockMovement.objects.all(),
        )
        items = Item.objects.all()
        if category:
            items = items.filter(category=category)
        if params.get("q"):
            items = text_search(items, params["q"])
        if category or params.get("q"):
            balances = balances.filter(item__in=items)
            movements = movements.filter(item__in=items)
        labels = [
            (k, v)
            for k, v in (("Category", category.name if category else ""), ("Search", params.get("q", "")))
            if v
        ]
        if params.get("flag"):
            labels.append(("Flag", params["flag"]))
        report = build_stock_report(
            balances=balances,
            movements=movements,
            date_from=params["date_from"],
            date_to=params["date_to"],
            scope_label=where.name if where else "All locations in your scope",
            flag=params.get("flag"),
            filter_labels=labels,
        )
        return _deliver(request, report, params.get("export"), params, where=where, stem="stock-report")

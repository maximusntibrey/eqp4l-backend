"""Report history (B15.3): list and download the stored scheduled reports. Scope as the sales report (M16):
SA every branch and the all-branches files, BA the own branch's files only; WA, FS and central are 403.
Every download is audit-logged and the file's checksum is verified first."""

import logging
from typing import Any, cast

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema
from rest_framework import generics, serializers
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.serializers import ErrorSerializer
from audit.services import record_event
from config.errors import ApiError
from config.throttling import ReadRateThrottle
from inventory.stock_views import visible_location
from notifications.services import notify_safe
from reports.files import IgnoreAcceptNegotiation, file_response
from reports.models import FileFormat, GeneratedReport, ReportPeriod
from reports.scheduling import checksum_ok
from roles import constants as c
from roles.permissions import action_permissions
from roles.services import active_role

log = logging.getLogger(__name__)
ERROR = OpenApiResponse(ErrorSerializer)


class HistoryQuerySerializer(serializers.Serializer[object]):
    period = serializers.ChoiceField(choices=ReportPeriod.choices, required=False)
    file_format = serializers.ChoiceField(choices=FileFormat.choices, required=False)
    branch = serializers.IntegerField(required=False, min_value=1)


class HistoryBranchSerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    code = serializers.CharField()
    name = serializers.CharField()


class GeneratedReportSerializer(serializers.ModelSerializer[GeneratedReport]):
    branch = HistoryBranchSerializer(source="location", allow_null=True)

    class Meta:
        model = GeneratedReport
        fields = [
            "id",
            "kind",
            "period",
            "period_key",
            "date_from",
            "date_to",
            "branch",
            "file_format",
            "size",
            "sha256",
            "generated_at",
        ]


def _scoped(request: Request) -> Any:
    """Stored reports the caller may see. A BA reaches the own branch only (the all-branches files are
    SA's)."""
    user = cast(User, request.user)
    qs = GeneratedReport.objects.defer("content").select_related("location")
    if active_role(user) == c.SUPER_ADMIN:
        return qs
    own = visible_location(request, None)
    return qs.filter(location_id=own or 0)


class ReportHistoryListView(generics.GenericAPIView[GeneratedReport]):
    permission_classes = action_permissions("reports.sales")
    throttle_classes = [ReadRateThrottle]
    filter_backends = ()
    serializer_class = GeneratedReportSerializer

    @extend_schema(
        operation_id="reportHistoryList",
        tags=["reports"],
        parameters=[HistoryQuerySerializer],
        responses={200: GeneratedReportSerializer(many=True), 400: ERROR, 401: ERROR, 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        query = HistoryQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        qs = _scoped(request)
        if "branch" in params:
            if (
                active_role(cast(User, request.user)) != c.SUPER_ADMIN
                and not qs.filter(location_id=params["branch"]).exists()
            ):
                raise ApiError(403, "wrong_branch", "You can only see your own branch's reports.")
            qs = qs.filter(location_id=params["branch"])
        for field in ("period", "file_format"):
            if field in params:
                qs = qs.filter(**{field: params[field]})
        page = self.paginate_queryset(qs.order_by("-date_from", "-id"))
        return self.get_paginated_response(self.get_serializer(page, many=True).data)


class ReportHistoryDownloadView(APIView):
    permission_classes = action_permissions("reports.sales")
    content_negotiation_class = IgnoreAcceptNegotiation
    throttle_classes = [ReadRateThrottle]

    @extend_schema(
        operation_id="reportHistoryDownload",
        tags=["reports"],
        parameters=[OpenApiParameter("id", OpenApiTypes.INT, OpenApiParameter.PATH)],
        responses={
            200: OpenApiResponse(description="The stored file.", response=OpenApiTypes.BINARY),
            401: ERROR,
            403: ERROR,
            404: ERROR,
            500: ERROR,
        },
    )
    def get(self, request: Request, id: int) -> Any:
        row = _scoped(request).filter(pk=id).first()
        if row is None:
            raise ApiError(404, "not_found", "No such report.")
        row = GeneratedReport.objects.get(pk=row.pk)  # now load the bytes
        user = cast(User, request.user)
        if not checksum_ok(row):
            log.error("stored report %s failed its checksum", row.pk)
            notify_safe(
                "report_failed",
                role=c.SUPER_ADMIN,
                payload={
                    "report": "sales",
                    "period": row.period,
                    "period_key": row.period_key,
                    "problem": "checksum",
                },
                dedupe_key=f"report-checksum-{row.pk}",
            )
            raise ApiError(500, "integrity_error", "This stored report failed its integrity check.")
        record_event(
            "report_downloaded",
            request=request._request,
            actor=user,
            actor_role=active_role(user) or "",
            location=row.location,
            target_type="report",
            target_ref=f"sales:{row.period}:{row.period_key}",
            after={"report_id": row.pk, "format": row.file_format, "sha256": row.sha256},
        )
        stem = f"sales-{row.period}-{row.period_key}" + (f"-{row.location.code}" if row.location else "-all")
        return file_response(bytes(row.content), row.file_format, f"{stem}.{row.file_format}")

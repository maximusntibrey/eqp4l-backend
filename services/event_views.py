"""The audit trail of one job (BSV1.7): `GET /service-jobs/{id}/events/`.

Metadata only (who, which role, what, when, where): the stored before and after values are never read, so
cost, amounts and customer details cannot leak through it. It needs both `services.view` (the job's scope)
and `activity.view` (the audit rights of Super Admin, Warehouse Admin and Branch Admin), so Front Staff and
every other role are refused. It lists the job's own events, its quotes' events and the stock postings of its
parts."""

from typing import Any, cast

from django.db.models import Q
from drf_spectacular.utils import extend_schema
from rest_framework import generics
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.models import User
from accounts.serializers import ErrorSerializer
from audit.models import AuditEvent
from audit.views import ActivityEventSerializer
from config.errors import ApiError
from roles.permissions import action_permissions
from services import jobs
from services.flag import service_permissions
from stock_ledger.models import SourceType, StockMovement

ERROR = ErrorSerializer


class JobEventsView(generics.GenericAPIView[Any]):
    queryset = AuditEvent.objects.none()
    serializer_class = ActivityEventSerializer
    filter_backends = ()

    def get_permissions(self) -> list[BasePermission]:
        return [p() for p in (*action_permissions("activity.view"), *service_permissions("services.view"))]

    @extend_schema(
        operation_id="serviceJobEventsList",
        tags=["services"],
        responses={200: ActivityEventSerializer(many=True), 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        job = jobs.job_queryset(user, request.session).filter(pk=id).first()
        if job is None:
            raise ApiError(404, "not_found", "No such job.")
        stock_ops = StockMovement.objects.filter(source_type=SourceType.SERVICE_JOB, source_id=job.pk).values(
            "operation_id"
        )
        mine = (
            Q(target_type="service_job", target_ref=job.reference)
            | Q(target_type="service_quote", target_ref__startswith=f"SQ-{job.number:04d}-")
            | Q(target_type="stock", operation_id__in=stock_ops)
        )
        qs = AuditEvent.objects.select_related("location").filter(mine).order_by("-occurred_at", "-id")
        page = self.paginate_queryset(qs) or []
        return self.get_paginated_response(ActivityEventSerializer(page, many=True).data)

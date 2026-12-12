"""Part endpoints (BSV1.6): `/service-jobs/{id}/parts/`, return and write-off."""

from typing import Any, cast

from drf_spectacular.utils import extend_schema
from rest_framework import generics, serializers
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.models import User
from accounts.serializers import ErrorSerializer
from config.errors import ApiError
from config.idempotency import idempotent, operation_id_for
from inventory.views import IDEMPOTENCY
from roles.services import active_role
from services import jobs, money, parts
from services.flag import service_permissions
from services.models import ServiceJob, ServiceJobPart, ServicePartReturn

ERROR = ErrorSerializer
PART_ERRORS = {400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR}


class PartIssueSerializer(serializers.Serializer[object]):
    item_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=100000)


class PartReturnInputSerializer(serializers.Serializer[object]):
    quantity = serializers.IntegerField(min_value=1, max_value=100000)
    reason = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")


class PartWriteOffSerializer(serializers.Serializer[object]):
    reason = serializers.CharField(max_length=200)


class PartReturnSerializer(serializers.ModelSerializer[ServicePartReturn]):
    returned_by_name = serializers.CharField(source="returned_by.full_name")

    class Meta:
        model = ServicePartReturn
        fields = ["id", "quantity", "reason", "returned_by_name", "returned_at"]
        read_only_fields = fields


class JobPartSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    job_id = serializers.IntegerField()
    item_id = serializers.IntegerField()
    sku = serializers.CharField(source="item.sku")
    item_name = serializers.CharField(source="item.name")
    location_id = serializers.IntegerField()
    location_name = serializers.CharField(source="location.name")
    quantity = serializers.IntegerField()
    returned_quantity = serializers.IntegerField()
    outstanding_quantity = serializers.SerializerMethodField()
    written_off = serializers.SerializerMethodField()
    written_off_reason = serializers.CharField(allow_blank=True)
    issued_by_name = serializers.CharField(source="issued_by.full_name")
    issued_at = serializers.DateTimeField()
    returns = PartReturnSerializer(many=True)
    unit_cost = serializers.SerializerMethodField()
    line_cost = serializers.SerializerMethodField()
    cost_known = serializers.BooleanField()

    def get_outstanding_quantity(self, obj: ServiceJobPart) -> int:
        return parts.outstanding(obj)

    def get_written_off(self, obj: ServiceJobPart) -> bool:
        return bool(obj.written_off_reason)

    def get_unit_cost(self, obj: ServiceJobPart) -> str:
        return str(money.cents(obj.unit_cost))

    def get_line_cost(self, obj: ServiceJobPart) -> str:
        return str(parts.net_cost(obj))

    def to_representation(self, instance: ServiceJobPart) -> dict[str, Any]:
        """Cost is for Super Admin, Warehouse Admin and Branch Admin only; Front Staff get no cost keys."""
        data = dict(super().to_representation(instance))
        if self.context.get("role") not in parts.COST_ROLES:
            data.pop("unit_cost", None)
            data.pop("line_cost", None)
            data.pop("cost_known", None)
        return data


def part_body(user: User, part: ServiceJobPart) -> dict[str, Any]:
    fresh = ServiceJobPart.objects.select_related("item", "location", "issued_by", "job").get(pk=part.pk)
    return dict(JobPartSerializer(fresh, context={"role": active_role(user)}).data)


def _job(user: User, session: Any, job_id: int) -> ServiceJob:
    job = jobs.job_queryset(user, session).filter(pk=job_id).first()
    if job is None:
        raise ApiError(404, "not_found", "No such job.")
    return job


class PartListView(generics.GenericAPIView[Any]):
    queryset = ServiceJobPart.objects.none()
    serializer_class = JobPartSerializer
    filter_backends = ()

    def get_permissions(self) -> list[BasePermission]:
        action = "services.view" if self.request.method == "GET" else "services.manage"
        return [p() for p in service_permissions(action)]

    @extend_schema(
        operation_id="serviceJobPartsList",
        tags=["services"],
        responses={200: JobPartSerializer(many=True), 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        job = _job(user, request.session, id)
        qs = (
            job.parts.select_related("item", "location", "issued_by", "job")
            .prefetch_related("returns__returned_by")
            .order_by("id")
        )
        page = self.paginate_queryset(qs) or []
        data = JobPartSerializer(page, many=True, context={"role": active_role(user)}).data
        return self.get_paginated_response(data)

    @extend_schema(
        operation_id="serviceJobPartIssue",
        tags=["services"],
        request=PartIssueSerializer,
        parameters=[IDEMPOTENCY],
        responses={201: JobPartSerializer, **PART_ERRORS},
    )
    def post(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = PartIssueSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        operation_id = operation_id_for(request)

        def work() -> tuple[int, Any]:
            part = parts.issue_part(
                request._request,
                user,
                request.session,
                id,
                data["item_id"],
                data["quantity"],
                operation_id,
            )
            return 201, part_body(user, part)

        return idempotent(request, work)


class PartReturnView(generics.GenericAPIView[Any]):
    queryset = ServiceJobPart.objects.none()
    serializer_class = JobPartSerializer

    def get_permissions(self) -> list[BasePermission]:
        return [p() for p in service_permissions("services.manage")]

    @extend_schema(
        operation_id="serviceJobPartReturn",
        tags=["services"],
        request=PartReturnInputSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: JobPartSerializer, **PART_ERRORS},
    )
    def post(self, request: Request, id: int, part_id: int) -> Response:
        user = cast(User, request.user)
        serializer = PartReturnInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        operation_id = operation_id_for(request)

        def work() -> tuple[int, Any]:
            part = parts.return_part(
                request._request,
                user,
                request.session,
                id,
                part_id,
                data["quantity"],
                data["reason"],
                operation_id,
            )
            return 200, part_body(user, part)

        return idempotent(request, work)


class PartWriteOffView(generics.GenericAPIView[Any]):
    queryset = ServiceJobPart.objects.none()
    serializer_class = JobPartSerializer

    def get_permissions(self) -> list[BasePermission]:
        return [p() for p in service_permissions("services.manage")]

    @extend_schema(
        operation_id="serviceJobPartWriteOff",
        tags=["services"],
        request=PartWriteOffSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: JobPartSerializer, **PART_ERRORS},
    )
    def post(self, request: Request, id: int, part_id: int) -> Response:
        user = cast(User, request.user)
        serializer = PartWriteOffSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = str(serializer.validated_data["reason"])

        def work() -> tuple[int, Any]:
            part = parts.write_off_part(request._request, user, request.session, id, part_id, reason)
            return 200, part_body(user, part)

        return idempotent(request, work)

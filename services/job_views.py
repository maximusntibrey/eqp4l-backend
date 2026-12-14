"""Service jobs (BSV1.3): list, create, read, edit, the single transition endpoint."""

from typing import Any, cast

from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.models import User
from accounts.serializers import ErrorSerializer
from config.errors import ApiError
from config.idempotency import idempotent
from inventory.views import IDEMPOTENCY
from roles.services import active_role
from services import jobs
from services.api_serializers import (
    ServiceJobCreateSerializer,
    ServiceJobDetailSerializer,
    ServiceJobSerializer,
    ServiceJobUpdateSerializer,
    TransitionSerializer,
)
from services.flag import service_permissions
from services.models import TERMINAL_STATUSES, ServiceJob
from services.state_machine import transition_job

ERROR = ErrorSerializer


def detail_body(user: User, job: ServiceJob) -> dict[str, Any]:
    fresh = ServiceJob.objects.select_related(
        "location", "customer", "service_type", "technician", "vendor"
    ).get(pk=job.pk)
    body = ServiceJobDetailSerializer(fresh, context={"role": active_role(user)}).data
    return dict(body)


def _find(user: User, session: Any, job_id: int) -> ServiceJob:
    found = jobs.job_queryset(user, session).filter(pk=job_id).first()
    if found is None:
        raise ApiError(404, "not_found", "No such job.")
    return found


class ServiceJobListView(generics.GenericAPIView[Any]):
    queryset = ServiceJob.objects.none()
    serializer_class = ServiceJobSerializer
    filter_backends = ()

    def get_permissions(self) -> list[BasePermission]:
        action = "services.view" if self.request.method == "GET" else "services.manage"
        return [p() for p in service_permissions(action)]

    @extend_schema(
        operation_id="serviceJobsList",
        tags=["services"],
        parameters=[
            OpenApiParameter("status", str),
            OpenApiParameter("provider_type", str),
            OpenApiParameter("vendor_id", int),
            OpenApiParameter("customer_id", int),
            OpenApiParameter("location_id", int, description="Super Admin and Warehouse Admin only."),
            OpenApiParameter("priority", str),
            OpenApiParameter("open", str, enum=["true", "false"], description="true = not yet closed."),
            OpenApiParameter("search", str),
        ],
        responses={200: ServiceJobSerializer(many=True), 400: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request) -> Response:
        user = cast(User, request.user)
        qs = jobs.job_queryset(user, request.session)
        params = request.query_params
        for key, field in (
            ("status", "status"),
            ("provider_type", "provider_type"),
            ("priority", "priority"),
        ):
            if params.get(key):
                qs = qs.filter(**{field: params[key]})
        for key in ("vendor_id", "customer_id", "location_id"):
            if params.get(key):
                if not params[key].isdigit():
                    raise ApiError(400, "validation_error", "Use a whole number.", key)
                qs = qs.filter(**{key: int(params[key])})
        if params.get("open") == "true":
            qs = qs.exclude(status__in=TERMINAL_STATUSES)
        elif params.get("open") == "false":
            qs = qs.filter(status__in=TERMINAL_STATUSES)
        qs = jobs.search(qs, params.get("search", "")).order_by("-created_at", "-id")
        page = self.paginate_queryset(qs) or []
        data = ServiceJobSerializer(page, many=True, context={"role": active_role(user)}).data
        return self.get_paginated_response(data)

    @extend_schema(
        operation_id="serviceJobCreate",
        tags=["services"],
        request=ServiceJobCreateSerializer,
        parameters=[IDEMPOTENCY],
        responses={201: ServiceJobDetailSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        user = cast(User, request.user)
        serializer = ServiceJobCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)

        def work() -> tuple[int, Any]:
            job = jobs.create_job(request._request, user, request.session, data)
            return 201, detail_body(user, job)

        return idempotent(request, work)


class ServiceJobDetailView(generics.GenericAPIView[Any]):
    queryset = ServiceJob.objects.none()
    serializer_class = ServiceJobDetailSerializer

    def get_permissions(self) -> list[BasePermission]:
        action = "services.view" if self.request.method == "GET" else "services.manage"
        return [p() for p in service_permissions(action)]

    @extend_schema(
        operation_id="serviceJobRetrieve",
        tags=["services"],
        responses={200: ServiceJobDetailSerializer, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        return Response(detail_body(user, _find(user, request.session, id)))

    @extend_schema(
        operation_id="serviceJobUpdate",
        tags=["services"],
        request=ServiceJobUpdateSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: ServiceJobDetailSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def patch(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = ServiceJobUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        if "version" not in data:
            raise ApiError(400, "validation_error", "Send the job's version.", "version")

        def work() -> tuple[int, Any]:
            job = jobs.update_job(request._request, user, request.session, id, data)
            return 200, detail_body(user, job)

        return idempotent(request, work)


class ServiceJobTransitionView(generics.GenericAPIView[Any]):
    queryset = ServiceJob.objects.none()
    serializer_class = TransitionSerializer

    def get_permissions(self) -> list[BasePermission]:
        return [p() for p in service_permissions("services.manage")]

    @extend_schema(
        operation_id="serviceJobTransition",
        tags=["services"],
        request=TransitionSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: ServiceJobDetailSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = TransitionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        def work() -> tuple[int, Any]:
            job = transition_job(
                request._request,
                user,
                request.session,
                id,
                target=data["target"],
                version=data["version"],
                reason=data["reason"],
                payload=dict(data["payload"]),
            )
            return 200, detail_body(user, job)

        return idempotent(request, work)

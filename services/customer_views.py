"""Service customers and the service type catalogue (BSV1.2)."""

from typing import Any, cast

from django.db.models import Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import generics
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.models import User
from accounts.serializers import ErrorSerializer
from config.errors import ApiError
from config.idempotency import idempotent
from customers.models import Customer
from inventory.views import IDEMPOTENCY
from services import catalog, customers
from services.api_serializers import (
    ServiceCustomerCreateSerializer,
    ServiceCustomerSerializer,
    ServiceCustomerUpdateSerializer,
    ServiceTypeCreateSerializer,
    ServiceTypeSerializer,
    ServiceTypeUpdateSerializer,
)
from services.flag import service_permissions
from services.models import ServiceType

ERROR = ErrorSerializer


def customer_data(request: Request, rows: Any, many: bool = False) -> Any:
    """Serialize customers for this reader: private details withheld where the branch only linked by phone."""
    user = cast(User, request.user)
    ids = [c.pk for c in rows] if many else [rows.pk]
    context = {"hidden_ids": customers.hidden_detail_ids(user, request.session, ids)}
    return ServiceCustomerSerializer(rows, many=many, context=context).data


class ServiceCustomerListView(generics.GenericAPIView[Any]):
    queryset = Customer.objects.none()
    serializer_class = ServiceCustomerSerializer
    filter_backends = ()

    def get_permissions(self) -> list[BasePermission]:
        action = "services.view" if self.request.method == "GET" else "services.manage"
        return [p() for p in service_permissions(action)]

    @extend_schema(
        operation_id="serviceCustomersList",
        tags=["services"],
        parameters=[
            OpenApiParameter("search", str, description="Part of a name or phone number."),
            OpenApiParameter("archived", str, enum=["false", "true", "all"], description="Default false."),
        ],
        responses={200: ServiceCustomerSerializer(many=True), 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request) -> Response:
        user = cast(User, request.user)
        qs = customers.customer_queryset(user, request.session).order_by("-created_at", "-id")
        archived = request.query_params.get("archived", "false")
        if archived == "true":
            qs = qs.filter(service_profile__archived_at__isnull=False)
        elif archived != "all":
            qs = qs.filter(service_profile__archived_at__isnull=True)
        text = request.query_params.get("search", "").strip()[:100]
        if text:
            qs = qs.filter(Q(name__icontains=text) | Q(phone__icontains=text))
        page = self.paginate_queryset(qs) or []
        return self.get_paginated_response(customer_data(request, page, many=True))

    @extend_schema(
        operation_id="serviceCustomerCreate",
        tags=["services"],
        request=ServiceCustomerCreateSerializer,
        parameters=[IDEMPOTENCY],
        responses={
            200: ServiceCustomerSerializer,
            201: ServiceCustomerSerializer,
            400: ERROR,
            403: ERROR,
            409: ERROR,
        },
    )
    def post(self, request: Request) -> Response:
        user = cast(User, request.user)
        serializer = ServiceCustomerCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        use_existing = bool(data.pop("use_existing", False))

        def work() -> tuple[int, Any]:
            customer, created = customers.register_customer(
                request._request, user, request.session, data, use_existing
            )
            customer = (
                customers.customer_queryset(user, request.session).filter(pk=customer.pk).first() or customer
            )
            return (201 if created else 200), customer_data(request, customer)

        return idempotent(request, work)


class ServiceCustomerDetailView(generics.GenericAPIView[Any]):
    queryset = Customer.objects.none()
    serializer_class = ServiceCustomerSerializer

    def get_permissions(self) -> list[BasePermission]:
        action = "services.view" if self.request.method == "GET" else "services.manage"
        return [p() for p in service_permissions(action)]

    @extend_schema(
        operation_id="serviceCustomerRetrieve",
        tags=["services"],
        responses={200: ServiceCustomerSerializer, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        found = customers.customer_queryset(user, request.session).filter(pk=id).first()
        if found is None:
            raise ApiError(404, "not_found", "No such customer.")
        return Response(customer_data(request, found))

    @extend_schema(
        operation_id="serviceCustomerUpdate",
        tags=["services"],
        request=ServiceCustomerUpdateSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: ServiceCustomerSerializer, 400: ERROR, 403: ERROR, 404: ERROR},
    )
    def patch(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = ServiceCustomerUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        changes = dict(serializer.validated_data)

        def work() -> tuple[int, Any]:
            customer = customers.update_customer_profile(request._request, user, request.session, id, changes)
            customer = (
                customers.customer_queryset(user, request.session).filter(pk=customer.pk).first() or customer
            )
            return 200, customer_data(request, customer)

        return idempotent(request, work)


class ServiceTypeListView(generics.GenericAPIView[Any]):
    queryset = ServiceType.objects.none()
    serializer_class = ServiceTypeSerializer
    filter_backends = ()

    def get_permissions(self) -> list[BasePermission]:
        action = "services.view" if self.request.method == "GET" else "services.catalog.manage"
        return [p() for p in service_permissions(action)]

    @extend_schema(
        operation_id="serviceTypesList",
        tags=["services"],
        parameters=[OpenApiParameter("active", str, enum=["true", "false"])],
        responses={200: ServiceTypeSerializer(many=True), 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request) -> Response:
        qs = ServiceType.objects.order_by("name", "id")
        active = request.query_params.get("active")
        if active in ("true", "false"):
            qs = qs.filter(is_active=active == "true")
        page = self.paginate_queryset(qs) or []
        return self.get_paginated_response(ServiceTypeSerializer(page, many=True).data)

    @extend_schema(
        operation_id="serviceTypeCreate",
        tags=["services"],
        request=ServiceTypeCreateSerializer,
        parameters=[IDEMPOTENCY],
        responses={201: ServiceTypeSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request) -> Response:
        user = cast(User, request.user)
        serializer = ServiceTypeCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)

        def work() -> tuple[int, Any]:
            return 201, ServiceTypeSerializer(catalog.create_type(request._request, user, data)).data

        return idempotent(request, work)


class ServiceTypeDetailView(generics.GenericAPIView[Any]):
    queryset = ServiceType.objects.none()
    serializer_class = ServiceTypeSerializer

    def get_permissions(self) -> list[BasePermission]:
        action = "services.view" if self.request.method == "GET" else "services.catalog.manage"
        return [p() for p in service_permissions(action)]

    @extend_schema(
        operation_id="serviceTypeRetrieve",
        tags=["services"],
        responses={200: ServiceTypeSerializer, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        row = ServiceType.objects.filter(pk=id).first()
        if row is None:
            raise ApiError(404, "not_found", "No such service type.")
        return Response(ServiceTypeSerializer(row).data)

    @extend_schema(
        operation_id="serviceTypeUpdate",
        tags=["services"],
        request=ServiceTypeUpdateSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: ServiceTypeSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def patch(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = ServiceTypeUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        changes = dict(serializer.validated_data)

        def work() -> tuple[int, Any]:
            return 200, ServiceTypeSerializer(catalog.update_type(request._request, user, id, changes)).data

        return idempotent(request, work)

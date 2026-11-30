"""Category and attribute management endpoints (B11.2). Read: items.view; write: items.manage (SA and WA)."""

from typing import Any, cast

from django.db.models import QuerySet
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from config.idempotency import idempotent
from inventory import category_services as svc
from inventory.models import Category
from inventory.serializers import (
    AttributeSerializer,
    AttributeWriteSerializer,
    CategorySerializer,
    CategoryWriteSerializer,
    ReorderSerializer,
)
from inventory.views import CREATE_ERRORS, ERROR, IDEMPOTENCY, WRITE_ERRORS, _by_method
from roles.permissions import action_permissions


def _categories() -> QuerySet[Category]:
    return Category.objects.prefetch_related("attributes").order_by("display_order", "id")


def _category_data(category: Category) -> dict[str, Any]:
    return dict(CategorySerializer(_categories().get(pk=category.pk)).data)


class CategoryManageListView(APIView):
    """GET lists every category (inactive too) with its attributes; POST creates one."""

    def get_permissions(self) -> list[BasePermission]:
        return _by_method(self.request, "items.view", "items.manage")

    @extend_schema(
        operation_id="categoriesList",
        tags=["categories"],
        responses={200: CategorySerializer(many=True), 401: ERROR},
    )
    def get(self, request: Request) -> Response:
        return Response(CategorySerializer(_categories(), many=True).data)

    @extend_schema(
        operation_id="categoriesCreate",
        tags=["categories"],
        parameters=[IDEMPOTENCY],
        request=CategoryWriteSerializer,
        responses={201: CategorySerializer, **CREATE_ERRORS},
    )
    def post(self, request: Request) -> Response:
        data = CategoryWriteSerializer(data=request.data)
        data.is_valid(raise_exception=True)

        def work() -> tuple[int, dict[str, Any]]:
            category = svc.create_category(request._request, cast(User, request.user), data.validated_data)
            return 201, _category_data(category)

        return idempotent(request, work)


class CategoryManageDetailView(APIView):
    def get_permissions(self) -> list[BasePermission]:
        return _by_method(self.request, "items.view", "items.manage")

    @extend_schema(
        operation_id="categoriesRead",
        tags=["categories"],
        responses={200: CategorySerializer, 401: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        return Response(CategorySerializer(get_object_or_404(_categories(), pk=id)).data)

    @extend_schema(
        operation_id="categoriesUpdate",
        tags=["categories"],
        parameters=[IDEMPOTENCY],
        request=CategoryWriteSerializer,
        responses={200: CategorySerializer, **WRITE_ERRORS},
    )
    def patch(self, request: Request, id: int) -> Response:
        data = CategoryWriteSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)

        def work() -> tuple[int, dict[str, Any]]:
            category = svc.update_category(
                request._request, cast(User, request.user), id, data.validated_data
            )
            return 200, _category_data(category)

        return idempotent(request, work)


class CategoryReorderView(APIView):
    permission_classes = action_permissions("items.manage")

    @extend_schema(
        operation_id="categoriesReorder",
        tags=["categories"],
        parameters=[IDEMPOTENCY],
        request=ReorderSerializer,
        responses={200: CategorySerializer(many=True), **WRITE_ERRORS},
    )
    def post(self, request: Request) -> Response:
        data = ReorderSerializer(data=request.data)
        data.is_valid(raise_exception=True)

        def work() -> tuple[int, Any]:
            svc.reorder_categories(request._request, cast(User, request.user), data.validated_data["ids"])
            return 200, CategorySerializer(_categories(), many=True).data

        return idempotent(request, work)


class AttributeListCreateView(APIView):
    def get_permissions(self) -> list[BasePermission]:
        return _by_method(self.request, "items.view", "items.manage")

    @extend_schema(
        operation_id="categoryAttributesList",
        tags=["categories"],
        responses={200: AttributeSerializer(many=True), 401: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        category = get_object_or_404(Category, pk=id)
        return Response(AttributeSerializer(category.attributes.all(), many=True).data)

    @extend_schema(
        operation_id="categoryAttributesCreate",
        tags=["categories"],
        parameters=[IDEMPOTENCY],
        request=AttributeWriteSerializer,
        responses={201: AttributeSerializer, **WRITE_ERRORS},
    )
    def post(self, request: Request, id: int) -> Response:
        data = AttributeWriteSerializer(data=request.data)
        data.is_valid(raise_exception=True)

        def work() -> tuple[int, dict[str, Any]]:
            attribute = svc.create_attribute(
                request._request, cast(User, request.user), id, data.validated_data
            )
            return 201, dict(AttributeSerializer(attribute).data)

        return idempotent(request, work)


class AttributeDetailView(APIView):
    permission_classes = action_permissions("items.manage")

    @extend_schema(
        operation_id="categoryAttributesUpdate",
        tags=["categories"],
        parameters=[IDEMPOTENCY],
        request=AttributeWriteSerializer,
        responses={200: AttributeSerializer, **WRITE_ERRORS},
    )
    def patch(self, request: Request, id: int, attribute_id: int) -> Response:
        data = AttributeWriteSerializer(data=request.data, partial=True)
        data.is_valid(raise_exception=True)

        def work() -> tuple[int, dict[str, Any]]:
            attribute = svc.update_attribute(
                request._request, cast(User, request.user), id, attribute_id, data.validated_data
            )
            return 200, dict(AttributeSerializer(attribute).data)

        return idempotent(request, work)


class AttributeReorderView(APIView):
    permission_classes = action_permissions("items.manage")

    @extend_schema(
        operation_id="categoryAttributesReorder",
        tags=["categories"],
        parameters=[IDEMPOTENCY],
        request=ReorderSerializer,
        responses={200: AttributeSerializer(many=True), **WRITE_ERRORS},
    )
    def post(self, request: Request, id: int) -> Response:
        data = ReorderSerializer(data=request.data)
        data.is_valid(raise_exception=True)

        def work() -> tuple[int, Any]:
            rows = svc.reorder_attributes(
                request._request, cast(User, request.user), id, data.validated_data["ids"]
            )
            return 200, AttributeSerializer(rows, many=True).data

        return idempotent(request, work)

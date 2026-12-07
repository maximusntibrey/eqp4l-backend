"""Item pictures (B15.9, CR1): list, add, reorder, hide and show. Writes are `items.manage`; any signed-in
role with `items.view` reads the visible pictures, and the managers also see the hidden ones."""

from typing import Any, cast

from django.core.files.storage import default_storage
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from config.idempotency import idempotent
from inventory import services
from inventory.models import Item, ItemImage
from inventory.serializers import ImageSerializer
from inventory.views import ERROR, IDEMPOTENCY, WRITE_ERRORS
from roles.permissions import action_permissions, has_action


class ItemImageSerializer(serializers.ModelSerializer[ItemImage]):
    url = serializers.SerializerMethodField()

    class Meta:
        model = ItemImage
        fields = ["id", "url", "position", "is_hidden", "created_at"]

    def get_url(self, obj: ItemImage) -> str:
        return str(default_storage.url(obj.path))


class ImageOrderSerializer(serializers.Serializer[object]):
    ids = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=services.MAX_IMAGES)


class ImageHiddenSerializer(serializers.Serializer[object]):
    is_hidden = serializers.BooleanField()


def _all(item_id: int) -> Any:
    return ItemImageSerializer(
        ItemImage.objects.filter(item_id=item_id).order_by("position", "id"), many=True
    ).data


class ItemImagesView(APIView):
    parser_classes = [MultiPartParser]

    def get_permissions(self) -> list[BasePermission]:
        action = "items.view" if self.request.method == "GET" else "items.manage"
        return [p() for p in action_permissions(action)]

    @extend_schema(
        operation_id="itemImagesList",
        tags=["items"],
        responses={200: ItemImageSerializer(many=True), 401: ERROR, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        item = get_object_or_404(Item, pk=id)
        rows = item.images.order_by("position", "id")
        if not has_action(request.user, "items.manage"):
            rows = rows.filter(is_hidden=False)
        return Response(ItemImageSerializer(rows, many=True).data)

    @extend_schema(
        operation_id="itemImagesAdd",
        tags=["items"],
        parameters=[IDEMPOTENCY],
        request={"multipart/form-data": ImageSerializer},
        responses={201: ItemImageSerializer, 413: ERROR, **WRITE_ERRORS},
    )
    def post(self, request: Request, id: int) -> Response:
        data = ImageSerializer(data=request.data)
        data.is_valid(raise_exception=True)

        def work() -> tuple[int, Any]:
            row = services.add_image(
                request._request, cast(User, request.user), id, data.validated_data["image"]
            )
            return 201, ItemImageSerializer(row).data

        return idempotent(request, work)


class ItemImageOrderView(APIView):
    permission_classes = action_permissions("items.manage")

    @extend_schema(
        operation_id="itemImagesReorder",
        tags=["items"],
        parameters=[IDEMPOTENCY],
        request=ImageOrderSerializer,
        responses={200: ItemImageSerializer(many=True), **WRITE_ERRORS},
    )
    def put(self, request: Request, id: int) -> Response:
        data = ImageOrderSerializer(data=request.data)
        data.is_valid(raise_exception=True)

        def work() -> tuple[int, Any]:
            services.reorder_images(
                request._request, cast(User, request.user), id, data.validated_data["ids"]
            )
            return 200, _all(id)

        return idempotent(request, work)


class ItemImageDetailView(APIView):
    permission_classes = action_permissions("items.manage")

    @extend_schema(
        operation_id="itemImagesHide",
        tags=["items"],
        parameters=[IDEMPOTENCY],
        request=ImageHiddenSerializer,
        responses={200: ItemImageSerializer, **WRITE_ERRORS},
    )
    def patch(self, request: Request, id: int, image_id: int) -> Response:
        data = ImageHiddenSerializer(data=request.data)
        data.is_valid(raise_exception=True)

        def work() -> tuple[int, Any]:
            row = services.set_image_hidden(
                request._request, cast(User, request.user), id, image_id, data.validated_data["is_hidden"]
            )
            return 200, ItemImageSerializer(row).data

        return idempotent(request, work)

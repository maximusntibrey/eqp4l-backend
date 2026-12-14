"""Staff side of the store (BST1.2): the online catalogue and API keys. Super Admin and Website Admin."""

import re
from typing import Any, cast

from django.db.models import Q
from drf_spectacular.utils import extend_schema
from rest_framework import generics, serializers
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.models import User
from accounts.serializers import ErrorSerializer
from config.errors import ApiError
from config.idempotency import derive_token, idempotent
from inventory.models import Item
from inventory.services import money
from inventory.views import IDEMPOTENCY
from roles.permissions import action_permissions
from shop import services
from shop.models import ApiKey

ERROR = ErrorSerializer
RATE = re.compile(r"^[1-9][0-9]{0,5}/(sec|min|hour|day)$")


class OnlineItemSerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    sku = serializers.CharField()
    name = serializers.CharField()
    category_id = serializers.IntegerField()
    status = serializers.CharField()
    published = serializers.BooleanField()
    featured = serializers.BooleanField()
    seo_title = serializers.CharField()
    seo_description = serializers.CharField()
    max_price = serializers.CharField(allow_null=True)
    publishable = serializers.BooleanField()
    published_at = serializers.DateTimeField(allow_null=True)


class OnlineItemUpdateSerializer(serializers.Serializer[object]):
    published = serializers.BooleanField(required=False)
    featured = serializers.BooleanField(required=False)
    seo_title = serializers.CharField(max_length=70, required=False, allow_blank=True)
    seo_description = serializers.CharField(max_length=160, required=False, allow_blank=True)


def online_row(item: Item) -> dict[str, Any]:
    return dict(OnlineItemSerializer(_online_raw(item)).data)


def _online_raw(item: Item) -> dict[str, Any]:
    online = getattr(item, "online", None)
    price = getattr(item, "price", None)
    return {
        "id": item.pk,
        "sku": item.sku,
        "name": item.name,
        "category_id": item.category_id,
        "status": item.status,
        "published": item.show_on_website,
        "featured": bool(online and online.featured),
        "seo_title": online.seo_title if online else "",
        "seo_description": online.seo_description if online else "",
        "max_price": None if price is None else money(price.max_price),
        "publishable": item.status == "active" and price is not None,
        "published_at": online.published_at if online else None,
    }


class OnlineItemListView(generics.GenericAPIView[Any]):
    queryset = Item.objects.none()
    permission_classes = action_permissions("shop.catalogue.publish")
    serializer_class = OnlineItemSerializer
    filter_backends = ()

    @extend_schema(
        operation_id="onlineItemsList",
        tags=["store"],
        responses={200: OnlineItemSerializer(many=True), 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        qs = Item.objects.select_related("online", "price").order_by("name", "id")
        published = request.query_params.get("published")
        if published in ("true", "false"):
            qs = qs.filter(show_on_website=published == "true")
        q = request.query_params.get("q", "").strip()[:100]
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(sku__icontains=q))
        page = self.paginate_queryset(qs) or []
        return self.get_paginated_response([online_row(i) for i in page])


class OnlineItemDetailView(generics.GenericAPIView[Any]):
    queryset = Item.objects.none()
    permission_classes = action_permissions("shop.catalogue.publish")
    serializer_class = OnlineItemSerializer

    @extend_schema(
        operation_id="onlineItemRetrieve",
        tags=["store"],
        responses={200: OnlineItemSerializer, 403: ERROR, 404: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        item = Item.objects.select_related("online", "price").filter(pk=id).first()
        if item is None:
            raise ApiError(404, "not_found", "No such item.")
        return Response(online_row(item))

    @extend_schema(
        operation_id="onlineItemUpdate",
        tags=["store"],
        request=OnlineItemUpdateSerializer,
        parameters=[IDEMPOTENCY],
        responses={200: OnlineItemSerializer, 400: ERROR, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def patch(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)
        serializer = OnlineItemUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        changes = dict(serializer.validated_data)
        if not changes:
            raise ApiError(400, "validation_error", "Send at least one field to change.", "published")

        def work() -> tuple[int, Any]:
            services.update_online(request._request, user, id, changes)
            item = Item.objects.select_related("online", "price").get(pk=id)
            return 200, online_row(item)

        return idempotent(request, work)


class ApiKeySerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    name = serializers.CharField()
    prefix = serializers.CharField()
    rate_limit = serializers.CharField(allow_blank=True)
    created_at = serializers.DateTimeField()
    last_used_at = serializers.DateTimeField(allow_null=True)
    revoked_at = serializers.DateTimeField(allow_null=True)


class ApiKeyCreateSerializer(serializers.Serializer[object]):
    name = serializers.CharField(max_length=80)
    rate_limit = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")

    def validate_rate_limit(self, value: str) -> str:
        if value and not RATE.match(value):
            raise serializers.ValidationError('Use a limit such as "600/min".')
        return value


class ApiKeyCreatedSerializer(ApiKeySerializer):
    key = serializers.CharField(help_text="Shown once. Only its hash is stored.")


def key_row(key: ApiKey) -> dict[str, Any]:
    return dict(ApiKeySerializer(key).data)


class ApiKeyListView(generics.GenericAPIView[Any]):
    queryset = ApiKey.objects.none()
    permission_classes = action_permissions("shop.settings.manage")
    serializer_class = ApiKeySerializer

    @extend_schema(
        operation_id="apiKeysList",
        tags=["store"],
        responses={200: ApiKeySerializer(many=True), 403: ERROR},
    )
    def get(self, request: Request) -> Response:
        page = self.paginate_queryset(ApiKey.objects.order_by("-created_at", "-id")) or []
        return self.get_paginated_response([key_row(k) for k in page])

    @extend_schema(
        operation_id="apiKeyCreate",
        tags=["store"],
        request=ApiKeyCreateSerializer,
        parameters=[IDEMPOTENCY],
        responses={201: ApiKeyCreatedSerializer, 400: ERROR, 403: ERROR},
    )
    def post(self, request: Request) -> Response:
        user = cast(User, request.user)
        serializer = ApiKeyCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        token = derive_token(request, "api_key")

        def work() -> tuple[int, Any]:
            key, _raw = services.create_key(request._request, user, data["name"], data["rate_limit"], token)
            return 201, key_row(key)

        # the key is re-derived on a replay, never stored (the same trick as one-time passwords)
        return idempotent(request, work, secrets=lambda: {"key": f"p4l_{token}"})


class ApiKeyRevokeView(generics.GenericAPIView[Any]):
    queryset = ApiKey.objects.none()
    permission_classes = action_permissions("shop.settings.manage")
    serializer_class = ApiKeySerializer

    @extend_schema(
        operation_id="apiKeyRevoke",
        tags=["store"],
        request=None,
        parameters=[IDEMPOTENCY],
        responses={200: ApiKeySerializer, 403: ERROR, 404: ERROR, 409: ERROR},
    )
    def post(self, request: Request, id: int) -> Response:
        user = cast(User, request.user)

        def work() -> tuple[int, Any]:
            return 200, key_row(services.revoke_key(request._request, user, id))

        return idempotent(request, work)

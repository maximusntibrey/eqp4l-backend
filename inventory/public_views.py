"""Public catalogue API (B14.17; CR1, CR6, CR8). No login, throttled per client address.

Lists only Active items that have a price and `show_on_website`.
KNOWN LIMIT (owner 2026-12-05, publish rule deferred to a later update): the item form no longer writes
`show_on_website` (B13.20), so API-created items are not public until that rule is decided.
Shows the BRANCH MAXIMUM price (the
effective list price of the chosen branch, else the base maximum) and whether the item is in stock. It never
returns the minimum, the cost, quantities, reorder levels or any branch other than the one asked for.
Query: `q`, `category_id`, `attr[key]` (searchable attributes), `branch_id`, `in_stock`, `page`, `page_size`.
"""

from typing import Any

from django.core.files.storage import default_storage
from django.db.models import Exists, F, OuterRef, Prefetch
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, extend_schema_field
from rest_framework import generics, serializers
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.serializers import ErrorSerializer
from branches.models import Location, LocationKind
from config.throttling import PublicRateThrottle
from inventory.item_search import apply_attribute_filters, text_search
from inventory.models import Attribute, Item, ItemImage, ItemStatus, StockBalance
from inventory.pricing import effective_ranges
from inventory.services import money

ERROR = OpenApiResponse(ErrorSerializer)


class PublicCategorySerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    name = serializers.CharField()


class PublicItemSerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    sku = serializers.CharField()
    name = serializers.CharField()
    category = PublicCategorySerializer()
    attributes = serializers.SerializerMethodField()
    image_url = serializers.SerializerMethodField()
    image_urls = serializers.SerializerMethodField()
    max_price = serializers.SerializerMethodField()
    in_stock = serializers.BooleanField()

    @extend_schema_field(serializers.DictField())
    def get_attributes(self, obj: Item) -> dict[str, Any]:
        """Only values of the category's active attributes (a retired attribute is no longer shown)."""
        keys = self.context["keys"].get(obj.category_id, set())
        return {k: v for k, v in (obj.dynamic_attributes or {}).items() if k in keys}

    @extend_schema_field(OpenApiTypes.STR)
    def get_image_url(self, obj: Item) -> str | None:
        return default_storage.url(obj.image) if obj.image else None

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_image_urls(self, obj: Item) -> list[str]:
        """The visible pictures in order (B15.9); `image_url` stays the first one."""
        return [default_storage.url(row.path) for row in obj.images.all()]

    @extend_schema_field(OpenApiTypes.STR)
    def get_max_price(self, obj: Item) -> str | None:
        found = self.context["ranges"].get(obj.pk)
        return None if found is None else money(found.max_price)


class PublicQuerySerializer(serializers.Serializer[object]):
    q = serializers.CharField(required=False, allow_blank=True, max_length=100)
    category_id = serializers.IntegerField(required=False, min_value=1)
    branch_id = serializers.IntegerField(required=False, min_value=1)
    in_stock = serializers.ChoiceField(choices=["true", "false"], required=False)


class PublicItemListView(generics.GenericAPIView[Item]):
    authentication_classes: list[Any] = []
    permission_classes = [AllowAny]
    throttle_classes = [PublicRateThrottle]
    filter_backends = ()
    serializer_class = PublicItemSerializer  # type: ignore[assignment]

    @extend_schema(
        operation_id="publicItemsList",
        tags=["public"],
        auth=[],
        parameters=[
            PublicQuerySerializer,
            OpenApiParameter("attr[key]", OpenApiTypes.STR, description="Filter on a searchable attribute."),
        ],
        responses={200: PublicItemSerializer(many=True), 400: ERROR, 429: ERROR},
    )
    def get(self, request: Request) -> Response:
        query = PublicQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        params = query.validated_data
        branch_id = params.get("branch_id")
        if (
            branch_id is not None
            and not Location.objects.filter(pk=branch_id, kind=LocationKind.BRANCH, is_active=True).exists()
        ):
            raise serializers.ValidationError({"branch_id": ["Choose a branch."]})
        held = StockBalance.objects.filter(
            item=OuterRef("pk"),
            location__kind=LocationKind.BRANCH,
            location__is_active=True,
            on_hand__gt=F("reserved"),
        )
        if branch_id is not None:
            held = held.filter(location_id=branch_id)
        qs: Any = (
            Item.objects.filter(status=ItemStatus.ACTIVE, price__isnull=False, show_on_website=True)
            .select_related("category")
            .prefetch_related(Prefetch("images", queryset=ItemImage.objects.filter(is_hidden=False)))
            .annotate(in_stock=Exists(held))
            .order_by("name", "id")
        )
        if params.get("q"):
            qs = text_search(qs, params["q"])
        if "category_id" in params:
            qs = qs.filter(category_id=params["category_id"])
        qs = apply_attribute_filters(qs, request.query_params, params.get("category_id"))
        if "in_stock" in params:
            qs = qs.filter(in_stock=params["in_stock"] == "true")
        page = self.paginate_queryset(qs) or []
        keys: dict[int, set[str]] = {}
        for category_id, key in Attribute.objects.filter(is_active=True).values_list(
            "category_id", "internal_key"
        ):
            keys.setdefault(category_id, set()).add(key)
        ranges = effective_ranges([i.pk for i in page], branch_id)
        data = PublicItemSerializer(list(page), many=True, context={"ranges": ranges, "keys": keys}).data
        return self.get_paginated_response(data)

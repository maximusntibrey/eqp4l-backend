"""Public catalogue API (B14.17; CR1, CR6, CR8). No login, throttled per client address.

Lists only Active items that have a price and `show_on_website`.
KNOWN LIMIT (owner 2026-12-05, publish rule deferred to a later update): the item form no longer writes
`show_on_website` (B13.20), so API-created items are not public until that rule is decided.
Shows the BRANCH MAXIMUM price (the
effective list price of the chosen branch, else the base maximum) and whether the item is in stock. It never
returns the minimum, the cost, quantities, reorder levels or any branch other than the one asked for.
Query: `q`, `category_id`, `attr[key]` (searchable attributes), `branch_id`, `in_stock`, `featured`, `page`,
`page_size`.

BST1.2 (CR17): the publish rule is settled: Active, priced and switched on online by Super Admin or
Website Admin (`PATCH /online-items/{id}/`). Each row also carries the three-state `availability` (never a
quantity) and `featured`. An optional `X-Api-Key` gives the storefront its own rate limit; the answer is
cacheable with an ETag (`shop.cache`).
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
from inventory.item_search import apply_attribute_filters, text_search
from inventory.models import Attribute, Item, ItemImage, StockBalance
from inventory.pricing import effective_ranges
from inventory.services import money
from shop import availability as store_availability
from shop.cache import cached
from shop.catalogue import published_items
from shop.publicauth import ApiKeyAuthentication, PublicKeyRateThrottle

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
    availability = serializers.SerializerMethodField()
    featured = serializers.SerializerMethodField()
    best_seller = serializers.SerializerMethodField()
    new_arrival = serializers.SerializerMethodField()
    slug = serializers.SerializerMethodField()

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

    @extend_schema_field(serializers.ChoiceField(choices=list(store_availability.STATES)))
    def get_availability(self, obj: Item) -> str:
        return str(self.context["availability"].get(obj.pk, store_availability.OUT_OF_STOCK))

    @extend_schema_field(serializers.BooleanField())
    def get_featured(self, obj: Item) -> bool:
        online = getattr(obj, "online", None)
        return bool(online and online.featured)

    @extend_schema_field(serializers.BooleanField())
    def get_best_seller(self, obj: Item) -> bool:
        online = getattr(obj, "online", None)
        return bool(online and online.best_seller)

    @extend_schema_field(serializers.BooleanField())
    def get_new_arrival(self, obj: Item) -> bool:
        online = getattr(obj, "online", None)
        return bool(online and online.new_arrival)

    @extend_schema_field(serializers.CharField())
    def get_slug(self, obj: Item) -> str:
        online = getattr(obj, "online", None)
        return online.slug if online else ""


class PublicQuerySerializer(serializers.Serializer[object]):
    q = serializers.CharField(required=False, allow_blank=True, max_length=100)
    category_id = serializers.IntegerField(required=False, min_value=1)
    branch_id = serializers.IntegerField(required=False, min_value=1)
    in_stock = serializers.ChoiceField(choices=["true", "false"], required=False)
    featured = serializers.ChoiceField(choices=["true"], required=False)
    best_seller = serializers.ChoiceField(choices=["true"], required=False)  # BST6.1
    new_arrival = serializers.ChoiceField(choices=["true"], required=False)


class PublicItemListView(generics.GenericAPIView[Item]):
    authentication_classes = [ApiKeyAuthentication]
    permission_classes = [AllowAny]
    throttle_classes = [PublicKeyRateThrottle]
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
            published_items()
            .select_related("category", "online")
            .prefetch_related(Prefetch("images", queryset=ItemImage.objects.filter(is_hidden=False)))
            .annotate(in_stock=Exists(held))
            .order_by("name", "id")
        )
        if params.get("q"):
            qs = text_search(qs, params["q"])
        if "category_id" in params:
            qs = qs.filter(category_id=params["category_id"])
        qs = apply_attribute_filters(qs, request.query_params, params.get("category_id"))
        # A shelf (featured, best seller, new arrival) shows in the order the admin set; the first one asked
        # for decides the order when several are asked for.
        for flag in ("featured", "best_seller", "new_arrival"):
            if flag in params:
                qs = qs.filter(**{f"online__{flag}": True})
        for flag in ("featured", "best_seller", "new_arrival"):
            if flag in params:
                qs = qs.order_by(f"online__{flag}_order", "name", "id")
                break
        if "in_stock" in params:
            qs = qs.filter(in_stock=params["in_stock"] == "true")
        page = self.paginate_queryset(qs) or []
        keys: dict[int, set[str]] = {}
        for category_id, key in Attribute.objects.filter(is_active=True).values_list(
            "category_id", "internal_key"
        ):
            keys.setdefault(category_id, set()).add(key)
        ranges = effective_ranges([i.pk for i in page], branch_id)
        states = store_availability.per_branch([i.pk for i in page], [branch_id] if branch_id else None)
        shown = {pk: store_availability.overall(by_branch.values()) for pk, by_branch in states.items()}
        context = {"ranges": ranges, "keys": keys, "availability": shown}
        data = PublicItemSerializer(list(page), many=True, context=context).data
        envelope = self.get_paginated_response(data).data
        return cached(request, envelope)

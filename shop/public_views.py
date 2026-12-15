"""Public store endpoints (BST1.2): categories, branches and one item. No login; optional `X-Api-Key`.

Never returned: the minimum price, cost, exact quantities, reorder levels, unpublished items, or categories
that hold none. Errors and misses are the same 404 for an unpublished item and one that does not exist.
"""

from typing import Any

from django.core.files.storage import default_storage
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import generics, serializers
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response

from accounts.serializers import ErrorSerializer
from config.errors import ApiError
from inventory.models import Attribute
from inventory.pricing import effective_ranges
from inventory.public_views import PublicCategorySerializer
from inventory.services import money
from shop import availability
from shop.cache import CACHE_CONTROL, cached
from shop.catalogue import public_branches, public_categories, published_items
from shop.models import BranchStoreSettings
from shop.publicauth import ApiKeyAuthentication, PublicKeyRateThrottle

ERROR = ErrorSerializer


class PublicCategoryWithCountSerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    name = serializers.CharField()
    item_count = serializers.IntegerField()


class PublicOpeningHoursSerializer(serializers.Serializer[object]):
    day = serializers.IntegerField(min_value=0, max_value=6, help_text="0 Monday to 6 Sunday")
    opens = serializers.CharField()
    closes = serializers.CharField()


class PublicBranchSerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    name = serializers.CharField()
    code = serializers.CharField()
    address = serializers.CharField(allow_blank=True)
    phone = serializers.CharField(allow_blank=True)
    map_url = serializers.CharField(allow_blank=True)
    opening_hours = PublicOpeningHoursSerializer(many=True)
    pickup_enabled = serializers.BooleanField()


class PublicBranchAvailabilitySerializer(serializers.Serializer[object]):
    branch_id = serializers.IntegerField()
    branch_name = serializers.CharField()
    availability = serializers.ChoiceField(choices=list(availability.STATES))
    max_price = serializers.CharField(allow_null=True)


class PublicItemDetailSerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    sku = serializers.CharField()
    slug = serializers.CharField(allow_blank=True)
    name = serializers.CharField()
    description = serializers.CharField()
    category = PublicCategorySerializer()
    attributes = serializers.DictField()
    image_url = serializers.CharField(allow_null=True)
    image_urls = serializers.ListField(child=serializers.CharField())
    seo_title = serializers.CharField()
    seo_description = serializers.CharField()
    featured = serializers.BooleanField()
    best_seller = serializers.BooleanField()
    new_arrival = serializers.BooleanField()
    max_price = serializers.CharField(allow_null=True)
    availability = serializers.ChoiceField(choices=list(availability.STATES))
    branches = PublicBranchAvailabilitySerializer(many=True)


class _PublicView(generics.GenericAPIView[Any]):
    authentication_classes = [ApiKeyAuthentication]
    permission_classes = [AllowAny]
    throttle_classes = [PublicKeyRateThrottle]
    filter_backends = ()
    pagination_class = None


class PublicCategoryListView(_PublicView):
    serializer_class = PublicCategoryWithCountSerializer

    @extend_schema(
        operation_id="publicCategoriesList",
        tags=["public"],
        auth=[],
        responses={200: PublicCategoryWithCountSerializer(many=True), 401: ERROR, 429: ERROR},
    )
    def get(self, request: Request) -> Response:
        rows = [{"id": c.pk, "name": c.name, "item_count": c.item_count} for c in public_categories()]
        return cached(request, rows)


class PublicBranchListView(_PublicView):
    serializer_class = PublicBranchSerializer

    @extend_schema(
        operation_id="publicBranchesList",
        tags=["public"],
        auth=[],
        responses={200: PublicBranchSerializer(many=True), 401: ERROR, 429: ERROR},
    )
    def get(self, request: Request) -> Response:
        branches = list(public_branches())
        settings_by_branch = {
            row.location_id: row for row in BranchStoreSettings.objects.filter(location__in=branches)
        }
        rows = []
        for b in branches:
            found = settings_by_branch.get(b.pk)
            rows.append(
                {
                    "id": b.pk,
                    "name": b.name,
                    "code": b.code,
                    "address": found.address if found else "",
                    "phone": found.phone if found else "",
                    "map_url": found.map_url if found else "",
                    "opening_hours": list(found.opening_hours) if found else [],
                    "pickup_enabled": bool(found and found.pickup_enabled),
                }
            )
        return cached(request, rows)


def _item_body(item: Any) -> dict[str, Any]:
    branches = list(public_branches())
    states = availability.per_branch([item.pk]).get(item.pk, {})
    keys = set(
        Attribute.objects.filter(category_id=item.category_id, is_active=True).values_list(
            "internal_key", flat=True
        )
    )
    base = effective_ranges([item.pk], None).get(item.pk)
    rows = []
    for branch in branches:
        found = effective_ranges([item.pk], branch.pk).get(item.pk)
        rows.append(
            {
                "branch_id": branch.pk,
                "branch_name": branch.name,
                "availability": states.get(branch.pk, availability.OUT_OF_STOCK),
                "max_price": None if found is None else money(found.max_price),
            }
        )
    online = getattr(item, "online", None)
    images = [row for row in item.images.all() if not row.is_hidden]
    return {
        "id": item.pk,
        "sku": item.sku,
        "slug": online.slug if online else "",
        "name": item.name,
        "description": item.description,
        "category": {"id": item.category_id, "name": item.category.name},
        "attributes": {k: v for k, v in (item.dynamic_attributes or {}).items() if k in keys},
        "image_url": default_storage.url(item.image) if item.image else None,
        "image_urls": [default_storage.url(row.path) for row in images],
        "seo_title": online.seo_title if online else "",
        "seo_description": online.seo_description if online else "",
        "featured": bool(online and online.featured),
        "best_seller": bool(online and online.best_seller),
        "new_arrival": bool(online and online.new_arrival),
        "max_price": None if base is None else money(base.max_price),
        "availability": availability.overall(r["availability"] for r in rows),
        "branches": rows,
    }


def _detail_queryset() -> Any:
    return published_items().select_related("category", "online").prefetch_related("images")


def slug_path(slug: str) -> str:
    return f"/api/v1/public/items/by-slug/{slug}/"


def _moved(slug: str) -> Response:
    """301 to the item's current address. Only the slug is in it: nothing about the item leaks."""
    response = Response(status=301)
    response["Location"] = slug_path(slug)
    response["Cache-Control"] = CACHE_CONTROL
    return response


class PublicItemDetailView(_PublicView):
    serializer_class = PublicItemDetailSerializer

    @extend_schema(
        operation_id="publicItemRetrieve",
        tags=["public"],
        auth=[],
        responses={
            200: PublicItemDetailSerializer,
            301: OpenApiResponse(description="The item has a readable address: follow `Location`."),
            401: ERROR,
            404: ERROR,
            429: ERROR,
        },
    )
    def get(self, request: Request, id: int) -> Response:
        item = _detail_queryset().filter(pk=id).first()
        if item is None:
            raise ApiError(404, "not_found", "Not found.")
        online = getattr(item, "online", None)
        if online is not None and online.slug:
            return _moved(online.slug)
        return cached(request, _item_body(item))


class PublicItemBySlugView(_PublicView):
    serializer_class = PublicItemDetailSerializer

    @extend_schema(
        operation_id="publicItemBySlugRetrieve",
        tags=["public"],
        auth=[],
        responses={
            200: PublicItemDetailSerializer,
            301: OpenApiResponse(description="An old address of the item: follow `Location`."),
            401: ERROR,
            404: ERROR,
            429: ERROR,
        },
    )
    def get(self, request: Request, slug: str) -> Response:
        item = _detail_queryset().filter(online__slug=slug).first()
        if item is not None:
            return cached(request, _item_body(item))
        moved = _detail_queryset().filter(online__old_slugs__contains=[slug]).select_related("online").first()
        if moved is not None and moved.online.slug:
            return _moved(moved.online.slug)
        raise ApiError(404, "not_found", "Not found.")

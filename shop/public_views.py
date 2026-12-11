"""Public store endpoints (BST1.2): categories, branches and one item. No login; optional `X-Api-Key`.

Never returned: the minimum price, cost, exact quantities, reorder levels, unpublished items, or categories
that hold none. Errors and misses are the same 404 for an unpublished item and one that does not exist.
"""

from typing import Any

from django.core.files.storage import default_storage
from drf_spectacular.utils import extend_schema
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
from shop.cache import cached
from shop.catalogue import public_branches, public_categories, published_items
from shop.publicauth import ApiKeyAuthentication, PublicKeyRateThrottle

ERROR = ErrorSerializer


class PublicCategoryWithCountSerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    name = serializers.CharField()
    item_count = serializers.IntegerField()


class PublicBranchSerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    name = serializers.CharField()
    code = serializers.CharField()


class PublicBranchAvailabilitySerializer(serializers.Serializer[object]):
    branch_id = serializers.IntegerField()
    branch_name = serializers.CharField()
    availability = serializers.ChoiceField(choices=list(availability.STATES))
    max_price = serializers.CharField(allow_null=True)


class PublicItemDetailSerializer(serializers.Serializer[object]):
    id = serializers.IntegerField()
    sku = serializers.CharField()
    name = serializers.CharField()
    description = serializers.CharField()
    category = PublicCategorySerializer()
    attributes = serializers.DictField()
    image_url = serializers.CharField(allow_null=True)
    image_urls = serializers.ListField(child=serializers.CharField())
    seo_title = serializers.CharField()
    seo_description = serializers.CharField()
    featured = serializers.BooleanField()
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
        return cached(request, [{"id": b.pk, "name": b.name, "code": b.code} for b in public_branches()])


class PublicItemDetailView(_PublicView):
    serializer_class = PublicItemDetailSerializer

    @extend_schema(
        operation_id="publicItemRetrieve",
        tags=["public"],
        auth=[],
        responses={200: PublicItemDetailSerializer, 401: ERROR, 404: ERROR, 429: ERROR},
    )
    def get(self, request: Request, id: int) -> Response:
        item = (
            published_items()
            .select_related("category", "online")
            .prefetch_related("images")
            .filter(pk=id)
            .first()
        )
        if item is None:
            raise ApiError(404, "not_found", "Not found.")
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
        body = {
            "id": item.pk,
            "sku": item.sku,
            "name": item.name,
            "description": item.description,
            "category": {"id": item.category_id, "name": item.category.name},
            "attributes": {k: v for k, v in (item.dynamic_attributes or {}).items() if k in keys},
            "image_url": default_storage.url(item.image) if item.image else None,
            "image_urls": [default_storage.url(row.path) for row in images],
            "seo_title": online.seo_title if online else "",
            "seo_description": online.seo_description if online else "",
            "featured": bool(online and online.featured),
            "max_price": None if base is None else money(base.max_price),
            "availability": availability.overall(r["availability"] for r in rows),
            "branches": rows,
        }
        return cached(request, body)
